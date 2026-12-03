"""Budget-aware meal planning: price a whole plan, favour recipes that share
ingredients with the rest of the plan, and find cheaper swaps.

Pricing is the same as the single-recipe estimate (service.py): full Kroger package
prices at the user's saved store, the cheapest match, pantry items excluded. Here the
ingredients of every meal are combined first, so an ingredient bought for two meals is
priced once. Everything degrades to a plain "unavailable" summary (never an error) when
there is no store, Kroger isn't configured, or lookups fail, and planning then behaves
exactly as it did before budgets existed.

The calendar module only calls three things from here: `open_session` /
`Session.picker` while drafting, `attach` to add `plan["budget"]`, and (through
plan_edits.py) the cheaper-swap helpers.
"""

from __future__ import annotations

import logging
import random
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from app.modules import pantry as pantry_store
from app.modules.budget import pricing
from app.modules.budget.schemas import BudgetSettings
from app.modules.budget.store import get_budget_store
from app.modules.ingredients import service as ingredient_service
from app.modules.pantry_match import ingredient_in_pantry, pantry_ingredient_ids
from app.modules.recipes import servings as servings_rules
from app.modules.recipes.service import get_recipe
from app.modules.settings.store import get_store  # read-only use
from app.modules.shared.kroger_terms import kroger_search_term
from app.modules.shop import kroger_client

log = logging.getLogger("thyme.budget")

# ---- tuning knobs ----------------------------------------------------------
WEEKS_PER_MONTH = 4.33  # monthly budget / this = weekly budget
AMBER_FRACTION = 0.85  # meter turns amber once the plan reaches this share of the budget
DAY_ALLOWANCE_FLEX = 1.5  # a day may use (remaining budget / days left) x this
SHARED_INGREDIENT_BONUS = 2.0  # draw weight x(1 + this x share of the recipe's cost the plan already buys)
CANDIDATES_PER_DAY = 5  # drafting looks at the same top five as before...
WIDENED_CANDIDATES = 10  # ...and at this many only when none of the five fits the budget
MAX_LOOKUPS_PER_RUN = 150  # uncached Kroger lookups per draft/edit; the rest count as unpriced
LOOKUP_WORKERS = 5
MIN_SAVING = 0.50  # a swap must save at least this much to count as "cheaper"
ALTERNATIVES_SEARCH_LIMIT = 20

# ---- double batches ("make a double batch" for leftovers) ----------------------------------
# Prices here are one full package per ingredient, so a double batch is modelled as a SECOND package
# of each BULK ingredient (meat and other proteins, fresh produce, dairy, canned goods, pasta / rice /
# grains, bread and tortillas). Everything in these categories is NOT doubled: you already have
# enough, or a double batch doesn't use twice as much (spices, dried herbs, seasoning packets,
# oils, vinegars, condiments and sauces, baking staples, other pantry staples).
NON_DOUBLED_CATEGORIES = frozenset({
    "spice", "seasoning", "herb", "oil", "acid", "condiment", "sauce", "dipping_sauce", "dressing_sauce",
    "dressing", "spread", "spreads", "nut_butter", "baking", "sweetener", "starch", "beverages", "curry",
})
# For ingredients with no (or a muddled) catalog category: names that are never doubled.
NON_DOUBLED_NAME_PATTERN = re.compile(
    r"^(?:salt|pepper|sugar|flour|water|honey|yeast)$"
    r"|\b(?:black pepper|kosher salt|sea salt|baking powder|baking soda|cornstarch|vinegar|extract|vanilla|seasoning|spices?"
    r"|cumin|paprika|oregano|cinnamon|nutmeg|cayenne|garlic powder|onion powder|chili powder|italian seasoning"
    r"|ketchup|mustard|mayo|mayonnaise|worcestershire|sauce|dressing|syrup|olive oil|vegetable oil|cooking oil|oil|dried [a-z]+)\b",
    re.I,
)


def doubles_in_double_batch(name: str, category: str | None, pantry_staple: bool = False) -> bool:
    """Whether a double batch buys a second package of this ingredient."""
    if pantry_staple or (category or "").strip().lower() in NON_DOUBLED_CATEGORIES:
        return False
    return not NON_DOUBLED_NAME_PATTERN.search(name.strip().lower())


