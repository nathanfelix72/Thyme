"""Choose recipes, step 1: the form's choices and the shortlist (no AI).

The person says how many breakfasts, lunches and dinners to plan, the
servings, and their top three priorities. Code then finds the recipes that
fit each meal and works out the facts the debaters will argue from (time,
pantry overlap, sale savings, ingredients shared with other recipes,
perishables), so no model has to guess them.
"""

from __future__ import annotations

import logging
import math
import random
import re
import threading
import uuid
from collections import Counter
from functools import lru_cache
from typing import Callable

from app.modules.recipes.schemas import Recipe
from app.modules.shop.schemas import (
    GroceryItem,
    PackageBuy,
    MealCandidate,
    MealPlanRequest,
    MealShortlist,
    PlannedMeal,
    PlanScore,
    PlanSwap,
    Priority,
    PriorityScore,
)

MEAL_TYPES = ("breakfast", "lunch", "dinner", "side", "dessert", "snack")
PLANNED_MEALS = ("breakfast", "lunch", "dinner")
logger = logging.getLogger(__name__)

SHORTLIST = 30  # recipes per meal, at most
QUICK_LUNCH = 30  # minutes: a dinner this quick is a lunch too

# (id, label, group, available now)
PRIORITIES: list[Priority] = [
    Priority(id=i, label=label, group=group, available=ok)
    for i, label, group, ok in [
        ("fridge", "Use the perishables I have", "Money", True),
        ("pantry", "Use ingredients I already have", "Money", True),
        ("sale", "Use sale ingredients", "Money", True),
        ("use_up", "Use up what I buy (whole packages)", "Money", True),
        ("share", "Share ingredients across meals", "Money", True),
        ("avoid_specialty", "Avoid single-use specialty items", "Money", True),
        ("cost_per_serving", "Lowest cost", "Money", True),
        ("quick", "Quick to make", "Time", True),
        # Coming soon: to be merged with the calendar agent.
        ("calendar", "Fits my calendar", "Time", False),
        ("make_ahead", "Make ahead, batch cook or freeze", "Time", False),
        ("cleanup", "Little cleanup", "Time", False),
        ("protein", "High protein", "Health", False),
        ("vegetables", "More vegetables", "Health", False),
        ("lighter", "Lighter meals", "Health", False),
        ("variety", "Variety (no repeated protein or cuisine)", "Enjoyment", True),
        ("perishables_early", "Cook perishables early in the week", "Enjoyment", True),
        ("favorites", "Favorites I've rated highly", "Enjoyment", True),
        ("try_new", "Try something new", "Enjoyment", False),
        ("kid_friendly", "Kid-friendly", "Enjoyment", False),
    ]
]
AVAILABLE = {p.id for p in PRIORITIES if p.available}

# Title words -> meal types, checked in order; the first rule that hits wins.
# Only a guess: the person corrects it with meal tags on the recipe page.
_TITLE_RULES: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    # Drinks, how-tos and things kept on hand: never a meal on their own.
    (("lassi", "lemonade", "juice", "latte", "milkshake", "cocktail", "mocktail",
      "hot chocolate", "hot cocoa"), ("snack",)),
    (("how to", "pickle", "hard-boiled", "hard boiled", "soft-boiled", "soft boiled",
      "toasted nut", "toast nut", "seasoning", "spice mix", "spice blend", "vinaigrette",
      "marinade", "stock", "broth"), ("side",)),
    (("breakfast", "pancake", "waffle", "french toast", "oatmeal", "granola",
      "muffin", "cinnamon roll", "smoothie", "omelet", "omelette", "frittata",
      "quiche", "scone", "crepe", "hash brown"), ("breakfast",)),
    (("toast",), ("breakfast", "lunch")),  # French toast is caught above
    (("shepherd", "pot pie"), ("dinner",)),
    (("cookie", "brownie", "cake", "cupcake", "pie", "treat", "pudding",
      "cobbler", "crisp", "fudge", "candy", "dessert", "ice cream"), ("dessert",)),
    (("sandwich", "slider", "wrap", "panini", "quesadilla", "burger"),
     ("lunch", "dinner")),
    (("soup", "chili", "stew"), ("lunch", "dinner")),
    (("salad",), ("lunch", "side")),
    (("bread", "dip", "dough", "focaccia", "roll", "biscuit", "syrup", "sauce",
      "dressing", "salsa", "gravy"), ("side",)),
]

# Words for ingredients that spoil within a few days of buying.
_PERISHABLE = {
    "chicken", "beef", "pork", "turkey", "steak", "fish", "salmon", "tilapia",
    "cod", "shrimp", "sausage", "bacon", "ham", "lettuce", "spinach", "cilantro",
    "basil", "parsley", "berries", "strawberries", "raspberries", "blueberries",
    "avocado", "zucchini", "mushrooms", "mushroom", "milk", "cream", "buttermilk",
    "peach", "peaches", "banana", "bananas",
}


SEED_DOC = "recipes_cleaned.csv"


@lru_cache(maxsize=1)
def _seed_meals() -> dict[str, list[str]]:
    from app.modules.recipes.seed_import import seed_meal_types_by_title

    return seed_meal_types_by_title()


def meal_types(recipe: Recipe) -> tuple[list[str], bool]:
    """The recipe's meal types, and whether they were guessed from the title.
    Quick dinners (30 minutes or less in all) count as lunch too."""
    types, guessed = _meal_types(recipe)
    quick = recipe.total_time_minutes is not None and recipe.total_time_minutes <= QUICK_LUNCH
    if quick and "dinner" in types and "lunch" not in types:
        types = [*types, "lunch"]
    return types, guessed


def _meal_types(recipe: Recipe) -> tuple[list[str], bool]:
    """Meal tags (set by hand, or by the seed import) win; then the seed
    file's meal type for seed recipes imported before the tags were kept;
    then a guess from the title."""
    tagged = [t for t in (s.strip().casefold() for s in recipe.tags) if t in MEAL_TYPES]
    if tagged:
        return list(dict.fromkeys(tagged)), False
    if recipe.source_doc == SEED_DOC:
        seeded = _seed_meals().get(" ".join(recipe.title.casefold().split()))
        if seeded:
            return list(seeded), False
    title = recipe.title.casefold()
    for words, types in _TITLE_RULES:
        if any(re.search(rf"\b{re.escape(w)}s?\b", title) for w in words):
            return list(types), True
    return ["dinner"], True


