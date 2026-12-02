"""Choose recipes, step 1: the form's choices and the shortlist (no AI).

The person says how many breakfasts, lunches and dinners to plan, the
servings, and their top three priorities. Code then finds the recipes that
fit each meal and works out the facts the debaters will argue from (time,
pantry overlap, sale savings, ingredients shared with other recipes,
perishables), so no model has to guess them.
"""

from __future__ import annotations

import random
import re
import threading
import uuid
from functools import lru_cache
from typing import Callable

from app.modules.recipes.schemas import Recipe
from app.modules.shop.schemas import (
    MealCandidate,
    MealPlanRequest,
    MealShortlist,
    Priority,
)

MEAL_TYPES = ("breakfast", "lunch", "dinner", "side", "dessert", "snack")
PLANNED_MEALS = ("breakfast", "lunch", "dinner")
SHORTLIST = 30  # recipes per meal, at most
QUICK_LUNCH = 30  # minutes: a dinner this quick is a lunch too

# (id, label, group, available now)
PRIORITIES: list[Priority] = [
    Priority(id=i, label=label, group=group, available=ok)
    for i, label, group, ok in [
        ("pantry", "Use ingredients I already have", "Money", True),
        ("sale", "Use sale ingredients", "Money", True),
        ("use_up", "Use up what I buy (whole packages)", "Money", True),
        ("share", "Share ingredients across meals", "Money", True),
        ("avoid_specialty", "Avoid single-use specialty items", "Money", True),
        ("cost_per_serving", "Lowest cost per serving", "Money", False),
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
        ("favorites", "Favorites I've rated highly", "Enjoyment", False),
        ("try_new", "Try something new", "Enjoyment", False),
        ("kid_friendly", "Kid-friendly", "Enjoyment", False),
    ]
]
AVAILABLE = {p.id for p in PRIORITIES if p.available}

# Title words -> meal types, checked in order; the first rule that hits wins.
# Only a guess: the person corrects it with meal tags on the recipe page.
_TITLE_RULES: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("breakfast", "pancake", "waffle", "french toast", "oatmeal", "granola",
      "muffin", "cinnamon roll", "smoothie", "omelet", "omelette", "frittata",
      "quiche", "scone", "crepe", "hash brown"), ("breakfast",)),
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
    from app.modules.shop.sale_match import _group_key, _optional

    keys = (_group_key(i.name) for i in recipe.ingredients if not _optional(i))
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
    from app.modules.shop.sale_match import _group_key, _optional

    out: dict[str, str] = {}
    for i in recipe.ingredients:
        key = _group_key(i.name)
        amount = " ".join(p for p in (i.quantity, i.unit) if p)
        if key and amount and not _optional(i) and key not in out:
            out[key] = amount
    return out


def _perishables(keys: list[str]) -> list[str]:
    return [k for k in keys if set(re.findall(r"[a-z]+", k)) & _PERISHABLE]


# --- nominations: each priority picks recipes for the shortlist ---

# Picks per priority, by its place in the person's order; then random ones.
NOMINATIONS = (12, 8, 5)
RANDOM_PICKS = 5

# How each priority scores a recipe (higher is better). None: the recipe
# doesn't show the priority at all, so it isn't nominated for it.
_SCORES: dict[str, Callable[[MealCandidate], float | None]] = {
    "pantry": lambda c: len(c.pantry) or None,
    "sale": lambda c: c.sale_savings or None,
    "quick": lambda c: -c.total_time_minutes if c.total_time_minutes else None,
    "share": lambda c: len(c.shared) or None,
    # Shared ingredients the recipe gives an amount for: the planner adds
    # those up to whole packages, so a shared line without one can't help.
    "use_up": lambda c: sum(1 for k in c.shared if k in c.amounts) or None,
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
    found: list[MealCandidate], priorities: list[str], rng: random.Random
) -> list[MealCandidate]:
    """Up to SHORTLIST recipes: the person's first priority picks the most,
    then the second and third, then a few at random for variety. Each pick
    says which priority picked it."""
    if len(found) <= SHORTLIST:
        return sorted(found, key=lambda c: c.title.casefold())
    chosen: dict[str, MealCandidate] = {}
    spare = 0  # picks a priority couldn't use, passed on to the random ones
    for pid, quota in zip(priorities, NOMINATIONS):
        taken = 0
        for c in _ranked(found, pid, rng):
            if taken == quota:
                break
            if c.recipe_id not in chosen:
                chosen[c.recipe_id] = c.model_copy(update={"picked_for": pid})
                taken += 1
        spare += quota - taken
    spare += sum(NOMINATIONS[len(priorities):])
    rest = [c for c in found if c.recipe_id not in chosen]
    for c in rng.sample(rest, min(len(rest), RANDOM_PICKS + spare, SHORTLIST - len(chosen))):
        chosen[c.recipe_id] = c.model_copy(update={"picked_for": "random"})
    return list(chosen.values())