# ---- perishables: use up partial packages ----------------------------------------------------------------
# An ingredient the plan already buys is cheaper to reuse (SHARED_INGREDIENT_BONUS). If it is also PERISHABLE
# (fresh produce, fresh herbs, dairy, an opened can of coconut milk or carton of broth) it will spoil before
# the week is out, so recipes that use it up get an extra nudge, on top of the shared-ingredient one.
PERISHABLE_INGREDIENT_BONUS = 1.0  # draw weight x(1 + this x share of the recipe's cost that is already-bought perishables)
PERISHABLE_CATEGORIES = frozenset({"produce", "vegetable", "vegetables", "fruit", "herb", "dairy", "cheese", "egg", "salad"})
PERISHABLE_NAME_PATTERN = re.compile(
    r"\b(?:fresh|basil|cilantro|parsley|mint|dill|chives|rosemary|sage|tarragon|spinach|lettuce|kale|arugula|mushrooms?|avocados?"
    r"|tomato(?:es)?|berries|strawberr\w+|milk|cream|yogurt|sour cream|ricotta|coconut (?:milk|cream)|(?:chicken |beef |vegetable )?broth|stock)\b",
    re.I,
)
NOT_PERISHABLE_PATTERN = re.compile(r"\b(?:dried|dry|powder|ground|frozen|canned tomatoes?|diced tomatoes|crushed tomatoes|tomato paste|sun[- ]dried|sauce|dressing|vinegar|oil|jarred)\b", re.I)


def is_perishable(name: str, category: str | None) -> bool:
    """Spoils soon once bought: fresh produce and herbs, dairy, opened coconut milk / broth. Dried or jarred things don't."""
    text = name.strip().lower()
    if NOT_PERISHABLE_PATTERN.search(text):
        return False
    return (category or "").strip().lower() in PERISHABLE_CATEGORIES or bool(PERISHABLE_NAME_PATTERN.search(text))


REASON_NOT_CONFIGURED = "not_configured"
REASON_NO_STORE = "no_store"
REASON_LOOKUP_FAILED = "lookup_failed"

_MESSAGES = {
    REASON_NOT_CONFIGURED: "Kroger price lookups aren't configured on this server.",
    REASON_NO_STORE: "Prices unavailable — choose a Kroger store on the Kroger Connection tab of your Profile.",
    REASON_LOOKUP_FAILED: "Prices unavailable right now — Kroger couldn't be reached.",
}


def weekly_budget(settings: BudgetSettings) -> float | None:
    """The saved budget as a weekly amount, or None when there isn't one."""
    if settings.amount is None or settings.amount <= 0:
        return None
    if settings.period == "monthly":
        return round(settings.amount / WEEKS_PER_MONTH, 2)
    return round(float(settings.amount), 2)


# ---- what a recipe needs to buy -------------------------------------------


@dataclass
class Need:
    ingredient_id: str
    name: str
    term: str
    doubles: bool = False  # a double batch buys a second package of it (see doubles_in_double_batch)
    perishable: bool = False  # spoils soon once bought (see is_perishable)


@dataclass
class RecipeNeeds:
    recipe_id: str
    title: str
    needs: list[Need] = field(default_factory=list)
    in_pantry: list[str] = field(default_factory=list)
    unmatched: list[tuple[str, str]] = field(default_factory=list)  # (name, reason)
    servings: int | None = None  # the recipe's serving count, and whether it counts people (servings.py)
    people: bool = True


@dataclass
class Priced:
    ingredient_id: str
    name: str
    product: str | None
    size: str | None
    price: float
    regular_price: float | None
    on_sale: bool


def recipe_needs(user_id: str, recipe_id: str, pantry_items: list[dict], pantry_ids: dict) -> RecipeNeeds | None:
    """Ingredients a recipe makes you buy (pantry items excluded). None if the recipe isn't found."""
    recipe = get_recipe(user_id, recipe_id) if recipe_id else None
    if recipe is None:
        return None
    result = RecipeNeeds(recipe_id=recipe.recipe_id, title=recipe.title, servings=recipe.servings, people=recipe.servings_are_people)
    seen: set[str] = set()
    for ingredient in recipe.ingredients:
        name = ingredient.name.strip()
        if not name:
            continue
        if ingredient_in_pantry(ingredient, pantry_items, pantry_ids):
            result.in_pantry.append(name)
            continue
        if not ingredient.ingredient_id:
            result.unmatched.append((name, "Not matched to the ingredient catalog"))
            continue
        if ingredient.ingredient_id in seen:
            continue
        seen.add(ingredient.ingredient_id)
        entry = ingredient_service.get_ingredient(ingredient.ingredient_id)
        if entry is None:
            result.unmatched.append((name, "Ingredient not found in the catalog"))
            continue
        result.needs.append(Need(
            ingredient.ingredient_id, name, kroger_search_term(entry.id, entry.aliases),
            doubles=doubles_in_double_batch(name, getattr(entry, "category", None), bool(getattr(entry, "pantry_staple", False))),
            perishable=is_perishable(name, getattr(entry, "category", None)),
        ))
    return result