def _ingredient_keys(recipe: Recipe) -> list[str]:
    from app.modules.shop.sale_match import group_key, is_optional

    keys = (group_key(i.name) for i in recipe.ingredients if not is_optional(i))
    return list(dict.fromkeys(k for k in keys if k))


def unique_recipes(recipes: list[Recipe]) -> list[tuple[Recipe, int]]:
    """One of each recipe saved more than once, the most recently edited,
    with how many copies there were. Copies share a title and come from the
    same file or page; without a source, the same ingredients. (Reading a
    file again can word an ingredient differently, so a file's copies aren't
    compared by ingredients.)"""
    groups: dict[tuple[str, ...], list[Recipe]] = {}
    for recipe in recipes:
        source = recipe.source_doc or recipe.source_url
        key = (
            " ".join(recipe.title.casefold().split()),
            *((source,) if source else sorted(_ingredient_keys(recipe))),
        )
        groups.setdefault(key, []).append(recipe)
    return [
        (max(copies, key=lambda r: r.updated_at), len(copies))
        for copies in groups.values()
    ]


def _amounts(recipe: Recipe) -> dict[str, str]:
    from app.modules.shop.sale_match import group_key, is_optional

    out: dict[str, str] = {}
    for i in recipe.ingredients:
        key = group_key(i.name)
        amount = " ".join(p for p in (i.quantity, i.unit) if p)
        if key and amount and not is_optional(i) and key not in out:
            out[key] = amount
    return out


def _package_uses(recipe: Recipe) -> dict[str, float]:
    from app.modules.shop import packages
    from app.modules.shop.sale_match import is_optional

    return packages.uses([i for i in recipe.ingredients if not is_optional(i)])


def is_perishable(name: str) -> bool:
    """Spoils within days: the package table says so, or the name does."""
    from app.modules.shop import packages

    item = packages.find(name)
    if item is not None:
        return item.perishable
    return bool(set(re.findall(r"[a-z]+", name.casefold())) & _PERISHABLE)


def _perishables(keys: list[str]) -> list[str]:
    return [k for k in keys if set(re.findall(r"[a-z]+", k)) & _PERISHABLE]


# --- nominations: each priority picks recipes for the shortlist ---

# Picks per priority, by its place in the person's order; then random ones.
NOMINATIONS = (10, 10, 6, 4)
RANDOM_PICKS = 5
FAVORITE_PICKS = 3  # top-rated recipes per meal always on the shortlist
REQUEST_PICKS = 5  # recipes per meal picked for the person's request, at most

# How each priority scores a recipe (higher is better). None: the recipe
# doesn't show the priority at all, so it isn't nominated for it.
_SCORES: dict[str, Callable[[MealCandidate], float | None]] = {
    "fridge": lambda c: len(c.fridge) or None,
    "pantry": lambda c: sum(1 for x in c.pantry if x not in c.fridge) or None,
    "sale": lambda c: c.sale_savings or None,
    "favorites": lambda c: c.rating if (c.rating or 0) >= 4 else None,
    "quick": lambda c: -c.total_time_minutes if c.total_time_minutes else None,
    "share": lambda c: len(c.shared) or None,
    # Perishables the recipe measures: the ones a plan can finish whole
    # packages of, or waste.
    "use_up": lambda c: _perishable_packages(c) or None,
    # Fewest ingredients no other recipe uses.
    "avoid_specialty": lambda c: (
        -sum(1 for k in c.ingredients if k not in c.shared) if c.ingredients else None
    ),
}


def _ranked(found: list[MealCandidate], pid: str, rng: random.Random) -> list[MealCandidate]:
    """The recipes a priority would nominate, best first. Ties are shuffled,
    so equal recipes take turns across plans."""
    if pid == "variety":
        # One of each cuisine in turn, so the picks spread across cuisines.
        by_cuisine: dict[str, list[MealCandidate]] = {}
        for c in rng.sample(found, len(found)):
            by_cuisine.setdefault((c.cuisine or "").casefold(), []).append(c)
        groups = list(by_cuisine.values())
        rng.shuffle(groups)
        out = []
        while any(groups):
            for group in groups:
                if group:
                    out.append(group.pop())
        return out
    score = _SCORES.get(pid)
    if score is None:  # nothing to rank by (perishables): random picks
        return rng.sample(found, len(found))
    scored = [(s, rng.random(), c) for c in found if (s := score(c)) is not None]
    return [c for _, _, c in sorted(scored, key=lambda t: (-t[0], t[1]))]


def nominate(
    found: list[MealCandidate], priorities: list[str], rng: random.Random,
    limit: int = SHORTLIST,
) -> list[MealCandidate]:
    """Up to `limit` recipes: the person's first priority picks the most,
    then the second and third, then a few at random for variety. Each pick
    says which priority picked it."""
    if len(found) <= limit:
        return sorted(found, key=lambda c: c.title.casefold())
    chosen: dict[str, MealCandidate] = {}
    spare = 0  # picks a priority couldn't use, passed on to the random ones
    for pid, quota in zip(priorities, NOMINATIONS):
        taken = 0
        for c in _ranked(found, pid, rng):
            if taken == quota or len(chosen) == limit:
                break
            if c.recipe_id not in chosen:
                chosen[c.recipe_id] = c.model_copy(update={"picked_for": pid})
                taken += 1
        spare += quota - taken
    spare += sum(NOMINATIONS[len(priorities):])
    rest = [c for c in found if c.recipe_id not in chosen]
    for c in rng.sample(rest, min(len(rest), RANDOM_PICKS + spare, limit - len(chosen))):
        chosen[c.recipe_id] = c.model_copy(update={"picked_for": "random"})
    return list(chosen.values())


# Words that say nothing about a recipe, left out of plain word matches.
_STOP = frozenset("""
    the and for with that this these those can could would should will are was
    were our ours we us you your yours they them their its has have had not but
    all any some something things thing stuff make made like want need when
    where what which who from into than then there here also only just very
    more most much many well easy good meal meals week weeks day days night
    nights please lot lots maybe each every
""".split())


def _stems(word: str) -> set[str]:
    """A word and its singular, roughly: "potatoes" also finds "potato"."""
    out = {word}
    if word.endswith("es") and len(word) > 4:
        out.add(word[:-2])
    if word.endswith("s") and len(word) > 3:
        out.add(word[:-1])
    return out


