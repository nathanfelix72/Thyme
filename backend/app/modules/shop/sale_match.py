"""Match weekly-ad items to the ingredients in a user's recipes.

Ad text is messy ("Red Baron Pizza or Ben & Jerry's Ice Cream"), so the
user's own model reads it. The model may only choose from a numbered list of
the user's recipe ingredients; any other answer is dropped. It also writes a
short search term for finding the product at Kroger later.

Runs once per weekly ad, a batch at a time in the background, and is saved
to disk until the ad expires. When recipes gain ingredients later, only the
new ones are checked; removed ones are dropped without asking the model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.modules.shared import config
from app.modules.shop.schemas import (
    IngredientOnSale,
    RecipeOnSale,
    SaleItem,
    SaleMatch,
    SaleMatches,
    WeeklyAd,
)

logger = logging.getLogger(__name__)

BATCH_SIZE = 20
_RETRY_SECONDS = 30 * 60
_TERM_MAX = 60
_TERM_WORDS = 4
# Raise when the prompt or matching rules change, so saved results are
# matched again instead of reused.
_RULES_VERSION = 6
# Batches asked at once: a pass takes about as long as its slowest batch.
_WORKERS = 4

_lock = threading.Lock()
_memory: dict[str, "_Run"] = {}


class _Pick(BaseModel):
    number: int = Field(description="The ingredient's number in the list.")
    name: str = Field(description="The ingredient's name, copied exactly.")
    search_term: str = Field(
        default="",
        description="Only when this ingredient is bought as a different product "
        "on the ad item than its search_term finds: 2-4 words to search for that "
        "product. Otherwise empty.",
    )


class _ItemAnswer(BaseModel):
    item: int = Field(description="The ad item's number.")
    ingredients: list[_Pick] = Field(
        default_factory=list,
        description="The matching recipe ingredients; empty for none.",
    )
    search_term: str = Field(
        default="", description="2-4 words to search a grocery store for it."
    )


class _BatchAnswer(BaseModel):
    answers: list[_ItemAnswer]


# Words that say how an ingredient is prepared or measured, not what it is.
_NOT_WHAT = frozenset(
    "and or the for with top extra plus reserved fresh frozen cooked raw "
    "chopped diced sliced minced shredded crushed grated thawed drained "
    "browned cut into chunks small large medium stalks divided optional "
    "desired amount taste whole half cup cups boneless skinless select "
    "varieties pack".split()
)
_NOT_SHOPPED = frozenset({"water", "ice", "warm", "cold", "hot", "boiling"})


def _words(text: str) -> set[str]:
    """Content words, roughly singular: "Tomatoes" -> "tomato"."""
    out = set()
    for word in re.findall(r"[a-z]+", text.casefold()):
        if len(word) < 3 or word in _NOT_WHAT:
            continue
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("oes"):
            word = word[:-2]
        elif word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.add(word)
    return out


def user_recipes(user_id: str) -> list[Any]:
    from app.modules.recipes.store import get_recipe_store

    return get_recipe_store().list_for_user(user_id)


def group_key(name: str) -> str | None:
    """Wordings of one ingredient share a key ("chopped onion" and "onion
    diced small" are both "onion"). None for water and ice."""
    from app.modules.recipes.normalize import strip_modifiers

    name = " ".join(name.split())
    words = set(re.findall(r"[a-z]+", name.casefold()))
    if not name or words <= _NOT_SHOPPED:
        return None
    return strip_modifiers(name).casefold() or name.casefold()


def is_optional(ingredient: Any) -> bool:
    """Lines like "cilantro (optional)": not needed, so not shopped for."""
    text = f"{ingredient.name} {getattr(ingredient, 'preparation', None) or ''}"
    return re.search(r"\boptional\b", text, re.I) is not None


def _ingredient_groups(recipes: list[Any]) -> dict[str, str]:
    """Group key -> the name the model sees (the shortest wording).
    Optional lines are left out."""
    names: dict[str, str] = {}
    for recipe in recipes:
        for ingredient in recipe.ingredients:
            if is_optional(ingredient):
                continue
            key = group_key(ingredient.name)
            if key is None:
                continue
            name = " ".join(ingredient.name.split())
            kept = names.get(key)
            if kept is None or (len(name), name) < (len(kept), kept):
                names[key] = name
    return names


def recipe_ingredient_names(user_id: str) -> list[str]:
    """One name per ingredient in the user's recipes, sorted.

    Wordings of the same thing ("onion", "chopped onion", "onion diced
    small") count once, under the shortest, so the list sent to the model
    stays small. Water, ice and optional lines are left out: nobody needs
    to shop for them.
    """
    return sorted(_ingredient_groups(user_recipes(user_id)).values(), key=str.casefold)


def recipes_on_sale(recipes: list[Any], matches: list[SaleMatch]) -> list[RecipeOnSale]:
    """Each recipe with at least one ingredient line on sale, most first.
    A line is on sale when its ingredient (grouped as the model saw it)
    was matched to an ad item."""
    groups = _ingredient_groups(recipes)
    # Folded ingredient name -> (ad item id, the term for its product).
    deals: dict[str, list[tuple[int, str]]] = {}
    for match in matches:
        if match.status == "matched":
            for name in match.ingredients:
                found = deals.setdefault(_folded([name])[0], [])
                if all(i != match.item.id for i, _ in found):
                    found.append((match.item.id, match.term_for(name)))
    out = []
    for recipe in recipes:
        on_sale: dict[str, IngredientOnSale] = {}  # a repeated line once
        needed = [i for i in recipe.ingredients if not is_optional(i)]
        for ingredient in needed:
            key = group_key(ingredient.name)
            found = deals.get(_folded([groups[key]])[0]) if key in groups else None
            if found:
                on_sale.setdefault(
                    _folded([ingredient.name])[0],
                    IngredientOnSale(
                        ingredient=ingredient.name,
                        item_ids=[i for i, _ in found],
                        terms=[t for _, t in found],
                    ),
                )
        if on_sale:
            lines = list(on_sale.values())
            out.append(RecipeOnSale(
                recipe_id=recipe.recipe_id,
                title=recipe.title,
                ingredient_count=len(needed),
                deal_count=len({i for line in lines for i in line.item_ids}),
                on_sale=lines,
            ))
    # Most different deals first; then the larger share of the recipe.
    out.sort(key=lambda r: (-r.deal_count, -len(r.on_sale) / r.ingredient_count, r.title))
    return out


def rank_by_savings(
    recipes: list[RecipeOnSale], savings: dict[tuple[int, str], float]
) -> list[RecipeOnSale]:
    """Fill in dollars saved and sort: most saved first, then most deals.

    Savings are by (ad item id, search term): one tile can be two products
    ("Jif Peanut Butter or Orville Redenbacher's Popcorn"), and a recipe
    using both saves on each. The same product on two lines counts once."""
    out = []
    for recipe in recipes:
        chosen: dict[tuple[int, str], float] = {}  # product -> saving, once each
        lines = []
        for line in recipe.on_sale:
            keys = list(zip(line.item_ids, line.terms))
            known = [(savings[k], k) for k in keys if k in savings]
            best = max(known) if known else None
            if best is not None:
                chosen[best[1]] = best[0]
            lines.append(line.model_copy(update={"savings": best[0] if best else None}))
        out.append(recipe.model_copy(update={
            "on_sale": lines, "savings": round(sum(chosen.values()), 2),
        }))
    out.sort(key=lambda r: (
        -r.savings, -r.deal_count, -len(r.on_sale) / r.ingredient_count, r.title,
    ))
    return out


def _item_words(item: SaleItem) -> set[str]:
    return _words(f"{item.name} {item.details}")


def _could_match(item: SaleItem, ingredient_words: set[str]) -> bool:
    """Whether any ingredient shares a word with the ad item. Matches
    without one are dropped anyway, so these items skip the model."""
    return bool(_item_words(item) & ingredient_words)


def _prompt(ingredients: list[str], items: list[SaleItem]) -> str:
    ingredient_lines = "\n".join(f"{n}: {name}" for n, name in enumerate(ingredients, 1))
    item_lines = "\n".join(
        f"{n}: {item.name} | brand: {item.brand or '-'} | {item.details or '-'}"
        for n, item in enumerate(items, 1)
    )
    return f"""You match products in a grocery store's weekly ad to the ingredients a home cook uses in their recipes.

The cook's recipe ingredients:
{ingredient_lines}

Ad items (number: product | brand | details):
{item_lines}

For every ad item, answer with:
- ingredients: EVERY recipe ingredient line a shopper could buy the advertised product for, each given as its number and its name copied exactly from the list. List all of them, not just the closest wording. An ad item can name several products ("A or B", or "or ..." in the details); consider each one.
  Brand never matters, in the ad or in the recipe: Dave's Killer Bread is bought for "white bread", "sourdough bread", "loaf French bread" and "Artisan bread" as well as for "Dave's Killer Bread"; Nathan's franks are bought for "beef hot dogs like Hebrew National". Nor do size, fat percentage, preparation words, notes or alternatives in the line: "Kroger 80% Lean Ground Beef" is bought for "ground beef", "lean ground beef (see note)" and "ground beef or ground turkey"; milk is bought for "milk (not skim)" and "milk or buttermilk". "Select Varieties" means the usual kinds of that product are on sale.
  A deal on a general product (no kind named, or "Select Varieties") covers EVERY everyday kind of it that is sold in the same form from the same display, because the shopper picks whichever kind the recipe needs. "Tillamook Cheese, Select Varieties" is bought for "shredded cheese", "cheddar", "mozzarella cheese", "Swiss cheese", "pepper jack", "Mexican-style shredded cheese" and "shredded 3 cheese blend"; "Barilla Pasta, Select Varieties" for "spaghetti", "penne", "elbow macaroni" and "bow tie pasta"; "Oroweat Bread" for "white bread", "whole wheat bread" and "sandwich bread". A deal that names one kind covers only that kind: "Kroger Sharp Cheddar" is not bought for mozzarella.
  It does NOT cover specialty forms: kinds sold in a different form, package or part of the store, or used differently in cooking. Fresh mozzarella, powdered Parmesan in a shaker, cream cheese, ricotta, cottage cheese, feta and goat cheese are not bought with a cheese deal; fresh or filled pasta (tortellini, ravioli) is not bought with a dry pasta deal; tortillas, bagels and croissants are not bought with a bread deal; Greek yogurt is not bought with a regular yogurt deal, nor the reverse. Apply the same test to every other kind of product.
  Do NOT match:
  - a substitute or similar product: graham crackers are not vanilla wafers, Reddi Wip is not Cool Whip, chocolate bars are not chocolate chips;
  - a different cut or part: chicken wings are not chicken breasts, steak is not ground beef, and steaks are not a roast (sirloin steaks are not bought for "chuck or sirloin roast"; a pot roast is not bought for "steak");
  - a cooked, breaded or frozen prepared version of a raw ingredient: frozen chicken nuggets or a roasted chicken are not raw chicken breasts (but they can be "cooked chicken"), and frozen beef patties are not ground beef (but they are "hamburger patties");
  - other products that merely share a word: ice cream is not cream, almond milk is not almonds, bread is not bread flour or breadcrumbs, milk is not coconut milk or milk chocolate;
  - water or ice.
  Prepared meals, snacks, drinks, household and non-food items usually match nothing. When unsure, use an empty list.
  On an item naming several products, an ingredient bought as a product other than the one the item's search_term finds gets its own search_term for that product, following the rules for search_term below; leave every other ingredient's search_term empty. For "Jif Peanut Butter" with details "28 oz or Orville Redenbacher's Popcorn" (search_term "jif peanut butter"), "creamy peanut butter" gets no term and "microwave popcorn" gets "orville redenbacher popcorn".
- search_term: when something matched, the words to find that product in a grocery store's search, which only returns products containing every word. Use the brand (if any) plus 1 to 2 product words, at most 4 words, with no sizes, numbers, punctuation or words like "fresh" or "boneless": e.g. "kroger navel oranges", "ground beef", "digiorno pizza", "heritage farm chicken breasts". Keep it as broad as the deal: for "Tillamook Cheese, Select Varieties" use "tillamook cheese", not "tillamook cheddar cheese". Leave it empty when nothing matched.

Answer for all {len(items)} ad items, using their numbers."""


def _invoke(user_id: str, prompt: str) -> _BatchAnswer:
    """The user's own model for Shop tasks. Tests replace this.

    With Claude this uses its own model setting (a small, cheap one by
    default) at the configured effort; other providers use the user's
    usual model.
    """
    from app.modules.recipes.normalize import invoke_structured
    from app.modules.settings.store import get_store
    from app.modules.shop import model_call

    if get_store().get(user_id).provider_for("shop_agent") != "anthropic":
        result = invoke_structured(user_id, prompt, _BatchAnswer, task="shop_agent")
        assert isinstance(result, _BatchAnswer)
        return result

    def log(raw: Any) -> None:
        usage = getattr(raw, "usage_metadata", None) or {}
        logger.info(
            "sale matching: %s in / %s out tokens (%s)",
            usage.get("input_tokens"), usage.get("output_tokens"),
            config.SALE_MATCH_CLAUDE_MODEL,
        )

    model = model_call.claude(
        user_id, config.SALE_MATCH_CLAUDE_MODEL, config.SALE_MATCH_CLAUDE_EFFORT
    )
    return model_call.ask(model, _BatchAnswer, prompt, on_raw=log)


def _same(a: str, b: str) -> bool:
    return " ".join(a.casefold().split()) == " ".join(b.casefold().split())


def _clean_term(term: str) -> str:
    # Kroger only returns products containing every word, so keep it short.
    words = re.findall(r"[^\W_]+", term.lower())[:_TERM_WORDS]
    return " ".join(words)[:_TERM_MAX].strip()


def _apply(
    answer: _BatchAnswer, ingredients: list[str], batch: list[SaleItem]
) -> list[SaleMatch]:
    """One result per item in the batch. Out-of-range numbers are dropped;
    an item the model skipped is "failed" so it is asked again later."""
    by_item = {a.item: a for a in answer.answers if 1 <= a.item <= len(batch)}
    out = []
    for n, item in enumerate(batch, 1):
        found = by_item.get(n)
        if found is None:
            out.append(SaleMatch(item=item, status="failed"))
            continue
        # Keep a pick only when its number and name agree (so a slip in
        # either can't attach the wrong ingredient) and it shares a word
        # with the ad text (which drops guesses like bacon -> Worcestershire).
        item_words = _item_words(item)
        terms: dict[str, str] = {}
        for p in found.ingredients:
            if (
                1 <= p.number <= len(ingredients)
                and _same(ingredients[p.number - 1], p.name)
                and _words(ingredients[p.number - 1]) & item_words
            ):
                name = ingredients[p.number - 1]
                terms.setdefault(name, _clean_term(p.search_term))
        picked = list(terms)
        term = _clean_term(found.search_term) if picked else ""
        term = term or next((t for t in terms.values() if t), "")
        out.append(
            SaleMatch(
                item=item,
                status="matched" if picked else "unmatched",
                ingredients=picked,
                search_term=term,
                # Only the ones that differ: the rest use search_term.
                terms={n: t for n, t in terms.items() if t and t != term},
            )
        )
    return out


def _cache_dir() -> Path:
    return Path(config.DATA_DIR) / "flipp" / "matches"


def _key(user_id: str, flyer_id: int) -> str:
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:20]
    return f"{flyer_id}-{digest}-v{_RULES_VERSION}"