# ---- the pricing session ---------------------------------------------------


class Session:
    """One run's pricing state: store, pantry, memoised recipe needs and prices."""

    def __init__(self, user_id: str, *, location_id: str, store_name: str | None, weekly: float | None):
        self.user_id = user_id
        self.location_id = location_id
        self.store_name = store_name
        self.weekly = weekly
        self.household = int(get_store().get(user_id).default_servings or 0) or None  # people to cook for
        self.pantry_items = pantry_store.list_items(user_id)
        self.pantry_ids = pantry_ingredient_ids(self.pantry_items)
        self._needs: dict[str, RecipeNeeds | None] = {}
        self._prices: dict[str, Priced | str] = {}  # ingredient id -> Priced, or the reason it has no price
        self.lookups = 0
        self.errors = 0
        # New Kroger lookups this session may make, and how many at once.
        self.max_lookups = MAX_LOOKUPS_PER_RUN
        self.workers = LOOKUP_WORKERS
        self.plan_ids: list[str] = []  # recipes chosen so far while drafting

    # -- recipes
    def needs(self, recipe_id: str) -> RecipeNeeds | None:
        if recipe_id not in self._needs:
            self._needs[recipe_id] = recipe_needs(self.user_id, recipe_id, self.pantry_items, self.pantry_ids)
        return self._needs[recipe_id]

    # -- prices
    def _lookup(self, need: Need) -> tuple[list | None, str | None]:
        try:
            return pricing.lookup_matches(need.ingredient_id, need.term, self.location_id), None
        except kroger_client.KrogerError as exc:
            return None, f"Kroger lookup failed: {exc}"

    def prefetch(self, needs: list[Need]) -> None:
        """Look up every not-yet-priced ingredient (in parallel); respects the per-run cap."""
        todo: list[Need] = []
        for need in needs:
            if need.ingredient_id in self._prices or any(n.ingredient_id == need.ingredient_id for n in todo):
                continue
            if not pricing.is_cached(need.ingredient_id, self.location_id):
                if self.lookups >= self.max_lookups:
                    self._prices[need.ingredient_id] = "Price lookup limit reached for this plan"
                    continue
                self.lookups += 1
            todo.append(need)
        if not todo:
            return
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            results = list(pool.map(self._lookup, todo))
        for need, (matches, error) in zip(todo, results):
            if matches is None:
                self.errors += 1
                self._prices[need.ingredient_id] = error or "Could not be priced"
                continue
            best = pricing.cheapest_match(matches)
            if not matches:
                self._prices[need.ingredient_id] = "No Kroger matches found"
            elif best is None:
                self._prices[need.ingredient_id] = "No price listed for any Kroger match"
            else:
                self._prices[need.ingredient_id] = Priced(
                    ingredient_id=need.ingredient_id,
                    name=need.name,
                    product=best.get("description"),
                    size=best.get("size"),
                    price=round(pricing.effective_price(best) or 0.0, 2),
                    regular_price=best.get("regular_price"),
                    on_sale=pricing.is_on_sale(best),
                )

    def price(self, need: Need) -> Priced | str:
        if need.ingredient_id not in self._prices:
            self.prefetch([need])
        return self._prices[need.ingredient_id]

    def price_of(self, need: Need) -> float | None:
        priced = self.price(need)
        return priced.price if isinstance(priced, Priced) else None

    # -- plan maths
    def _plan_needs(self, recipe_ids: list[str]) -> dict[str, list[Need]]:
        return {rid: (self.needs(rid).needs if self.needs(rid) else []) for rid in recipe_ids}

    def total(self, recipe_ids: list[str]) -> float:
        by_id: dict[str, Need] = {}
        for needs in self._plan_needs(recipe_ids).values():
            for need in needs:
                by_id.setdefault(need.ingredient_id, need)
        self.prefetch(list(by_id.values()))
        return round(sum(self.price_of(n) or 0.0 for n in by_id.values()), 2)

    def marginal(self, candidate_id: str, plan_ids: list[str]) -> float | None:
        """Extra cost of adding `candidate_id` to a plan: only ingredients the plan
        doesn't already buy. None when the recipe can't be found."""
        cand = self.needs(candidate_id)
        if cand is None:
            return None
        bought = {n.ingredient_id for needs in self._plan_needs(plan_ids).values() for n in needs}
        fresh = [n for n in cand.needs if n.ingredient_id not in bought]
        self.prefetch(fresh)
        return round(sum(self.price_of(n) or 0.0 for n in fresh), 2)

    def standalone(self, recipe_id: str) -> float | None:
        cand = self.needs(recipe_id)
        if cand is None:
            return None
        self.prefetch(cand.needs)
        return round(sum(self.price_of(n) or 0.0 for n in cand.needs), 2)

    def share_of_cost_bought(self, candidate_id: str, plan_ids: list[str]) -> float:
        """0..1: how much of the recipe's own cost the plan already covers."""
        alone = self.standalone(candidate_id)
        extra = self.marginal(candidate_id, plan_ids)
        if not alone or extra is None:
            return 0.0
        return max(0.0, min(1.0, 1.0 - extra / alone))

    def perishable_share_bought(self, candidate_id: str, plan_ids: list[str]) -> float:
        """0..1: how much of the recipe's cost is perishable ingredients the plan has already bought, i.e. partial
        packages that adding this recipe would use up."""
        cand = self.needs(candidate_id)
        if cand is None or not cand.needs:
            return 0.0
        bought = {n.ingredient_id for needs in self._plan_needs(plan_ids).values() for n in needs}
        self.prefetch(cand.needs)
        total = sum(self.price_of(n) or 0.0 for n in cand.needs)
        used = sum(self.price_of(n) or 0.0 for n in cand.needs if n.perishable and n.ingredient_id in bought)
        if total <= 0:  # nothing priced: count ingredients instead
            return sum(1 for n in cand.needs if n.perishable and n.ingredient_id in bought) / len(cand.needs)
        return min(1.0, used / total)

    def double_extra(self, recipe_id: str) -> float:
        """What a double batch of this recipe adds: a second package of each bulk ingredient."""
        needs = self.needs(recipe_id)
        if needs is None:
            return 0.0
        bulk = [n for n in needs.needs if n.doubles]
        self.prefetch(bulk)
        return round(sum(self.price_of(n) or 0.0 for n in bulk), 2)

    def drop_saving(self, recipe_id: str, plan_ids: list[str]) -> float | None:
        """What you'd save by removing this meal from the plan (leave-one-out marginal cost)."""
        rest = list(plan_ids)
        if recipe_id in rest:
            rest.remove(recipe_id)
        return self.marginal(recipe_id, rest)

    # -- drafting
    def picker(self, days_left: int, rng: random.Random) -> Callable[[list[dict]], dict]:
        """A choice function for select_daily_meal: prefer recipes that keep the running
        total under budget, favouring shared ingredients, keeping the rank weighting."""

        def pick(eligible: list[dict]) -> dict:
            plan_ids = list(self.plan_ids)
            remaining = (self.weekly or 0.0) - self.total(plan_ids)
            allowance = max(remaining, 0.0) / max(days_left, 1) * DAY_ALLOWANCE_FLEX
            top = eligible[:CANDIDATES_PER_DAY]
            costs = {p["recipe_id"]: self.marginal(p["recipe_id"], plan_ids) for p in eligible}
            fits = [(i, p) for i, p in enumerate(top) if costs[p["recipe_id"]] is not None and costs[p["recipe_id"]] <= allowance]
            if fits:
                weights = [
                    (len(top) - i) * (
                        1
                        + SHARED_INGREDIENT_BONUS * self.share_of_cost_bought(p["recipe_id"], plan_ids)
                        + PERISHABLE_INGREDIENT_BONUS * self.perishable_share_bought(p["recipe_id"], plan_ids)
                    )
                    for i, p in fits
                ]
                chosen = rng.choices([p for _, p in fits], weights=weights, k=1)[0]
            else:
                priced = [p for p in eligible[:WIDENED_CANDIDATES] if costs[p["recipe_id"]] is not None]
                if priced:
                    chosen = min(priced, key=lambda p: costs[p["recipe_id"]])  # cheapest to add; ties keep rank order
                else:
                    chosen = rng.choices(top, weights=list(range(len(top), 0, -1)), k=1)[0]
            self.plan_ids.append(chosen["recipe_id"])
            return chosen

        return pick