def search_pool(user_id: str, query: str, pool: dict[str, list[MealCandidate]],
                fits: set[str] | None = None) -> list[str]:
    """Recipe ids from `pool` (only those in `fits`, if given) that match
    `query`, best first: the library's semantic search, then plain word
    matches on titles and ingredients."""
    by_id = {c.recipe_id: c for found in pool.values() for c in found}
    fits = set(by_id) if fits is None else fits & set(by_id)
    out: list[str] = []
    try:
        from app.modules.rag.schemas import SearchRequest
        from app.modules.rag.service import search

        hits = search(user_id, SearchRequest(query=query, limit=20)).results
        out = [h.recipe.recipe_id for h in hits if h.recipe.recipe_id in fits]
    except Exception:
        logger.info("library search failed; using word matches", exc_info=True)
    words = [w for w in re.findall(r"[a-z]+", query.casefold())
             if len(w) > 2 and w not in _STOP]
    scored = []
    for rid in fits - set(out):
        c = by_id[rid]
        text = " ".join([c.title, *c.ingredients, c.cuisine or ""]).casefold()
        hits = sum(1 for w in words if any(s in text for s in _stems(w)))
        if hits:
            scored.append((-hits, c.title, rid))
    return list(dict.fromkeys(out)) + [rid for *_, rid in sorted(scored)]


def shortlist(
    user_id: str,
    req: MealPlanRequest,
    recipes: list[Recipe],
    *,
    savings: dict[str, float] | None,
    rng: random.Random | None = None,
    sale_items: dict[str, list[tuple[str, str, float | None]]] | None = None,
    store: str = "",
) -> MealShortlist:
    """The recipes that fit each planned meal, with their facts. `savings`
    (recipe id -> dollars) is None while the ad is still being matched."""
    from app.modules import pantry as pantry_store
    from app.modules.rag.service import merge_excludes, pantry_coverage, reject_reason
    from app.modules.recipes.ingredients import load_ingredient_table, resolve_ingredient_id
    from app.modules.settings.store import get_store

    settings = get_store().get(user_id)
    excludes = merge_excludes(settings.always_exclude_ingredients, [])
    pantry_items = pantry_store.list_items(user_id)
    table = load_ingredient_table() if pantry_items else {}
    pantry_ids = {
        str(item.get("name", "")).strip().casefold(): resolve_ingredient_id(
            str(item.get("name", "")), table
        )
        for item in pantry_items
        if str(item.get("name", "")).strip()
    }

    fridge = [str(i.get("name", "")).strip() for i in pantry_items
              if str(i.get("name", "")).strip() and is_perishable(str(i.get("name", "")))]
    ratings = _ratings(user_id)

    def make(recipe: Recipe, copies: int, types: list[str], was_guessed: bool) -> MealCandidate:
        keys = _ingredient_keys(recipe)
        have = pantry_coverage(recipe, pantry_items, pantry_ids)
        return MealCandidate(
            recipe_id=recipe.recipe_id,
            title=recipe.title,
            meal_types=types,
            meal_types_guessed=was_guessed,
            total_time_minutes=recipe.total_time_minutes,
            servings=recipe.servings,
            cuisine=recipe.cuisine,
            ingredients=keys,
            pantry=have,
            fridge=[x for x in have if x in fridge],
            sale_savings=None if savings is None else savings.get(recipe.recipe_id, 0.0),
            sale_items=(sale_items or {}).get(recipe.recipe_id, []),
            perishables=_perishables(keys),
            amounts=_amounts(recipe),
            packages=_package_uses(recipe),
            copies=copies,
            rating=ratings.get(recipe.recipe_id) or None,
        )

    out = MealShortlist(store=store, slots={m: n for m, n in req.meals.items() if n > 0},
                        servings=req.servings, fridge=fridge, on_hand=_on_hand(pantry_items),
                        days=max((d for d, _ in plan_slots(req)), default=0))
    notes: list[str] = []
    duplicates = 0
    no_servings = 0
    guessed = 0
    left_out = 0
    # Meal recipes tagged only for meals not on the calendar: the planner
    # may still use them (tags are hints), but they aren't suggested.
    elsewhere: dict[str, list[MealCandidate]] = {}
    for recipe, copies in unique_recipes(recipes):
        duplicates += copies - 1
        types, was_guessed = meal_types(recipe)
        wanted = [m for m in types if m in out.slots]
        if not wanted and not any(m in PLANNED_MEALS for m in types):
            continue  # desserts, sides, snacks: never a meal
        if ratings.get(recipe.recipe_id) == 0:
            left_out += 1  # rated "not for me"
            continue
        if reject_reason(
            recipe, [], excludes, req.max_minutes, allergies=settings.allergies or []
        ):
            left_out += 1
            continue
        candidate = make(recipe, copies, types, was_guessed)
        guessed += was_guessed
        no_servings += recipe.servings is None
        for meal in wanted:
            out.candidates.setdefault(meal, []).append(candidate)
        if not wanted:
            home = next(m for m in types if m in PLANNED_MEALS)
            elsewhere.setdefault(home, []).append(candidate)

    # Meals the person is already making are always on their meal's list,
    # whatever their tags, time or allergens: the person chose them.
    by_id = {r.recipe_id: r for r in recipes}
    made: dict[str, MealCandidate] = {}
    for f in req.fixed:
        recipe = by_id[f.recipe_id]  # checked by the router
        types, was_guessed = meal_types(recipe)
        made[f.recipe_id] = make(recipe, 1, types, was_guessed).model_copy(
            update={"picked_for": "fixed"})

    # Shared ingredients, counted over every fitting recipe so the "share"
    # and "use up" priorities can nominate by them.
    _count_shared(out.candidates)
    out.pool = {meal: list(found) for meal, found in out.candidates.items()}
    for meal, found in elsewhere.items():
        out.pool.setdefault(meal, []).extend(found)
    # The person's own words pick a few first: recipes matching what they
    # asked for, so the planner starts with them in view.
    ranked = search_pool(user_id, req.request, out.pool) if req.request.strip() else []
    for meal, found in out.candidates.items():
        fit = {c.recipe_id: c for c in found}
        asked = [fit[rid].model_copy(update={"picked_for": "request"})
                 for rid in ranked if rid in fit][:REQUEST_PICKS]
        taken = {c.recipe_id for c in asked}
        # A few of the person's favorites, so the planner can make them
        # when the request asks for them.
        loved = [c.model_copy(update={"picked_for": "favorites"})
                 for c in _ranked(found, "favorites", rng or random.Random())
                 if c.recipe_id not in taken][:FAVORITE_PICKS]
        asked += loved
        taken |= {c.recipe_id for c in loved}
        # The person's priorities pick the rest; the cap keeps the
        # planner's input (and cost) small.
        out.candidates[meal] = asked + nominate(
            [c for c in found if c.recipe_id not in taken], req.priorities,
            rng or random.Random(), limit=SHORTLIST - len(asked))
    for f in req.fixed:
        found = out.candidates.setdefault(f.meal, [])
        found[:] = [c for c in found if c.recipe_id != f.recipe_id]
        found.append(made[f.recipe_id])
    # Counted again over the shortlist alone: the planner is told how many
    # *shortlisted* recipes share each ingredient, not ones it never sees.
    _count_shared(out.candidates)

    for meal, count in out.slots.items():
        have = len(out.candidates.get(meal, []))
        if have == 0:
            notes.append(f"No recipe fits {meal}. Tag some recipes \"{meal}\" on the recipe page.")
        elif have < count:
            notes.append(
                f"Only {have} recipe{'s' if have != 1 else ''} fit {meal} for {count} "
                f"meals, so some will repeat or be leftovers."
            )
    if duplicates:
        notes.append(f"{duplicates} duplicate copies of recipes were counted once.")
    if guessed:
        notes.append(
            f"{guessed} recipe{'s have' if guessed != 1 else ' has'} meal types guessed from "
            "the title. Fix them with meal tags on the recipe page."
        )
    if no_servings:
        notes.append(
            f"{no_servings} recipe{'s have' if no_servings != 1 else ' has'} no servings, "
            "so leftovers can't be counted for them."
        )
    if left_out:
        notes.append(f"{left_out} left out for allergies, excluded ingredients, time or a \"not for me\" rating.")
    if savings is None and "sale" in req.priorities:
        notes.append("Sale savings are still loading. Try again in a minute.")
    out.notes = notes
    return out