def shortlist(
    user_id: str,
    req: MealPlanRequest,
    recipes: list[Recipe],
    *,
    savings: dict[str, float] | None,
    rng: random.Random | None = None,
) -> MealShortlist:
    """The recipes that fit each planned meal, with their facts. `savings`
    (recipe id -> dollars) is None while the ad is still being matched."""
    from app.modules import pantry as pantry_store
    from app.modules.rag.service import _merge_excludes, _pantry_coverage, _reject_reason
    from app.modules.recipes.ingredients import load_ingredient_table, resolve_ingredient_id
    from app.modules.settings.store import get_store

    settings = get_store().get(user_id)
    excludes = _merge_excludes(settings.always_exclude_ingredients, [])
    pantry_items = pantry_store.list_items(user_id)
    table = load_ingredient_table() if pantry_items else {}
    pantry_ids = {
        str(item.get("name", "")).strip().casefold(): resolve_ingredient_id(
            str(item.get("name", "")), table
        )
        for item in pantry_items
        if str(item.get("name", "")).strip()
    }

    out = MealShortlist(slots={m: n for m, n in req.meals.items() if n > 0})
    notes: list[str] = []
    duplicates = 0
    no_servings = 0
    guessed = 0
    left_out = 0
    for recipe, copies in unique_recipes(recipes):
        duplicates += copies - 1
        types, was_guessed = meal_types(recipe)
        wanted = [m for m in types if m in out.slots]
        if not wanted:
            continue
        if _reject_reason(
            recipe, [], excludes, req.max_minutes, allergies=settings.allergies or []
        ):
            left_out += 1
            continue
        keys = _ingredient_keys(recipe)
        candidate = MealCandidate(
            recipe_id=recipe.recipe_id,
            title=recipe.title,
            meal_types=types,
            meal_types_guessed=was_guessed,
            total_time_minutes=recipe.total_time_minutes,
            servings=recipe.servings,
            cuisine=recipe.cuisine,
            ingredients=keys,
            pantry=_pantry_coverage(recipe, pantry_items, pantry_ids),
            sale_savings=None if savings is None else savings.get(recipe.recipe_id, 0.0),
            perishables=_perishables(keys),
            amounts=_amounts(recipe),
            copies=copies,
        )
        guessed += was_guessed
        no_servings += recipe.servings is None
        for meal in wanted:
            out.candidates.setdefault(meal, []).append(candidate)

    # Shared ingredients, counted over every fitting recipe so the "share"
    # and "use up" priorities can nominate by them.
    _count_shared(out.candidates)
    for meal, found in out.candidates.items():
        # The person's priorities pick which recipes the planner sees; the
        # cap keeps its input (and cost) small.
        out.candidates[meal] = nominate(found, req.priorities, rng or random.Random())
    # Counted again over the shortlist alone: the planner is told how many
    # *shortlisted* recipes share each ingredient, not ones it never sees.
    _count_shared(out.candidates)

    for meal, count in out.slots.items():
        have = len(out.candidates.get(meal, []))
        if have == 0:
            notes.append(f"No recipe fits {meal}. Tag some recipes \"{meal}\" on the recipe page.")
        elif have < count and not req.leftovers:
            notes.append(
                f"Only {have} recipe{'s' if have != 1 else ''} fit {meal} for {count} "
                f"meals, so some will repeat."
            )
    if duplicates:
        notes.append(f"{duplicates} duplicate copies of recipes were counted once.")
    if guessed:
        notes.append(
            f"{guessed} recipe{'s have' if guessed != 1 else ' has'} meal types guessed from "
            "the title. Fix them with meal tags on the recipe page."
        )
    if no_servings and req.leftovers:
        notes.append(
            f"{no_servings} recipe{'s have' if no_servings != 1 else ' has'} no servings, "
            "so leftovers can't be counted for them."
        )
    if left_out:
        notes.append(f"{left_out} left out for allergies, excluded ingredients or time.")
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


def check(req: MealPlanRequest) -> str | None:
    """Why the form can't be used, or None."""
    if not any(req.meals.get(m, 0) for m in PLANNED_MEALS):
        return "Plan at least one meal."
    if len(set(req.priorities)) != len(req.priorities):
        return "Pick different priorities."
    unknown = [p for p in req.priorities if p not in AVAILABLE]
    if unknown:
        return "That priority is coming soon."
    return None