def open_session(user_id: str) -> tuple[Session | None, str | None]:
    """(session, None) when prices can be looked up, else (None, reason)."""
    if not kroger_client.configured():
        return None, REASON_NOT_CONFIGURED
    settings = get_store().get(user_id)
    store = settings.kroger_store
    if not store or not store.get("location_id"):
        return None, REASON_NO_STORE
    weekly = weekly_budget(get_budget_store().get(user_id))
    return Session(user_id, location_id=store["location_id"], store_name=store.get("name"), weekly=weekly), None


def plan_servings(plan: dict[str, Any] | None) -> int | None:
    """The household the Plan page set for this plan (client-supplied, so validated); None = the saved default."""
    value = (plan or {}).get("servings")
    return value if type(value) is int and 1 <= value <= 24 else None


def for_plan(session: "Session | None", plan: dict[str, Any] | None) -> "Session | None":
    if session is not None and plan_servings(plan):
        session.household = plan_servings(plan)
    return session


def open_drafting_session(user_id: str, *, servings: int | None = None, cap: float | None = None) -> Session | None:
    """A session only when drafting should be budget-aware (pricing works AND there's a budget: this plan's cap,
    else the saved one)."""
    try:
        session, _ = open_session(user_id)
    except Exception:  # noqa: BLE001 - never let budgeting break planning
        log.warning("budget session failed", exc_info=True)
        return None
    if session is None:
        return None
    if cap:
        session.weekly = cap
    if servings:
        session.household = servings
    return session if session.weekly else None