# Shortlists shown to people, so Choose my meals plans from the same one
# (building it again would pick different random recipes). In memory only.
_SAVED_KEEP = 50
_saved_lock = threading.Lock()
_saved: dict[str, tuple[str, MealPlanRequest, MealShortlist]] = {}


def remember(user_id: str, req: MealPlanRequest, short: MealShortlist) -> MealShortlist:
    """Save a shortlist and the form it came from; returns it with its id."""
    short = short.model_copy(update={"shortlist_id": uuid.uuid4().hex})
    with _saved_lock:
        _saved[short.shortlist_id] = (user_id, req, short)
        for old in list(_saved)[:-_SAVED_KEEP]:
            del _saved[old]
    return short


def recall(user_id: str, shortlist_id: str) -> tuple[MealPlanRequest, MealShortlist] | None:
    """The saved form and shortlist, or None if gone or someone else's."""
    with _saved_lock:
        found = _saved.get(shortlist_id)
    if found is None or found[0] != user_id:
        return None
    return found[1], found[2]


def _on_hand(pantry_items: list[dict]) -> dict[str, float]:
    """Package-table item -> how much of it the pantry has."""
    from app.modules.shop import packages

    out: dict[str, float] = {}
    for i in pantry_items:
        found = packages.on_hand(str(i.get("name", "")), i.get("quantity"))
        if found and found[1]:
            out[found[0].name] = out.get(found[0].name, 0.0) + found[1]
    return out


def _count_shared(candidates: dict[str, list[MealCandidate]]) -> None:
    """Set each candidate's `shared`: how many other recipes in
    `candidates` (any meal) use each of its ingredients."""
    users: dict[str, set[str]] = {}
    for found in candidates.values():
        for c in found:
            for key in c.ingredients:
                users.setdefault(key, set()).add(c.recipe_id)
    for found in candidates.values():
        for c in found:
            c.shared = {k: len(users[k]) - 1 for k in c.ingredients if len(users[k]) > 1}


def plan_slots(req: MealPlanRequest) -> list[tuple[int, str]]:
    """(day, meal) for every meal to plan, in calendar order."""
    if req.slots:
        found = {(s.day, s.meal) for s in req.slots}
    else:
        found = {(day, meal) for meal, n in req.meals.items() for day in range(1, n + 1)}
    return sorted(found, key=lambda s: (s[0], PLANNED_MEALS.index(s[1])))


def check(req: MealPlanRequest) -> str | None:
    """Why the form can't be used, or None."""
    if not any(req.meals.get(m, 0) for m in PLANNED_MEALS):
        return "Plan at least one meal."
    if len(set(req.priorities)) != len(req.priorities):
        return "Pick different priorities."
    unknown = [p for p in req.priorities if p not in AVAILABLE]
    if unknown:
        return "That priority is coming soon."
    slots = [(f.day, f.meal) for f in req.fixed]
    if len(set(slots)) != len(slots):
        return "Two meals you're making are on the same day and meal."
    if req.slots:
        wanted = [(s.day, s.meal) for s in req.slots]
        if len(set(wanted)) != len(wanted):
            return "A meal is on the calendar twice."
        if not set(slots) <= set(wanted):
            return "A meal you're making isn't on the calendar. Add it or remove it."
        return None
    for f in req.fixed:
        if f.day > req.meals.get(f.meal, 0):
            return (f"You're making something for day {f.day} {f.meal}, but the plan "
                    f"has {req.meals.get(f.meal, 0)} {f.meal}s. Plan more {f.meal}s "
                    "or remove that meal.")
    return None


# --- scoring a plan: how well it does on each priority, 0-100 ---

# How much the person's 1st, 2nd and 3rd priority count in the total.
WEIGHTS = (3, 3, 2, 1)
SWAPS = 3  # swaps offered per priority, at most

# Main proteins, for "no repeated protein on nearby days".
_PROTEINS = {
    "chicken", "beef", "pork", "turkey", "steak", "fish", "salmon", "tilapia",
    "cod", "shrimp", "sausage", "bacon", "ham", "tofu", "lamb",
}

_Measure = tuple[float | None, str]  # (0-100 or None, the measure in words)

# The same main protein this many dinners in a row is too much of it.
PROTEIN_STREAK = 3
STREAK_PENALTY = 20.0  # points off the optimizer's total, per streak
_SAME_PROTEIN = {"steak": "beef", "ham": "pork", "bacon": "pork", "tilapia": "fish",
                 "cod": "fish"}
_NOT_PROTEIN = re.compile(r"\b(broth|stock|bouillon|base|flavou?r|seasoning)\b")


def proteins(c: MealCandidate) -> set[str]:
    """The recipe's main proteins (chicken, beef...), from its ingredients;
    chicken broth and the like don't count."""
    found = set()
    for name in c.ingredients:
        name = name.casefold()
        if _NOT_PROTEIN.search(name):
            continue
        for w in set(re.findall(r"[a-z]+", name)) & _PROTEINS:
            found.add(_SAME_PROTEIN.get(w, w))
    return found