def _read_cache(key: str) -> tuple[list[SaleMatch], list[str], dict[str, Any] | None] | None:
    """The saved matches, the ingredients every item was checked against,
    and, for a pass that didn't finish, what it still had to do
    (`_progress`)."""
    try:
        saved = json.loads((_cache_dir() / f"{key}.json").read_text(encoding="utf-8"))
        progress = saved.get("progress")
        if progress is not None:
            progress = {"adding": list(progress["adding"]), "todo": set(progress["todo"]),
                        "fresh": set(progress["fresh"])}
        return [SaleMatch(**m) for m in saved["matches"]], list(saved["checked"]), progress
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _progress(run: _Run) -> dict[str, Any]:
    """What a pass still has to do, saved after each batch so a restart
    (or a failed batch) carries on from there instead of starting over.
    Lock held."""
    return {"adding": list(run.adding), "todo": sorted(run.todo), "fresh": sorted(run.fresh)}


def _restore(saved: tuple[list[SaleMatch], list[str], dict[str, Any] | None]) -> _Run:
    matches, checked, progress = saved
    if progress is None:
        return _Run(matches=matches, checked=checked)
    return _Run(matches=matches, checked=checked, adding=progress["adding"],
                todo=progress["todo"], fresh=progress["fresh"])


def _write_cache(
    key: str, valid_to: str, matches: list[SaleMatch], checked: list[str],
    progress: dict[str, Any] | None = None,
) -> None:
    folder = _cache_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _prune(folder)
        payload = {
            "valid_to": valid_to,
            "checked": checked,
            "matches": [m.model_dump() for m in matches],
        }
        if progress is not None:
            payload["progress"] = progress
        (folder / f"{key}.json").write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        logger.warning("could not save sale matches %s", key, exc_info=True)