# ---- summaries -------------------------------------------------------------


def unavailable(reason: str, *, cap: float | None = None) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "reason": reason,
        "message": _MESSAGES.get(reason, "Prices unavailable."),
        "budget": cap,
        "budget_source": "cap" if cap is not None else None,
        "estimated_total": None,
        "remaining": None,
        "over_by": None,
        "state": None,
        "meals": [],
        "sale_items": [],
        "unpriced": [],
        "grocery": [],
        "in_pantry": [],
        "store_name": None,
    }


def _state(total: float, budget: float | None) -> str | None:
    if not budget:
        return None
    if total > budget:
        return "red"
    return "amber" if total >= budget * AMBER_FRACTION else "green"


def meal_scale(session: "Session", meal: dict[str, Any], rn: RecipeNeeds | None) -> float:
    """How many times the recipe's quantities this meal needs: household / recipe servings (when the recipe's
    serving count is people), times 2 for a double batch."""
    factor = servings_rules.scale_factor(session.household, rn.servings if rn else None, rn.people if rn else True)
    return factor * (2 if meal.get("batch") == "double" else 1)


def copies_for(meal: dict[str, Any], rn: RecipeNeeds, need: Need, session: "Session | None" = None) -> int:
    """Packages of this ingredient the meal buys. Bulk ingredients buy ceil(scale) packages once the scale
    reaches 1.5 (servings.SCALE_PACKAGES_FROM); non-bulk ingredients stay at one; less than that stays at one."""
    scale = meal.get("_scale")
    if scale is None:
        return 2 if meal.get("batch") == "double" and need.doubles else 1  # no household known: just the double batch
    return servings_rules.packages_for(scale, need.doubles)