def protein_streaks(plan: list[PlannedMeal],
                    by_id: dict[str, MealCandidate]) -> list[tuple[str, list[int]]]:
    """(protein, days) for every run of PROTEIN_STREAK or more dinners in a
    row (leftovers count: they're eaten too) with the same main protein."""
    eaten: dict[int, set[str]] = {}
    for p in plan:
        if p.meal == "dinner" and p.recipe_id in by_id:
            eaten.setdefault(p.day, set()).update(proteins(by_id[p.recipe_id]))
    out = []
    for name in sorted(set().union(*eaten.values()) if eaten else set()):
        days = sorted(d for d, found in eaten.items() if name in found)
        run: list[int] = []
        for d in days + [None]:
            if d is not None and run and d == run[-1] + 1:
                run.append(d)
                continue
            if len(run) >= PROTEIN_STREAK:
                out.append((name, run))
            run = [d] if d is not None else []
    return out


class _Scoring:
    """One plan, ready to measure: the recipes it cooks and the shortlist
    it was chosen from (for "the best it could have done")."""

    def __init__(self, meals: list[PlannedMeal], short: MealShortlist) -> None:
        self.by_id = {c.recipe_id: c for found in short.candidates.values() for c in found}
        self.pool = list(self.by_id.values())
        self.meals = [p for p in meals if p.recipe_id in self.by_id]
        self.cooked_meals = [p for p in self.meals if p.leftovers_from_day is None]
        # Each recipe cooked counts once, however many meals it's eaten at.
        self.cooked = list({p.recipe_id: self.by_id[p.recipe_id] for p in self.cooked_meals}.values())
        self.days = short.days or max(short.slots.values(), default=1)
        self.servings = short.servings
        self.on_hand = short.on_hand
        self.fridge = short.fridge
        self._buys: list | None = None

    def batches(self) -> dict[tuple[int, str], float]:
        """(day, recipe) -> times each cooked recipe is made: enough for its
        meal and its leftovers, to a half batch (as the plan shows it)."""
        eaters: Counter[tuple[int, str]] = Counter()
        for p in self.meals:
            eaters[(p.leftovers_from_day or p.day, p.recipe_id)] += self.servings
        out = {}
        for p in self.cooked_meals:
            serves = self.by_id[p.recipe_id].servings
            need = eaters[(p.day, p.recipe_id)]
            out[(p.day, p.recipe_id)] = (max(0.5, math.ceil(need / serves * 2) / 2)
                                         if serves else 1.0)
        return out

    def needs(self) -> tuple[dict[str, float], dict[str, int]]:
        """Table item -> how much the plan uses, and the first day it does."""
        need: dict[str, float] = {}
        first: dict[str, int] = {}
        for (day, rid), times in sorted(self.batches().items()):
            for name, amount in self.by_id[rid].packages.items():
                need[name] = need.get(name, 0.0) + amount * times
                first.setdefault(name, day)
        return need, first

    def buys(self) -> list:
        """The packages.Buy for each table item the plan uses more of than
        the pantry has."""
        if self._buys is None:
            from app.modules.shop import packages

            need, _ = self.needs()
            self._buys = [packages.buy(n, v - self.on_hand.get(n, 0.0))
                          for n, v in sorted(need.items()) if v > self.on_hand.get(n, 0.0)]
        return self._buys

    def best_sum(self, value: Callable[[MealCandidate], float]) -> float:
        """The most `value` this many cooked recipes could add up to."""
        return sum(sorted((value(c) for c in self.pool), reverse=True)[: len(self.cooked)])


def _sale(s: _Scoring) -> _Measure:
    if all(c.sale_savings is None for c in s.pool):
        return None, "sale prices aren't matched yet"
    saved = sum(c.sale_savings or 0.0 for c in s.cooked)
    best = s.best_sum(lambda c: c.sale_savings or 0.0)
    if best <= 0:
        return None, "nothing on sale fits these recipes"
    return 100 * saved / best, f"${saved:.2f} saved"


def _favorites(s: _Scoring) -> _Measure:
    """Recipes the person rated: 5 stars counts most, 3 the least."""
    def value(c: MealCandidate) -> float:
        return max(0, (c.rating or 0) - 2)

    best = s.best_sum(value)
    if best <= 0:
        return None, "no recipes rated 3 stars or more"
    loved = sum(1 for c in s.cooked if (c.rating or 0) >= 4)
    return 100 * sum(value(c) for c in s.cooked) / best, f"{loved} rated 4+ stars"


def _cost(s: _Scoring) -> _Measure:
    """What the cooked recipes cost, against the cheapest ones that could
    have been cooked instead."""
    known = sorted(c.cost for c in s.pool if c.cost is not None)
    spent = [c.cost for c in s.cooked if c.cost is not None]
    if not known or not spent:
        return None, "prices aren't in yet"
    low, total = sum(known[: len(spent)]), sum(spent)
    detail = f"about ${total / len(spent):.2f} a meal"
    return (100.0 if total <= 0 else 100 * low / total), detail


def _ratings(user_id: str) -> dict[str, int | None]:
    """The person's star ratings by recipe id; none if they can't be read."""
    from app.modules.recipes import marks

    try:
        return marks.ratings_for_user(user_id)
    except Exception:  # noqa: BLE001 - plan without ratings
        logger.info("recipe ratings not readable", exc_info=True)
        return {}


def _quick(s: _Scoring) -> _Measure:
    times = [c.total_time_minutes for c in s.cooked if c.total_time_minutes is not None]
    pool = sorted(c.total_time_minutes for c in s.pool if c.total_time_minutes is not None)
    if not times:
        return None, "no cook times"
    avg = sum(times) / len(times)
    n = len(times)
    best, worst = sum(pool[:n]) / n, sum(pool[-n:]) / n
    score = 100.0 if worst <= best else 100 * (worst - avg) / (worst - best)
    return score, f"{avg:.0f} min on average"


def _fridge(s: _Scoring) -> _Measure:
    """How much of each perishable in the pantry the plan uses (by amount
    when the pantry gives one), a little less the later in the week."""
    from app.modules.shop import packages

    if not s.fridge:
        return None, "nothing perishable in your pantry"
    need, first = s.needs()
    credits = []
    unused = []
    for name in s.fridge:
        item = packages.find(name)
        have = s.on_hand.get(item.name) if item else None
        if item and have:
            used = min(1.0, need.get(item.name, 0.0) / have)
            day = first.get(item.name)
        else:
            days = [p.day for p in s.cooked_meals if name in s.by_id[p.recipe_id].fridge]
            used, day = (1.0, min(days)) if days else (0.0, None)
        if day is not None and s.days > 1:
            used *= 1 - 0.25 * (day - 1) / (s.days - 1)  # sooner is fresher
        credits.append(used)
        if used < 0.5:
            unused.append(name)
    detail = ("not used up: " + ", ".join(unused[:3]) if unused
              else "uses up what's in your fridge")
    return 100 * sum(credits) / len(credits), detail