def _prune(folder: Path) -> None:
    now = datetime.now(timezone.utc)
    for path in folder.glob("*.json"):
        try:
            end = datetime.fromisoformat(
                json.loads(path.read_text(encoding="utf-8"))["valid_to"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            end = None
        if end is None or end < now:
            path.unlink(missing_ok=True)


@dataclass
class _Run:
    """Matching for one user and one weekly ad.

    Every item with its deal details has been checked against the
    ingredients in `checked`. When recipes gain ingredients, only those
    (`adding`) are checked, and only against the items that share a word
    with them (`todo`, by item id). Removed ingredients are dropped from
    the results with no model call.

    An item still missing its details stays "pending" (the model would
    match on a bare name, and the result would be kept all week). Once its
    details arrive it is checked against every current ingredient (`fresh`).
    """

    matches: list[SaleMatch] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    adding: list[str] = field(default_factory=list)
    todo: set[int] = field(default_factory=set)
    fresh: set[int] = field(default_factory=set)
    running: bool = False
    last_attempt: float = 0.0
    error: str | None = None


def _folded(names: list[str]) -> list[str]:
    return [" ".join(n.casefold().split()) for n in names]


def _sync(run: _Run, ingredients: list[str]) -> None:
    """Bring the run up to date with the recipes' current ingredients.
    Call with the lock held."""
    current = set(_folded(ingredients))
    for n, match in enumerate(run.matches):
        kept = [i for i in match.ingredients if _folded([i])[0] in current]
        if kept != match.ingredients:
            run.matches[n] = match.model_copy(update={
                "ingredients": kept,
                "status": "matched" if kept else "unmatched",
                "search_term": match.search_term if kept else "",
                "terms": {n: t for n, t in match.terms.items() if n in kept},
            })
    run.checked = [c for c in run.checked if _folded([c])[0] in current]
    if run.running:
        return  # new ingredients wait until this pass is finished
    checked = set(_folded(run.checked))
    added = [i for i in ingredients if _folded([i])[0] not in checked]
    if _folded(added) == _folded(run.adding):
        return
    words = set().union(*(_words(n) for n in added))
    run.adding = added
    run.todo = {
        m.item.id for m in run.matches
        if m.item.has_details and m.item.id not in run.fresh and _could_match(m.item, words)
    }
    run.last_attempt = 0.0  # a new pass starts now
    for n, match in enumerate(run.matches):
        if (
            match.status in ("pending", "failed")
            and match.item.has_details
            and match.item.id not in run.todo | run.fresh
        ):
            run.matches[n] = match.model_copy(update={"status": "unmatched"})


def _take_new_details(run: _Run, ad: WeeklyAd, ingredients: list[str]) -> None:
    """Items whose deal details have arrived since they were left waiting
    are checked against every current ingredient. Lock held; not while a
    pass is running (it would miss them)."""
    now = {i.id: i for i in ad.items}
    words = set().union(*(_words(n) for n in ingredients))
    found = False
    for n, match in enumerate(run.matches):
        item = now.get(match.item.id)
        if item is None or not item.has_details or match.item.has_details:
            continue
        found = True
        if _could_match(item, words):
            run.matches[n] = SaleMatch(item=item)  # pending, asked next pass
            run.fresh.add(item.id)
            run.todo.discard(item.id)
        else:
            run.matches[n] = SaleMatch(item=item, status="unmatched")
    if found:
        run.last_attempt = 0.0  # ask now, not after the retry wait


def _finish_pass(run: _Run) -> None:
    """Every item is checked against the new ingredients. Lock held."""
    run.checked = run.checked + run.adding
    run.adding = []
    run.error = None


def _spawn(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _match_all(run: _Run, key: str, user_id: str, valid_to: str) -> None:
    """Ask about the new ingredients for each item still to do, in batches
    (_WORKERS at once). Each batch's results are saved as they come in;
    items whose batch fails stay to do and are retried later."""
    with _lock:
        adding = list(run.adding)
        everything = list(dict.fromkeys(run.checked + run.adding))
        # Items to check against the new ingredients; items whose details
        # just arrived, against every ingredient.
        groups = [
            (adding, [n for n, m in enumerate(run.matches) if m.item.id in run.todo]),
            (everything, [n for n, m in enumerate(run.matches) if m.item.id in run.fresh]),
        ]
    errors: list[str] = []
    progressed = False

    def ask(names: list[str], positions: list[int]) -> None:
        nonlocal progressed
        with _lock:
            batch = [run.matches[p].item for p in positions]
        try:
            results = _apply(_invoke(user_id, _prompt(names, batch)), names, batch)
        except Exception as exc:  # the model or its settings failed
            logger.warning("sale matching batch failed: %s", exc)
            with _lock:
                if isinstance(exc, ValueError) and "key" in str(exc).lower():
                    errors.append(str(exc))
                else:
                    errors.append("Your AI model could not check some items. Try again later.")
            return
        with _lock:
            for position, result in zip(positions, results):
                if result.status == "failed":
                    continue  # skipped by the model: ask again later
                old = run.matches[position]
                picked = list(dict.fromkeys(old.ingredients + result.ingredients))
                term = old.search_term or result.search_term
                terms = {
                    **{n: result.term_for(n) for n in result.ingredients},
                    **{n: old.term_for(n) for n in old.ingredients},
                }
                run.matches[position] = old.model_copy(update={
                    "status": "matched" if picked else "unmatched",
                    "ingredients": picked,
                    "search_term": term,
                    "terms": {n: t for n, t in terms.items() if t and t != term},
                })
                run.todo.discard(old.item.id)
                run.fresh.discard(old.item.id)
            saved = (list(run.matches), list(run.checked), _progress(run))
            progressed = True
            # Written under the lock, so a later batch's copy can't be
            # overwritten by an earlier one.
            _write_cache(key, valid_to, *saved)  # keep this batch's work

    jobs = [
        (names, todo[at : at + BATCH_SIZE])
        for names, todo in groups
        for at in range(0, len(todo), BATCH_SIZE)
    ]
    try:
        if len(jobs) == 1:
            ask(*jobs[0])
        elif jobs:
            with ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="sale-match") as pool:
                list(pool.map(lambda job: ask(*job), jobs))
    finally:
        with _lock:
            run.running = False
            run.last_attempt = time.monotonic()
            done = (
                not run.todo and not run.fresh
                and _folded(run.adding) == _folded(adding)
            )
            if done:
                _finish_pass(run)
                progress = None
            else:
                run.error = (errors[0] if errors else
                             "Some items could not be checked. Trying again later.")
                for n, m in enumerate(run.matches):
                    if m.item.id in run.todo | run.fresh and m.status == "pending":
                        run.matches[n] = m.model_copy(update={"status": "failed"})
                progress = _progress(run)
            matches, checked = list(run.matches), list(run.checked)
        if done or progressed:
            _write_cache(key, valid_to, matches, checked, progress)


def saved_matches(user_id: str, ad: WeeklyAd) -> list[SaleMatch] | None:
    """The matches already made for this ad, without asking the model or
    starting anything. None when the ad hasn't been matched yet or a
    matching pass is still running."""
    key = _key(user_id, ad.flyer_id)
    with _lock:
        run = _memory.get(key)
        if run is not None:
            if run.running:
                return None
            matches = list(run.matches)
        else:
            matches = None
    if matches is None:
        saved = _read_cache(key)
        if saved is None:
            return None
        matches = saved[0]  # as far as matching got, like the copy in memory
    terms = {i.id: i for i in ad.items}
    return [m.model_copy(update={"item": terms.get(m.item.id, m.item)}) for m in matches]


def sale_matches(user_id: str, ad: WeeklyAd) -> SaleMatches:
    """Match progress for this ad; checks new ingredients as needed."""
    ingredients = recipe_ingredient_names(user_id)
    result = SaleMatches(
        flyer_id=ad.flyer_id,
        merchant=ad.merchant,
        valid_from=ad.valid_from,
        valid_to=ad.valid_to,
        ingredient_count=len(ingredients),
    )
    if not ingredients:
        result.status = "no_recipes"
        return result
    if ad.loading:
        # Matching reads the deal details, so wait until they are in.
        result.status = "waiting_for_ad"
        return result

    key = _key(user_id, ad.flyer_id)
    terms = {i.id: i for i in ad.items}
    save = False
    with _lock:
        run = _memory.get(key)
        if run is None:
            saved = _read_cache(key)
            if saved is not None:
                run = _restore(saved)  # carries on with an unfinished pass
            else:
                run = _Run(matches=[SaleMatch(item=i) for i in ad.items])
            _memory[key] = run
        _sync(run, ingredients)
        if not run.running:
            _take_new_details(run, ad, ingredients)
        if run.adding and not run.todo and not run.running:
            _finish_pass(run)  # nothing in the ad could match them
            save = True
        due = run.last_attempt == 0.0 or (
            time.monotonic() >= run.last_attempt + _RETRY_SECONDS
        )
        start = bool(run.todo or run.fresh) and not run.running and due
        if start:
            run.running = True
        matches = [
            # Deal terms come from the ad as it is now, not the saved copy.
            m.model_copy(update={"item": terms.get(m.item.id, m.item)})
            for m in run.matches
        ]
        snapshot = (list(run.matches), list(run.checked))
        result.status = "matching" if run.running else "done"
        result.error = run.error
    if save:
        _write_cache(key, ad.valid_to, *snapshot)
    if start:
        _spawn(lambda: _match_all(run, key, user_id, ad.valid_to))
    result.matches = matches
    result.recipes = recipes_on_sale(user_recipes(user_id), matches)
    return result