def estimate_plan_cost(
    user_id: str,
    meals: list[dict[str, Any]],
    *,
    cap: float | None = None,
    session: Session | None = None,
) -> dict[str, Any]:
    """Cost of a whole plan. `meals` are plan meals (dicts with a recipe_id; optional
    date/meal_name). Combines ingredients across meals, excludes pantry items, prices
    each unique ingredient once, and reports per-meal marginal cost, sale items and
    anything that couldn't be priced."""
    reason = None
    if session is None:
        session, reason = open_session(user_id)
    if session is None:
        return unavailable(reason or REASON_LOOKUP_FAILED, cap=cap)

    ids = [m.get("recipe_id") or "" for m in meals]
    needs_by_meal = [session.needs(rid) if rid else None for rid in ids]
    meals = [{**m, "_scale": meal_scale(session, m, rn)} if session.household else dict(m) for m, rn in zip(meals, needs_by_meal)]
    unique: dict[str, Need] = {}
    uses: dict[str, int] = {}
    packages: dict[str, int] = {}  # packages to buy: 2 when a double batch needs a bulk ingredient
    for meal, rn in zip(meals, needs_by_meal):
        if meal.get("leftovers_of") or rn is None:
            continue  # leftovers add nothing: the earlier double batch already covers them
        for need in rn.needs:
            unique.setdefault(need.ingredient_id, need)
            uses[need.ingredient_id] = uses.get(need.ingredient_id, 0) + 1
            packages[need.ingredient_id] = max(packages.get(need.ingredient_id, 1), copies_for(meal, rn, need))
    session.prefetch(list(unique.values()))

    if unique and session.errors and not any(isinstance(session._prices.get(i), Priced) for i in unique):
        return unavailable(REASON_LOOKUP_FAILED, cap=cap)

    budget = cap if cap is not None else session.weekly
    out_meals: list[dict[str, Any]] = []
    unpriced: list[dict[str, Any]] = []
    sale_items: list[str] = []
    grocery: dict[str, dict[str, Any]] = {}
    pantry: dict[str, list[str]] = {}
    for meal, rn in zip(meals, needs_by_meal):
        label = meal.get("meal_name") or (rn.title if rn else "Meal")
        if meal.get("leftovers_of"):
            out_meals.append({"date": meal.get("date"), "recipe_id": meal.get("recipe_id"), "meal_name": label, "cost": 0.0,
                              "marginal_cost": 0.0, "on_sale": False, "sale_items": [], "leftovers": True})
            continue
        if rn is None:
            out_meals.append({"date": meal.get("date"), "recipe_id": meal.get("recipe_id"), "cost": None, "marginal_cost": None, "on_sale": False, "sale_items": []})
            unpriced.append({"name": label, "reason": "Recipe isn't in your library, so it can't be priced"})
            continue
        cost = 0.0
        marginal = 0.0
        meal_sales: list[str] = []
        for need in rn.needs:
            priced = session.price(need)
            if not isinstance(priced, Priced):
                unpriced.append({"name": need.name, "reason": priced, "meal": label})
                continue
            copies = copies_for(meal, rn, need)
            cost += priced.price * copies
            if uses[need.ingredient_id] == 1:
                marginal += priced.price * copies
            if priced.on_sale:
                meal_sales.append(need.name)
            count = packages[need.ingredient_id]
            line = grocery.setdefault(need.ingredient_id, {
                "ingredient_id": need.ingredient_id, "name": need.name, "product": priced.product, "size": priced.size,
                "price": round(priced.price * count, 2), "unit_price": priced.price, "multiplier": count,
                "regular_price": round(priced.regular_price * count, 2) if priced.regular_price else None,
                "on_sale": priced.on_sale, "meals": [],
            })
            line["meals"].append(label)
        for name, why in rn.unmatched:
            unpriced.append({"name": name, "reason": why, "meal": label})
        for name in rn.in_pantry:
            pantry.setdefault(name, []).append(label)
        sale_items.extend(n for n in meal_sales if n not in sale_items)
        out_meals.append({
            "date": meal.get("date"), "recipe_id": meal.get("recipe_id"), "meal_name": label,
            "cost": round(cost, 2), "marginal_cost": round(marginal, 2),
            "on_sale": bool(meal_sales), "sale_items": meal_sales,
            **({"batch": "double"} if meal.get("batch") == "double" else {}),
            **({"scale": round(meal["_scale"], 2)} if meal.get("_scale") not in (None, 1.0) else {}),
        })

    total = round(sum(g["price"] for g in grocery.values()), 2)
    return {
        "status": "ok",
        "reason": None,
        "message": None,
        "budget": budget,
        "budget_source": "cap" if cap is not None else ("settings" if budget else None),
        "estimated_total": total,
        "remaining": round(budget - total, 2) if budget else None,
        "over_by": round(total - budget, 2) if budget and total > budget else None,
        "state": _state(total, budget),
        "meals": out_meals,
        "sale_items": sale_items,
        "unpriced": unpriced,
        "grocery": sorted(grocery.values(), key=lambda g: g["name"].casefold()),
        "in_pantry": [{"name": n, "meals": m} for n, m in sorted(pantry.items(), key=lambda kv: kv[0].casefold())],
        "store_name": session.store_name,
    }