def _staples(c: MealCandidate) -> int:
    return sum(1 for x in c.pantry if x not in c.fridge)


def _pantry(s: _Scoring) -> _Measure:
    used = sum(_staples(c) for c in s.cooked)
    best = s.best_sum(_staples)
    if best <= 0:
        return None, "none of these recipes use pantry items"
    return 100 * used / best, f"{used} pantry item{'s' if used != 1 else ''} used"


def _share(s: _Scoring) -> _Measure:
    counts = Counter(k for c in s.cooked for k in c.ingredients)
    lines = sum(counts.values())
    if not lines:
        return None, "no ingredients"
    shared = sum(n for n in counts.values() if n > 1)
    return 100 * shared / lines, f"{shared} of {lines} ingredients used by more than one meal"


def _perishable_packages(c: MealCandidate) -> int:
    from app.modules.shop.packages import ITEM

    return sum(1 for k in c.packages if ITEM[k].perishable)


# How much leftovers of an ingredient that keeps (rice, cans) count
# against the plan, next to a perishable's.
_KEEPS = 0.2


def _use_up(s: _Scoring) -> _Measure:
    buys = s.buys()
    if not buys:
        return None, "the recipes don't measure ingredients the app knows package sizes for"
    weight = {b.item.name: 1.0 if b.item.perishable else _KEEPS for b in buys}
    wasted = sum(weight[b.item.name] * b.left / b.bought for b in buys)
    score = 100 * (1 - wasted / sum(weight.values()))
    from app.modules.shop.packages import show

    worst = sorted((b for b in buys if b.item.perishable and b.left / b.bought >= 0.1),
                   key=lambda b: -b.left / b.bought)[:3]
    detail = ("left over: " + ", ".join(f"{show(b.item, b.left)} {b.item.name}" for b in worst)
              if worst else "every perishable package used up")
    return score, detail


def _avoid_specialty(s: _Scoring) -> _Measure:
    counts = Counter(k for c in s.cooked for k in c.ingredients)
    if not counts:
        return None, "no ingredients"
    once = sum(1 for n in counts.values() if n == 1)
    return 100 * (1 - once / len(counts)), f"{once} ingredient{'s' if once != 1 else ''} used by only one meal"


def _perishables_early(s: _Scoring) -> _Measure:
    days = [p.day for p in s.cooked_meals if s.by_id[p.recipe_id].perishables]
    if not days:
        return 100.0, "no perishables"
    if s.days <= 1:
        return 100.0, "a one-day plan"
    credit = [(s.days - d) / (s.days - 1) for d in days]
    return 100 * sum(credit) / len(credit), "perishables cooked on day " + ", ".join(
        str(d) for d in sorted(set(days)))


def _variety(s: _Scoring) -> _Measure:
    def tags(p: PlannedMeal) -> set[str]:
        c = s.by_id[p.recipe_id]
        words = {w for k in c.ingredients for w in re.findall(r"[a-z]+", k)}
        found = {f"protein:{w}" for w in words & _PROTEINS}
        if c.cuisine:
            found.add(f"cuisine:{c.cuisine.casefold()}")
        return found

    meals = [(p.day, tags(p)) for p in s.meals]
    pairs = repeats = 0
    for i, (day_a, a) in enumerate(meals):
        for day_b, b in meals[i + 1:]:
            if abs(day_a - day_b) <= 1:
                pairs += 1
                repeats += bool(a & b)
    if not pairs:
        return 100.0, "no meals on nearby days"
    return 100 * (1 - repeats / pairs), (
        f"{repeats} nearby repeat{'s' if repeats != 1 else ''} of a protein or cuisine")


# Priority id -> how a plan does on it. Priorities missing here (calendar)
# aren't measured by code.
MEASURES: dict[str, Callable[[_Scoring], _Measure]] = {
    "sale": _sale,
    "favorites": _favorites,
    "cost_per_serving": _cost,
    "quick": _quick,
    "fridge": _fridge,
    "pantry": _pantry,
    "share": _share,
    "use_up": _use_up,
    "avoid_specialty": _avoid_specialty,
    "perishables_early": _perishables_early,
    "variety": _variety,
}


# Goals that are taste or judgment, not counting: the planner agent handles
# them itself (prefer/avoid), like any wish the person types. Code still
# scores them for the Shop page's own priorities.
JUDGMENT = {"favorites", "quick", "variety"}

# The goals the planner can focus a plan on: the ones that need counting
# across the whole week (amounts, packages, dollars, days), where code is exact.
FOCUS = [p.id for p in PRIORITIES if p.id in MEASURES and p.id not in JUDGMENT]


def _priority_label(pid: str) -> str:
    return next((p.label for p in PRIORITIES if p.id == pid), pid)


def score_plan(
    meals: list[PlannedMeal], short: MealShortlist, priorities: list[str]
) -> PlanScore:
    """Each priority's 0-100 score, and the total weighted by the person's
    order (3/2/1). A priority that can't be measured is left out of the
    total."""
    s = _Scoring(meals, short)
    out: list[PriorityScore] = []
    for rank, pid in enumerate(priorities, 1):
        weight = WEIGHTS[rank - 1] if rank <= len(WEIGHTS) else 1
        measure = MEASURES.get(pid)
        score, detail = measure(s) if measure and s.meals else (None, "not measured")
        if score is not None:
            score = round(min(100.0, max(0.0, score)), 1)
        out.append(PriorityScore(
            id=pid, label=_priority_label(pid), rank=rank, weight=weight,
            score=score, detail=detail,
        ))
    scored = [p for p in out if p.score is not None]
    total = None
    if scored:
        total = round(sum(p.score * p.weight for p in scored) / sum(p.weight for p in scored), 1)
    return PlanScore(total=total, priorities=out)


def shopping(meals: list[PlannedMeal], short: MealShortlist) -> list[PackageBuy]:
    """Whole packages to buy for the plan, perishables first, most left
    over first."""
    from app.modules.shop.packages import show

    from app.modules.shop.packages import ITEM

    s = _Scoring(meals, short)
    bought = {b.item.name: b for b in s.buys()}
    out = []
    for name, need in s.needs()[0].items():
        item, b = ITEM[name], bought.get(name)
        have = s.on_hand.get(name, 0.0)
        # Left over: what's left of new packages, or of the pantry's.
        left = b.left if b else have - need
        total = (b.bought if b else 0.0) + have
        out.append(PackageBuy(
            item=name, need=show(item, need), have=show(item, have) if have else "",
            buy=" + ".join(show(item, x) for x in b.packages) if b else "",
            left=show(item, left), left_share=round(left / total, 2) if total else 0,
            perishable=item.perishable,
        ))
    return sorted(out, key=lambda p: (not p.perishable, -p.left_share, p.item))


def groceries(meals: list[PlannedMeal], short: MealShortlist) -> list[GroceryItem]:
    """Every ingredient the plan's cooked recipes need: whole packages for
    the ones the package table knows, the recipes' amounts for the rest.
    Things to buy first (perishables first), then what the pantry covers."""
    from app.modules.shop import packages
    from app.modules.shop.sale_match import group_key

    s = _Scoring(meals, short)
    packs = {p.item: p for p in shopping(meals, short)}
    rows: dict[str, GroceryItem] = {}
    amounts: dict[str, list[str]] = {}
    pantry: set[str] = set()
    for (_day, rid), times in sorted(s.batches().items()):
        c = s.by_id[rid]
        sales = {group_key(i): ad for i, ad, _ in c.sale_items}
        for key in c.ingredients:
            item = packages.find(key)
            name = item.name if item is not None and item.name in packs else key
            row = rows.setdefault(name, GroceryItem(
                name=name, perishable=is_perishable(key)))
            if c.title not in row.recipes:
                row.recipes.append(c.title)
            if key in sales and not row.on_sale:
                row.on_sale = sales[key] or "on sale"
            if key in c.pantry:
                pantry.add(name)
            if name not in packs and key in c.amounts:
                amounts.setdefault(name, []).append(
                    c.amounts[key] + (f" ×{times:g}" if times != 1 else ""))
    for name, row in rows.items():
        if name in packs:
            p = packs[name]
            row.need, row.have, row.buy = p.need, p.have, p.buy
            row.left = p.left if p.left_share > 0 else ""
            continue
        row.need = " + ".join(amounts.get(name, []))
        if name in pantry:
            row.have = "some"
        else:
            row.buy = row.need or "some"
    return sorted(rows.values(), key=lambda r: (not r.buy, not r.perishable, r.name))


def best_swaps(
    pid: str,
    meals: list[PlannedMeal],
    short: MealShortlist,
    priorities: list[str],
    limit: int = SWAPS,
    fixed: set[tuple[int, str]] | frozenset[tuple[int, str]] = frozenset(),
) -> list[PlanSwap]:
    """The changes that raise `pid`'s score the most, best first, with what
    each does to the weighted total. None when code can't measure `pid`.

    Only cooked meals are swapped, to a recipe from that meal's shortlist
    not already in the plan. A meal whose dish is eaten again as leftovers
    is left alone (changing it would change those meals too). Each recipe
    is offered for one slot only, its best.
    """
    if pid not in MEASURES:
        return []
    order = list(dict.fromkeys([*priorities, pid]))

    def scores(plan: list[PlannedMeal]) -> tuple[float | None, float | None]:
        card = score_plan(plan, short, order)
        mine = next(p.score for p in card.priorities if p.id == pid)
        # The total is over the person's own priorities only.
        total = score_plan(plan, short, priorities).total if pid not in priorities else card.total
        return mine, total

    now, now_total = scores(meals)
    if now is None:
        return []
    fed = {(p.leftovers_from_day, p.recipe_id) for p in meals if p.leftovers_from_day}
    used = {p.recipe_id for p in meals}
    found: list[PlanSwap] = []
    for n, p in enumerate(meals):
        if (p.leftovers_from_day is not None or (p.day, p.recipe_id) in fed
                or (p.day, p.meal) in fixed):
            continue
        for c in short.candidates.get(p.meal, []):
            if c.recipe_id in used:
                continue
            tried = [*meals[:n], p.model_copy(update={"recipe_id": c.recipe_id, "title": c.title}),
                     *meals[n + 1:]]
            mine, total = scores(tried)
            if mine is None or mine - now < 0.05:
                continue
            found.append(PlanSwap(
                day=p.day, meal=p.meal, recipe_id=c.recipe_id, title=c.title,
                replaces=p.title, gain=round(mine - now, 1),
                total_change=None if total is None or now_total is None
                else round(total - now_total, 1),
            ))
    found.sort(key=lambda w: (-w.gain, -(w.total_change or 0.0), w.day, w.meal))
    out: list[PlanSwap] = []
    slots: set[tuple[int, str]] = set()
    recipes: set[str] = set()
    for w in found:
        if (w.day, w.meal) in slots or w.recipe_id in recipes:
            continue
        slots.add((w.day, w.meal))
        recipes.add(w.recipe_id)
        out.append(w)
    return out[:limit]


# How much the planner's "prefer these" counts: a plan cooking only
# preferred recipes gains this many points on the 0-100 total. It comes
# from the person's words, so it outweighs the scores: preferred recipes
# are used where they can be, and the scores choose among them.
PREFER_BONUS = 100.0


# Dishes that don't keep as leftovers, by their title: leafy salads wilt,
# fresh rolls dry out, fried and crispy food goes soggy. Salads of pasta,
# grains, beans and the like keep fine, as do fried rice and stir-fries.
_LEAFY_SALAD = re.compile(r"\bsalads?\b", re.I)
_SALAD_KEEPS = re.compile(
    r"\b(pasta|orzo|tortellini|macaroni|potato|chickpeas?|lentils?|beans?|rice|grains?|"
    r"quinoa|couscous|farro|kale|coleslaw|slaw)\b", re.I)
_FRESH_ROLLS = re.compile(r"\b(spring|summer) rolls?\b|\blettuce wraps?\b", re.I)
_SOGGY = re.compile(
    r"\b(fries|chips|crispy|crisp|nachos|tostadas?|tempura|nuggets?|fried)\b", re.I)
_SOGGY_FINE = re.compile(r"\bfried rice\b|\bstir[- ]?fr(y|ied)\b", re.I)


def keeps_badly(title: str) -> str | None:
    """Why a dish doesn't keep as leftovers, or None if it does."""
    if _FRESH_ROLLS.search(title):
        return "fresh rolls and lettuce wraps don't keep"
    if _LEAFY_SALAD.search(title) and not _SALAD_KEEPS.search(title):
        return "a leafy salad wilts"
    if _SOGGY.search(_SOGGY_FINE.sub("", title)):
        return "fried or crispy food goes soggy"
    return None