def plan_cap(plan: dict[str, Any]) -> float | None:
    """The temporary "keep it under $N" cap stored in the plan (client-supplied, so validated)."""
    cap = plan.get("budget_cap")
    if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap < 100000:
        return None
    return round(float(cap), 2)


def attach(plan: dict[str, Any], user_id: str, *, session: Session | None = None) -> dict[str, Any]:
    """Add/refresh plan["budget"]. Never raises: planning must work without it."""
    try:
        from app.modules.calendar import busy_days

        if session is None and plan_servings(plan):
            session, _ = open_session(user_id)
        for_plan(session, plan)
        # Normal meals, plus the busy-day choices that cook something (leftovers ride on the earlier double batch).
        plan["budget"] = estimate_plan_cost(user_id, busy_days.cost_meals(plan), cap=plan_cap(plan), session=session)
    except Exception:  # noqa: BLE001
        log.warning("could not estimate plan cost", exc_info=True)
        plan["budget"] = unavailable(REASON_LOOKUP_FAILED, cap=plan_cap(plan))
    return plan


# ---- cheaper swaps ---------------------------------------------------------


def cheaper_alternatives(
    user_id: str,
    plan: dict[str, Any],
    index: int,
    limit: int,
    timezone_name: str,
    *,
    session: Session,
) -> list[dict[str, Any]]:
    """Candidate proposals for day `index` of the plan that fit that day's time and the
    plan's filters, ranked by marginal cost (given the rest of the plan), then search
    score (which already carries the user's ratings). Includes the current meal's
    marginal cost under "current_marginal" so callers can compare."""
    from datetime import date, time

    from app.modules.calendar.agent_tools import find_meal_recipes, get_cooking_availability
    from app.modules.calendar.meal_planner import is_main_meal, match_recipe_to_day
    from app.modules.calendar.schemas import AvailabilityRequest

    meals = plan["meals"]
    meal = meals[index]
    prefs = {**plan.get("planning_preferences", {}), **plan.get("day_preferences", {}).get(meal["date"], {})}
    request = AvailabilityRequest(
        start_date=date.fromisoformat(meal["date"]),
        timezone_name=timezone_name,
        days=1,
        cooking_start=time.fromisoformat(prefs.get("cooking_start", "16:00:00")),
        meal_time=time.fromisoformat(prefs.get("meal_time", "18:00:00")),
        buffer_minutes=plan["buffer_minutes"],
        flexible=True,
    )
    day = get_cooking_availability(user_id, request)["availability"][0]
    limit_minutes = min(day["longest_available_minutes"], prefs.get("max_time_minutes") or 1440)
    if limit_minutes <= 0:
        return []
    recipes = find_meal_recipes(
        user_id=user_id,
        query=prefs.get("query", "easy dinner main course"),
        max_time_minutes=limit_minutes,
        include_ingredients=prefs.get("include_ingredients", []),
        exclude_ingredients=prefs.get("exclude_ingredients", []),
        include_web=False,
        limit=ALTERNATIVES_SEARCH_LIMIT,
    )
    others = [m["recipe_id"] for i, m in enumerate(meals) if i != index and m.get("status") == "proposed" and m.get("recipe_id")]
    used = set(others) | ({meal["recipe_id"]} if meal.get("recipe_id") else set())
    ranked: list[tuple[float, float, dict]] = []
    for recipe in recipes:
        if not is_main_meal(recipe) or recipe["recipe_id"] in used:
            continue
        proposal = match_recipe_to_day(recipe, day)
        if proposal is None:
            continue
        extra = session.marginal(recipe["recipe_id"], others)
        if extra is None:
            continue
        ranked.append((extra, -(recipe.get("score") or 0), proposal))
    ranked.sort(key=lambda r: (r[0], r[1]))
    current = session.marginal(meal["recipe_id"], others) if meal.get("recipe_id") else None
    return [{"proposal": p, "marginal_cost": extra, "current_marginal": current} for extra, _, p in ranked[:limit]]