# A recipe that doesn't say how long it takes is only planned on an evening
# with at least this much free time (an "Open" evening on the Plan page).
UNKNOWN_TIME_MINUTES = 60


def fits_time(c: MealCandidate, limit: int | None) -> bool:
    """Whether a recipe fits an evening with `limit` free minutes (None: no limit)."""
    if limit is None:
        return True
    if c.total_time_minutes is None:
        return limit >= UNKNOWN_TIME_MINUTES
    return c.total_time_minutes <= limit


def optimize(
    slots: list[tuple[int, str]],
    short: MealShortlist,
    priorities: list[str],
    rounds: int = 12,
    fixed: dict[tuple[int, str], str] | None = None,
    *,
    links: dict[tuple[int, str], tuple[int, str]] | None = None,
    avoid: set[str] | frozenset[str] = frozenset(),
    prefer: set[str] | frozenset[str] = frozenset(),
    choose_from: dict[tuple[int, str], set[str]] | None = None,
    minutes: dict[tuple[int, str], int] | None = None,
) -> list[PlannedMeal]:
    """The plan that scores best by code's measures, within the planner
    agent's instructions.

    Fills each slot in turn with the recipe that raises the weighted total
    most, then improves it: each round makes the single best change, either
    another recipe in one meal or two meals trading places, until no change
    helps. A recipe is cooked twice only when a meal has fewer recipes than
    slots.

    - `fixed`: (day, meal) -> recipe id, kept as is.
    - `links`: (day, meal) -> the earlier (day, meal) it's leftovers of;
      that meal isn't cooked, and the cooked one is made big enough. The
      cooked one is a dish that keeps (see keeps_badly).
    - `avoid`: recipe ids never cooked; `prefer`: recipe ids worth
      PREFER_BONUS more; `choose_from`: (day, meal) -> the only recipe ids
      allowed there.
    - `minutes`: (day, meal) -> the free minutes to cook it (the person's
      calendar). A recipe that takes longer isn't cooked there, nor one with
      no time on an evening under UNKNOWN_TIME_MINUTES; a meal no recipe
      fits is left empty, for leftovers or a quicker recipe.
    """
    fixed = fixed or {}
    links = links or {}
    choose_from = choose_from or {}
    minutes = minutes or {}
    by_id = {c.recipe_id: c for found in short.candidates.values() for c in found}
    cook_slots = [s for s in slots if s not in links]
    sources = set(links.values())
    order = {s: n for n, s in enumerate(slots)}

    def options(day: int, kind: str) -> list[MealCandidate]:
        """A meal's own (tagged) candidates, plus any the planner chose for
        it: meal tags are a default, not a rule."""
        only = choose_from.get((day, kind))
        if only is not None:
            found = [c for c in by_id.values() if c.recipe_id in only]
        else:
            found = list(short.candidates.get(kind, []))
            seen = {c.recipe_id for c in found}
            found += [c for c in by_id.values() if c.recipe_id in prefer
                      and c.recipe_id not in seen]
        limit = minutes.get((day, kind))
        feeds = (day, kind) in sources  # its leftovers are eaten later
        return [c for c in found if c.recipe_id not in avoid and fits_time(c, limit)
                and not (feeds and keeps_badly(c.title))]

    def full(plan: list[PlannedMeal]) -> list[PlannedMeal]:
        """The cooked meals and the leftover meals they feed."""
        at = {(p.day, p.meal): p for p in plan}
        out = list(plan)
        for (day, kind), source in links.items():
            if (src := at.get(source)) is not None:
                out.append(PlannedMeal(day=day, meal=kind, recipe_id=src.recipe_id,
                                       title=src.title, leftovers_from_day=src.day))
        return sorted(out, key=lambda p: order.get((p.day, p.meal), 0))

    def total(plan: list[PlannedMeal]) -> float:
        whole = full(plan)
        found = score_plan(whole, short, priorities).total or 0.0
        found -= STREAK_PENALTY * len(protein_streaks(whole, by_id))
        if prefer and plan:
            found += PREFER_BONUS * sum(p.recipe_id in prefer for p in plan) / len(plan)
        return found

    def meal(day: int, kind: str, c: MealCandidate) -> PlannedMeal:
        return PlannedMeal(day=day, meal=kind, recipe_id=c.recipe_id, title=c.title)

    plan: list[PlannedMeal] = []
    for day, kind in cook_slots:
        if (day, kind) in fixed and fixed[(day, kind)] in by_id:
            plan.append(meal(day, kind, by_id[fixed[(day, kind)]]))
            continue
        found = options(day, kind)
        if not found:
            continue
        used = {p.recipe_id for p in plan} | set(fixed.values())
        fresh = [c for c in found if c.recipe_id not in used] or found
        # Ties keep the first: the shortlist's order.
        best = max(fresh, key=lambda c: total([*plan, meal(day, kind, c)]))
        plan.append(meal(day, kind, best))

    now = total(plan)
    for _round in range(rounds):
        best_plan, best_total = None, now + 0.05  # a real gain, not rounding
        used = {p.recipe_id for p in plan}
        for n, p in enumerate(plan):
            if (p.day, p.meal) in fixed:
                continue
            allowed = options(p.day, p.meal)
            room = len(allowed) >= sum(1 for q in plan if q.meal == p.meal)
            for c in allowed:
                if c.recipe_id == p.recipe_id or (room and c.recipe_id in used):
                    continue
                tried = [*plan[:n], meal(p.day, p.meal, c), *plan[n + 1:]]
                if (t := total(tried)) > best_total:
                    best_plan, best_total = tried, t
            for m in range(n + 1, len(plan)):
                q = plan[m]
                if (q.meal != p.meal or q.recipe_id == p.recipe_id
                        or (q.day, q.meal) in fixed):
                    continue
                # Both recipes must be allowed where they'd move to.
                if (q.recipe_id not in {c.recipe_id for c in allowed}
                        or p.recipe_id not in {c.recipe_id for c in options(q.day, q.meal)}):
                    continue
                tried = list(plan)
                tried[n] = p.model_copy(update={"recipe_id": q.recipe_id, "title": q.title})
                tried[m] = q.model_copy(update={"recipe_id": p.recipe_id, "title": p.title})
                if (t := total(tried)) > best_total:
                    best_plan, best_total = tried, t
        if best_plan is None:
            break
        plan, now = best_plan, best_total
    return full(plan)
