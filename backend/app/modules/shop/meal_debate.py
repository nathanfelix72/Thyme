"""Choose recipes, step 2: a planner agent plans the week, with code as
its tool.

1. The planner agent (the user's model) reads the person's words ("bring
   leftovers for lunch", "no fish", "something light Tuesday") and turns
   them into instructions code understands: meals to keep, leftover links,
   recipes to avoid, prefer, or limit a meal to.
2. It calls plan_with: code plans the week under those instructions
   (meal_plan.optimize), picking what best uses up the pantry, wastes
   least of what's bought, and uses sales (weighted 3/3/2/1).
3. The agent checks the result as a real week of meals and against what
   was asked, reruns with changed instructions if needed (or edits by
   hand with set_plan), reads recipes with recipe_details, and calls
   finish with a summary. "Change something" resumes the same
   conversation, so the agent remembers what it tried.

The loop is a LangGraph graph (see _graph): planner <-> tools -> save ->
review, which pauses for the person.

Leftovers are the agent's call, not a setting: it links them where they
help (lunch from last night's dinner, fewer recipes to cook, busy days).

Code checks every plan: only shortlisted recipes, every slot filled once,
no recipe cooked twice, leftovers from an earlier day's cooking, at most 3
days old. It also works out how much of each recipe to make and what to
buy, so no model does arithmetic.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from datetime import date, timedelta
from typing import Annotated, Any, Callable, Literal, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, ValidationError

from app.modules.recipes.schemas import Recipe
from app.modules.shared import config
from app.modules.shop import meal_plan, plan_cost
from app.modules.shop.plan_cost import PlanCost
from app.modules.shop.schemas import (
    AgentStep,
    ChatTurn,
    MealCandidate,
    MealDebate,
    MealPlanRequest,
    MealShortlist,
    PlannedMeal,
    PlanScore,
)

logger = logging.getLogger(__name__)

# Dollars per million tokens: input, output, cache read. Writing the cache
# costs 1.25x input.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
}
_KEEP = 20  # finished plans kept in memory
LEFTOVER_DAYS = 3  # cooked food keeps 3-4 days in the fridge
MAX_TURNS = 16  # planner replies per plan
MAX_SECONDS = 180.0

# What each priority means, and the facts that show it.
GUIDES = {
    "fridge": "Use up the perishables already in the pantry (listed below "
    "with their amounts), early in the week, before they spoil.",
    "pantry":"Use the most pantry items (the 'pantry' fact), so less has to "
    "be bought.",
    "sale": "Use this week's sale ingredients: the larger the 'sale' saving, "
    "the better.",
    "use_up": "Buy whole packages and use them up: recipes that share an "
    "ingredient in amounts that add up to a usual package (two recipes using "
    "1.5 lb of chicken each use a 3 lb pack), so little is wasted. Use the "
    "'uses' amounts.",
    "share": "Recipes that use the same ingredients as each other ('shared'), "
    "so the shopping list is short.",
    "avoid_specialty": "Avoid recipes needing an unusual ingredient no other "
    "chosen recipe uses (fish sauce, saffron, tahini, a special cheese).",
    "quick": "The shortest total times.",
    "calendar": "Each day's free cooking time is listed. Longer recipes on "
    "days with enough time; quick meals or leftovers on busy days.",
    "variety": "No main protein or cuisine repeated on nearby days; the week "
    "feels different day to day.",
    "perishables_early": "Recipes with perishable ingredients (fish, ground "
    "meat, fresh herbs, berries) on early days, longer-keeping ones later.",
    "favorites": "Recipes the person rated highly (the 'rated' fact): 5 stars "
    "most.",
    "cost_per_serving": "The cheapest meals at the person's store (code prices "
    "every candidate; price_plan shows the week's total).",
}


class _Meal(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe: str = Field(description="The recipe's id, such as r3.")
    leftovers_from_day: int | None = Field(
        default=None,
        description="Set when this meal is leftovers of that earlier day's recipe.",
    )
    why: str = Field(description="One short sentence on why it works.")


# --- the shared facts ---


class _Facts:
    """The shortlist with short ids (d1, l2, ...) the models use."""

    def __init__(self, req: MealPlanRequest, short: MealShortlist, recipes: dict[str, Recipe]):
        self.req = req
        # Its own lists: search_recipes adds to them, and the saved
        # shortlist must stay as it was shown.
        short = short.model_copy(
            update={"candidates": {m: list(v) for m, v in short.candidates.items()}})
        self.short = short
        self.recipes = recipes
        self.user_id = ""  # set when planning starts, for search_recipes
        # One short id per recipe (r1, r2, ...), the same in every meal's
        # list, so the model can't mistake one recipe for two.
        self.ids: dict[str, MealCandidate] = {}  # short id -> candidate
        self.sid: dict[str, str] = {}  # recipe id -> short id
        self.by_meal: dict[str, set[str]] = {}  # meal -> recipe ids allowed
        meals = [m for m in meal_plan.PLANNED_MEALS if m in short.candidates]
        meals += [m for m in short.candidates if m not in meals]
        for meal in meals:
            found = short.candidates[meal]
            for c in found:
                if c.recipe_id not in self.sid:
                    self.sid[c.recipe_id] = f"r{len(self.sid) + 1}"
                    self.ids[self.sid[c.recipe_id]] = c
            self.by_meal[meal] = {c.recipe_id for c in found}
        self.slots = meal_plan.plan_slots(req)
        # Every slot asked for; `slots` leaves out the ones the planner
        # skipped (eating out, away): slot -> why.
        self.all_slots = list(self.slots)
        self.skipped: dict[tuple[int, str], str] = {}
        self.days = max((d for d, _ in self.slots), default=0)
        # Recipe ids the planner told the app to avoid (its last plan_with).
        self.avoid: set[str] = set()
        # (day, meal) -> recipe id of the meals the person is already making.
        self.fixed: dict[tuple[int, str], str] = {(f.day, f.meal): f.recipe_id for f in req.fixed}
        # From the person's calendar (see _calendar): a line per evening for
        # the planner, and (day, "dinner") -> the longest free stretch to
        # cook in, in minutes, which code holds every cooked dinner to.
        self.calendar: list[str] = []
        self.minutes: dict[tuple[int, str], int] = {}
        # The goals code optimizes, most important first: the request's
        # defaults until the planner sets a focus (plan_with).
        self.priorities: list[str] = list(req.priorities)
        # Prices for this plan (set when planning starts; None in tests
        # and when the person has no store).
        self.pricing: PlanCost | None = None
        # Whose store to price at, once prices are wanted (set when planning
        # starts; None in tests).
        self.price_for: str | None = None
        self.notes: list[str] = list(short.notes)

    def add(self, c: MealCandidate, meal: str) -> str:
        """Put a recipe from the library on a meal's list; its short id."""
        if c.recipe_id not in self.sid:
            self.sid[c.recipe_id] = f"r{len(self.sid) + 1}"
            self.ids[self.sid[c.recipe_id]] = c
        if c.recipe_id not in self.by_meal.setdefault(meal, set()):
            self.by_meal[meal].add(c.recipe_id)
            self.short.candidates.setdefault(meal, []).append(c)
        return self.sid[c.recipe_id]

    def day_label(self, day: int) -> str:
        if self.req.start_date is None:
            return f"Day {day}"
        when = self.req.start_date + timedelta(days=day - 1)
        return f"Day {day} ({when:%a %b} {when.day})"

    def short_id(self, recipe_id: str) -> str:
        return self.sid.get(recipe_id, "?")

    def text(self) -> str:
        lines = [f"{self.req.servings} servings per meal."]
        budget = self.pricing.budget if self.pricing is not None and self.pricing.available else None
        if budget:
            lines.append(
                f"Budget for these meals: ${budget:.2f}"
                + (" (strict: finish is refused while price_plan says the plan is over it, "
                   "unless cost_per_serving is first in the focus)." if self.req.strict_budget
                   else " (a guide: if the plan goes over, say so in the trade-offs)."))
        lines += ["", "Slots to fill:"]
        for day in range(1, self.days + 1):
            meals = [m for d, m in self.slots if d == day]
            if not meals:
                continue
            lines.append(f"- {self.day_label(day)}: {', '.join(meals)}")
        if self.calendar:
            lines += [
                "", "Evenings on the person's calendar (the longest free stretch to "
                "cook before dinner):", *self.calendar,
                "A cooked dinner must fit its evening's free stretch (code checks "
                "the recipe's total time; a recipe with no time (\"time ?\") only "
                f"fits an evening with {meal_plan.UNKNOWN_TIME_MINUTES}+ free "
                "minutes). On a busy evening, plan leftovers of an earlier meal or "
                "a recipe quick enough to fit.",
            ]
        for meal in meal_plan.PLANNED_MEALS:
            if meal not in self.short.slots:
                continue
            lines += ["", f"Suggested for {meal.upper()} (tagged for it):"]
            for c in self.short.candidates.get(meal, []):
                lines.append(f"{self.sid[c.recipe_id]} | {_candidate_line(c)}")
        return "\n".join(lines)


def _candidate_line(c: MealCandidate) -> str:
    parts = [
        c.title,
        f"{c.total_time_minutes} min" if c.total_time_minutes is not None else "time ?",
        f"serves {c.servings}" if c.servings else "serves ?",
    ]
    if c.cuisine:
        parts.append(c.cuisine)
    if c.meal_types:
        parts.append(("looks like " if c.meal_types_guessed else "tagged ")
                     + "/".join(c.meal_types))
    if c.picked_for == "request":
        parts.append("matches the person's request")
    if c.rating:
        parts.append(f"rated {c.rating} stars")
    if meal_plan.keeps_badly(c.title):
        parts.append("doesn't keep as leftovers")
    if c.sale_savings:
        parts.append(f"sale saves ${c.sale_savings:.2f}")
    if c.sale_items:
        parts.append("on sale: " + ", ".join(dict.fromkeys(i for i, *_ in c.sale_items)))
    if c.pantry:
        parts.append("pantry: " + ", ".join(c.pantry))
    if c.perishables:
        parts.append("perishable: " + ", ".join(c.perishables))
    if c.shared:
        parts.append("shared: " + ", ".join(f"{k} (+{n})" for k, n in c.shared.items()))
    uses = [f"{k} {c.amounts[k]}" if k in c.amounts else k for k in c.ingredients]
    if uses:
        parts.append("uses: " + ", ".join(uses))
    return " | ".join(parts)


def _calendar(user_id: str, facts: _Facts) -> None:
    """Each planned evening as the Plan page's week strip sees it
    (calendar/week_plan.py): the longest free stretch to cook before the
    usual dinner time, a meal out, or a dinner already on the calendar.
    Sets facts.minutes, the time limit code holds each cooked dinner to."""
    from app.modules.calendar import eating_out, week_plan

    first = facts.req.start_date
    dinners = sorted(d for d, m in facts.slots if m == "dinner")
    if first is None or not dinners:
        return  # no dates, or no dinners: nothing on the calendar to fit
    zone = facts.req.timezone or "UTC"
    try:
        ev = week_plan.evenings(user_id, first, facts.days, zone)
        events = week_plan.confirmed_events(user_id, first, facts.days, zone) or {}
        marked = eating_out.marks(user_id)
    except Exception as exc:  # noqa: BLE001 - plan without the calendar
        logger.info("no calendar for the meal plan: %s", exc)
        ev = None
    if ev is None:
        facts.notes.append(
            "Your calendar couldn't be read, so cooking times weren't checked. "
            "Connect Google Calendar in your Profile."
        )
        return
    for day in dinners:
        on = first + timedelta(days=day - 1)
        longest = max((w.duration_minutes for w in ev.windows.get(on, [])), default=0)
        facts.minutes[(day, "dinner")] = longest
        mine = marked.get(on.isoformat())
        out = ev.meals_out.get(on)
        at = ev.dinner.strftime("%I:%M %p").lstrip("0")
        said = [f"{longest} min free to cook before dinner at {at}"
                if longest else f"no free time to cook before dinner at {at}"]
        if mine or (mine is None and out):
            said.append("marked as eating out" if mine else f"looks like a meal out (\"{out}\")")
        if events.get(on):
            said.append(f"already has {events[on][0].get('meal_name') or 'a meal'} on the calendar")
        facts.calendar.append(f"- {facts.day_label(day)} dinner: " + "; ".join(said))


def _too_long(c: MealCandidate, day: int, meal: str, facts: _Facts) -> int | None:
    """The evening's free minutes, if the recipe doesn't fit them (see
    meal_plan.fits_time)."""
    limit = facts.minutes.get((day, meal))
    return None if meal_plan.fits_time(c, limit) else limit


# --- what it costs ---


def _pricing(facts: _Facts) -> PlanCost | None:
    """This plan's prices, started (in the background) the first time
    they're wanted."""
    if facts.pricing is None and facts.price_for is not None:
        facts.pricing = PlanCost(facts.price_for, servings=facts.req.servings, budget=facts.req.budget)
        facts.pricing.start([c for found in facts.short.candidates.values() for c in found])
    return facts.pricing


def _costs(facts: _Facts, *, wait: bool) -> None:
    """Give each candidate its cost (one meal for the household), so code
    can score "Lowest cost". With `wait`, first wait for the shortlist's
    prices to come in; without, use the ones already in."""
    pricing = _pricing(facts)
    if pricing is None or not pricing.available:
        return
    if wait and not pricing.wait():
        facts.notes.append("Some prices were still loading, so the cost goal used "
                           "the ones that were in.")

    def priced(c: MealCandidate, look_up: bool) -> MealCandidate:
        cost = pricing.recipe_cost(c.recipe_id) if look_up else pricing.costs.get(c.recipe_id)
        return c if cost is None or cost == c.cost else c.model_copy(update={"cost": cost})

    # The candidates are priced (most already are, in the background); the
    # rest of the library only keeps prices already looked up.
    for found in facts.short.candidates.values():
        found[:] = [priced(c, wait) for c in found]
    for found in facts.short.pool.values():
        found[:] = [priced(c, False) for c in found]
    for sid, c in list(facts.ids.items()):
        facts.ids[sid] = priced(c, wait)


def _final_cost(facts: _Facts, plan: list[PlannedMeal]) -> dict[str, Any] | None:
    """The finished plan priced for the page (without the grocery list),
    with a note when it's over budget. None when it can't be priced."""
    pricing = facts.pricing
    if pricing is None or not pricing.available or not plan:
        return None
    try:
        priced = pricing.plan_cost(plan, _labels(facts))
    except Exception:  # noqa: BLE001 - the plan stands without its price
        logger.warning("pricing the finished plan failed", exc_info=True)
        return None
    if priced.get("status") != "ok":
        return None
    if priced.get("over_by"):
        facts.notes.append(
            f"This plan is about ${priced['over_by']:.2f} over the ${priced['budget']:.2f} budget"
            + (", and it's the cheapest one the planner could make." if facts.req.strict_budget else "."))
    return {k: v for k, v in priced.items() if k not in ("grocery", "in_pantry")}


def _labels(facts: _Facts) -> dict[tuple[int, str], str]:
    return {(d, m): f"{facts.day_label(d)} {m}" for d, m in facts.slots}


def _over_budget(facts: _Facts, plan: list[PlannedMeal]) -> str | None:
    """With a strict budget, why the plan can't be submitted, if it costs
    more than the budget."""
    pricing = facts.pricing
    if not facts.req.strict_budget or pricing is None or not pricing.available or not pricing.budget:
        return None
    if facts.priorities[:1] == ["cost_per_serving"]:
        return None  # the cheapest plan it can make: submitted, and said so (see save)
    priced = pricing.plan_cost(plan, _labels(facts))
    if priced.get("status") != "ok" or not priced.get("over_by"):
        return None
    return (f"The plan costs about ${priced['estimated_total']:.2f}, ${priced['over_by']:.2f} "
            f"over the person's strict ${pricing.budget:.2f} budget. Put cost_per_serving "
            "first in plan_with's focus, avoid the priciest meals (price_plan lists each "
            "meal's cost), or use leftovers, then try again.")


# --- checking plans ---


def _check(meals: list[_Meal], facts: _Facts) -> tuple[list[PlannedMeal], list[str]]:
    """The plan's valid meals, and what's wrong with it. Leftovers are the
    planner's call; code only checks they can be eaten safely."""
    problems: list[str] = []
    out: dict[tuple[int, str], PlannedMeal] = {}
    cooked: dict[int, set[str]] = {}  # day -> recipe ids cooked that day
    slots = set(facts.slots)
    # Meals cooked fresh, and every recipe that could be cooked.
    cooking = len(facts.slots) - sum(1 for m in meals if m.leftovers_from_day is not None)
    pool = set().union(*facts.by_meal.values()) - facts.avoid
    for m in sorted(meals, key=lambda m: (m.day, meal_plan.PLANNED_MEALS.index(m.meal))):
        where = f"{facts.day_label(m.day)} {m.meal}"
        candidate = facts.ids.get(m.recipe.strip().casefold())
        if (m.day, m.meal) not in slots:
            problems.append(f"{where} isn't a slot to fill.")
            continue
        if (m.day, m.meal) in out:
            problems.append(f"{where} is filled twice.")
            continue
        if candidate is None:
            problems.append(f"{where}: {m.recipe!r} isn't a candidate id.")
            continue
        rid = candidate.recipe_id
        kept = facts.fixed.get((m.day, m.meal))
        if kept and (rid != kept or m.leftovers_from_day is not None):
            title = facts.ids[facts.short_id(kept)].title if kept in facts.sid else "it"
            problems.append(
                f"{where}: the person is already making {title} for this meal; keep it."
            )
            continue
        if m.leftovers_from_day is not None:
            if m.leftovers_from_day >= m.day or rid not in cooked.get(m.leftovers_from_day, set()):
                problems.append(
                    f"{where}: leftovers must come from a recipe cooked on an earlier day."
                )
                continue
            if m.day - m.leftovers_from_day > LEFTOVER_DAYS:
                problems.append(
                    f"{where}: leftovers keep {LEFTOVER_DAYS} days at most; cook "
                    "something else or cook it again later."
                )
                continue
            if (why := meal_plan.keeps_badly(candidate.title)) is not None:
                problems.append(
                    f"{where}: {candidate.title} can't be leftovers ({why}); cook "
                    "something else here, or plan leftovers of a dish that keeps."
                )
                continue
        else:
            # Any candidate may fill any meal: meal tags are hints the
            # planner weighs, not a rule. Cooking a recipe twice is fine
            # only when there are too few (not avoided) recipes to go round.
            if (any(rid in ids for ids in cooked.values())
                    and len(pool) >= cooking):
                problems.append(
                    f"{where}: {candidate.title} is already cooked; choose another "
                    "recipe or mark it leftovers."
                )
                continue
            cooked.setdefault(m.day, set()).add(rid)
            # It has to fit the evening (a meal the person chose is theirs to fit).
            limit = None if kept else _too_long(candidate, m.day, m.meal, facts)
            if limit is not None:
                took = (f"takes {candidate.total_time_minutes} min"
                        if candidate.total_time_minutes is not None
                        else "doesn't say how long it takes")
                problems.append(
                    f"{where}: {candidate.title} {took}, "
                    + (f"but there are only {limit} free minutes to cook that evening"
                       if limit else "but there's no free time to cook that evening")
                    + ". Choose a quicker recipe or leftovers of an earlier meal."
                )
        out[(m.day, m.meal)] = PlannedMeal(
            day=m.day, meal=m.meal, recipe_id=rid, title=candidate.title,
            leftovers_from_day=m.leftovers_from_day, why=_why(m.why),
        )
    missing = [s for s in facts.slots if s not in out]
    if missing:
        problems.append(
            "Not filled: " + ", ".join(f"{facts.day_label(d)} {m}" for d, m in missing) + "."
        )
    return [out[s] for s in facts.slots if s in out], problems


def _why(text: str) -> str:
    """A meal's reason, or "" for the placeholder a plan_with meal carries."""
    text = text.strip()
    return "" if text in {"", "-"} else text


def _warnings(plan: list[PlannedMeal], facts: _Facts) -> list[str]:
    """What's allowed but probably not wanted: the same main protein too
    many dinners in a row (unless the person asked for it)."""
    by_id = {c.recipe_id: c for c in facts.ids.values()}
    return [
        f"{name.capitalize()} {len(days)} dinners in a row ({facts.day_label(days[0])} to "
        f"{facts.day_label(days[-1])}): change one unless the person asked for it."
        for name, days in meal_plan.protein_streaks(plan, by_id)
    ]


def _fill_gaps(plan: list[PlannedMeal], facts: _Facts) -> list[PlannedMeal]:
    """Fill empty slots with the first unused candidate (only when the
    planner's plan still has gaps after a retry)."""
    have = {(p.day, p.meal): p for p in plan}
    used = {p.recipe_id for p in plan}
    for day, meal in facts.slots:
        if (day, meal) in have:
            continue
        found = facts.short.candidates.get(meal, [])
        # Recipes that fit the evening first.
        found = sorted(found, key=lambda c: _too_long(c, day, meal, facts) is not None)
        pick = next((c for c in found if c.recipe_id not in used), found[0] if found else None)
        if pick is None:
            continue
        used.add(pick.recipe_id)
        have[(day, meal)] = PlannedMeal(
            day=day, meal=meal, recipe_id=pick.recipe_id, title=pick.title,
            why="Filled in by the app: the planner left this meal empty.",
        )
    return [have[s] for s in facts.slots if s in have]


# --- the planner agent's tools ---


class _Keep(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe: str = Field(description="The recipe's id, such as r3.")


class _Link(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    from_day: int = Field(description="The earlier day the dish is cooked.")
    from_meal: Literal["breakfast", "lunch", "dinner"] = Field(
        description="The meal it's cooked for that day.")


class _Skip(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    reason: str = Field(description="A few words, such as \"eating out\" or \"away\".")


class _Only(BaseModel):
    meal: Literal["breakfast", "lunch", "dinner"]
    day: int | None = Field(default=None, description="Leave out for every day of this meal.")
    recipes: list[str] = Field(description="The only recipe ids allowed there.")


class plan_with(BaseModel):
    """Have the app plan the whole week under your instructions. Within
    them it picks the recipes that best use up the pantry, waste least of
    what's bought, and use sales. Each call replaces the working plan, so
    call it again with changed instructions to try something else. Leave
    everything empty for the app's own best plan."""

    keep: list[_Keep] = Field(default_factory=list,
                              description="Meals to plan exactly as given.")
    leftovers: list[_Link] = Field(
        default_factory=list,
        description="Meals that are leftovers of a dish cooked at an earlier meal "
        f"(within {LEFTOVER_DAYS} days); the app makes that dish big enough.")
    avoid: list[str] = Field(default_factory=list, description="Recipe ids never to use.")
    prefer: list[str] = Field(default_factory=list,
                              description="Recipe ids to favor; the app uses them where it can.")
    only: list[_Only] = Field(
        default_factory=list,
        description="Limit a meal (one day, or every day) to these recipe ids.")
    skip: list[_Skip] = Field(
        default_factory=list,
        description="Meals not to plan: the person is eating out, away, or asked "
        "to skip them. Each call replaces this list.")
    focus: list[str] = Field(
        default_factory=list, max_length=4,
        description="The goals the app optimizes, most important first (ids "
        "from the goals list), chosen from what the person asked for. Empty: "
        "keep the current focus.")

    why: str = Field(default="", description=(
        "One short sentence for the person, in plain words: why you're making "
        "this call (what you're trying, or what you're fixing from the last "
        "plan). Shown to them as your reasoning."))


class set_plan(BaseModel):
    """Write the whole plan by hand, for a small change plan_with can't
    express. Returns the rule problems, if any."""

    meals: list[_Meal]

    why: str = Field(default="", description=(
        "One short sentence for the person, in plain words: why you're making "
        "this call (what you're trying, or what you're fixing from the last "
        "plan). Shown to them as your reasoning."))


class search_recipes(BaseModel):
    """Search the person's whole recipe library, not just the candidates
    above: by dish, ingredient or kind of meal ("lasagna", "spinach",
    "packs well for lunch"). Recipes found join the candidates with a new
    id, ready for plan_with at any meal."""

    query: str = Field(description="What to look for, in a few words.")
    meal: Literal["breakfast", "lunch", "dinner"] | None = Field(
        default=None, description="Recipes tagged for this meal first; leave out for any.")

    why: str = Field(default="", description=(
        "One short sentence for the person, in plain words: why you're making "
        "this call (what you're trying, or what you're fixing from the last "
        "plan). Shown to them as your reasoning."))


class recipe_details(BaseModel):
    """Every fact about one candidate recipe."""

    recipe: str = Field(description="The recipe's id, such as r3.")


class price_plan(BaseModel):
    """Price the working plan at the person's store: the week's total
    against the budget, and what each meal adds. Pantry items cost nothing;
    leftovers add nothing."""

    why: str = Field(default="", description=(
        "One short sentence for the person, in plain words: why you're making "
        "this call. Shown to them as your reasoning."))


class _Reason(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"] = "dinner"
    why: str = Field(description="One short sentence for the person.")


class finish(BaseModel):
    """Finish: submit the working plan. Refused while it breaks a rule
    (and, with a strict budget, while it costs more than the budget)."""

    summary: str = Field(description=(
        "2-4 sentences for the person on why these meals: how they answer "
        "what the person asked, then the facts from the last plan's "
        "what_it_uses, by name: the pantry perishables and staples they use, "
        "and the sales they take at the store (name the store, the items and "
        "the total saved). Use only those facts; never invent an item, a "
        "price or a saving."))
    trade_offs: list[str] = Field(
        default_factory=list, description="The main trade-offs, one line each."
    )
    reasons: list[_Reason] = Field(default_factory=list, description=(
        "One per meal in the plan (leftovers too): why it's in this plan, "
        "in terms of what the person asked for and the week's focus (it's "
        "kid-friendly, it uses up the spinach, the chicken is on sale, it "
        "doubles for Thursday's leftovers). Never just that it fits the "
        "schedule: the app checks time itself."))


PLANNER_TOOLS: dict[str, type[BaseModel]] = {
    tool.__name__: tool
    for tool in (plan_with, search_recipes, set_plan, recipe_details, price_plan, finish)
}


class _Bench:
    """The planner agent's working plan. Every tool acts on it through
    code, so the rules are always checked and every number is exact."""

    def __init__(self, facts: _Facts) -> None:
        self.facts = facts
        self.plan: list[PlannedMeal] = []
        self.problems: list[str] = ["There's no plan yet: call plan_with first."]
        # The last instructions plan_with planned under, for revisions.
        self.instructions: dict[str, Any] = {}
        self.draft: PlanScore | None = None  # the first valid plan's score
        self.total: float | None = None  # the last valid plan's total
        self.finished: finish | None = None

    def start(self, plan: list[PlannedMeal]) -> None:
        """Begin from the app's optimized plan: the one the agent reviews."""
        meals = [
            _Meal(day=p.day, meal=p.meal, recipe=self.facts.short_id(p.recipe_id),
                  leftovers_from_day=p.leftovers_from_day, why=p.why or "-")
            for p in plan
        ]
        self.plan, self.problems = _check(meals, self.facts)
        if not self.problems:
            self.total = self.score().total
            if self.draft is None:
                self.draft = self.score()

    def valid_score(self) -> PlanScore | None:
        """The working plan's score, or None while it breaks a rule (an
        unfinished plan's score would compare unfairly)."""
        return None if self.problems else self.score()

    def score(self) -> PlanScore:
        return meal_plan.score_plan(self.plan, self.facts.short, self.facts.priorities)

    def _card(self) -> dict[str, Any]:
        card = self.score()
        return {
            "total": card.total,
            "priorities": [
                {"rank": p.rank, "priority": p.label, "weight": p.weight,
                 "score": p.score, "measure": p.detail}
                for p in card.priorities
            ],
        }

    def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """One tool call; the result goes back to the model as JSON."""
        tool = PLANNER_TOOLS.get(name)
        if tool is None:
            return {"error": f"There's no tool called {name!r}."}
        call = tool.model_validate(args)  # ValidationError: the caller reports it
        return getattr(self, f"_{name}")(call)

    def _set_plan(self, call: set_plan) -> dict[str, Any]:
        self.plan, self.problems = _check(call.meals, self.facts)
        if self.problems:
            return {"problems": self.problems,
                    "note": "Fix these and call set_plan again with the whole plan."}
        card = self.score()
        change = None
        if self.total is not None and card.total is not None:
            change = round(card.total - self.total, 1)
        if self.draft is None:
            self.draft = card
        self.total = card.total
        out: dict[str, Any] = {"problems": [], "total_change": change, "score": self._card(),
                               "what_it_uses": _what_it_uses(self.plan, self.facts)}
        if warnings := _warnings(self.plan, self.facts):
            out["warnings"] = warnings
        return out

    def _plan_with(self, call: plan_with) -> dict[str, Any]:
        facts = self.facts
        errors: list[str] = []
        skipped: dict[tuple[int, str], str] = {}
        for k in call.skip:
            if (k.day, k.meal) not in facts.all_slots:
                errors.append(f"skip: day {k.day} {k.meal} isn't a meal to plan.")
            elif (k.day, k.meal) in facts.fixed:
                errors.append(f"skip: the person is already making day {k.day} {k.meal}.")
            else:
                skipped[(k.day, k.meal)] = k.reason.strip() or "skipped"
        open_slots = [s for s in facts.all_slots if s not in skipped]
        slots = set(open_slots)

        def recipe(rid: str, where: str) -> str | None:
            c = facts.ids.get(rid.strip().casefold())
            if c is None:
                errors.append(f"{where}: {rid!r} isn't a candidate id.")
            return c.recipe_id if c else None

        fixed = dict(facts.fixed)
        for k in call.keep:
            if (k.day, k.meal) not in slots:
                errors.append(f"keep: day {k.day} {k.meal} isn't a meal to plan.")
            elif (rid := recipe(k.recipe, "keep")) is not None:
                if facts.fixed.get((k.day, k.meal), rid) != rid:
                    errors.append(f"keep: the person is already making something else "
                                  f"for day {k.day} {k.meal}.")
                fixed[(k.day, k.meal)] = rid
        links: dict[tuple[int, str], tuple[int, str]] = {}
        for link in call.leftovers:
            to, src = (link.day, link.meal), (link.from_day, link.from_meal)
            name = f"leftovers for day {link.day} {link.meal}"
            if to not in slots or src not in slots:
                errors.append(f"{name}: both meals must be meals to plan.")
            elif not 0 < link.day - link.from_day <= LEFTOVER_DAYS:
                errors.append(f"{name}: cook it 1 to {LEFTOVER_DAYS} days before.")
            elif to in facts.fixed:
                errors.append(f"{name}: the person is already making that meal.")
            elif to in links:
                errors.append(f"{name}: given twice.")
            else:
                links[to] = src
        chained = [t for t in links if t in links.values()]
        if chained:
            errors.append("leftovers: a meal that is leftovers can't feed another meal; "
                          "link both to the cooked one.")
        focus = list(dict.fromkeys(f.strip() for f in call.focus if f.strip()))
        unknown = [f for f in focus if f not in meal_plan.FOCUS]
        if unknown:
            errors.append(f"focus: {', '.join(unknown)} isn't a goal; use ids from "
                          f"the goals list ({', '.join(meal_plan.FOCUS)}).")
        avoid = {r for x in call.avoid if (r := recipe(x, "avoid"))}
        prefer = {r for x in call.prefer if (r := recipe(x, "prefer"))}
        choose_from: dict[tuple[int, str], set[str]] = {}
        for o in call.only:
            ids = {r for x in o.recipes if (r := recipe(x, "only"))}
            for day, meal in open_slots:
                if meal == o.meal and (o.day is None or o.day == day):
                    choose_from[(day, meal)] = ids
        if errors:
            return {"error": "Fix these instructions and call plan_with again.",
                    "problems": errors}

        facts.avoid = avoid
        facts.skipped = skipped
        facts.slots = open_slots
        if focus:
            facts.priorities = focus
        if "cost_per_serving" in facts.priorities:
            _costs(facts, wait=True)
        plan = meal_plan.optimize(
            facts.slots, facts.short, facts.priorities, fixed=fixed, links=links,
            avoid=avoid, prefer=prefer, choose_from=choose_from, minutes=facts.minutes,
        )
        self.instructions = call.model_dump(exclude={"why"})
        self.start(plan)
        out: dict[str, Any] = {"plan": _plan_text(self.plan, facts), "problems": self.problems}
        if not self.problems:
            out["score"] = self._card()
            out["what_it_uses"] = _what_it_uses(self.plan, facts)
            left = [f"{b.item}: {b.left} left of {b.buy or b.have}"
                    for b in meal_plan.shopping(self.plan, facts.short)
                    if b.perishable and b.left_share >= 0.1]
            if left:
                out["perishables_left_over"] = left
            if warnings := _warnings(self.plan, facts):
                out["warnings"] = warnings
        return out

    def _search_recipes(self, call: search_recipes) -> dict[str, Any]:
        facts = self.facts
        on_calendar = [m for m in meal_plan.PLANNED_MEALS if m in facts.short.slots]
        every = {c.recipe_id: c for found in facts.short.pool.values() for c in found}
        ranked = _search_library(facts, call.query, set(every))
        if call.meal:
            # Recipes tagged for the meal asked about first; the rest after.
            ranked.sort(key=lambda rid: call.meal not in every[rid].meal_types)
        found = []
        for rid in ranked[:SEARCH_HITS]:
            c = every[rid]
            new = rid not in facts.sid
            # Listed under its own meals (or the one asked about); usable
            # at any meal either way.
            meals = [m for m in c.meal_types if m in on_calendar] or [
                call.meal if call.meal in on_calendar else on_calendar[0]]
            sid = ""
            for m in meals:
                sid = facts.add(c, m)
            found.append({"recipe": sid, "new": new, "facts": _candidate_line(c)})
        if not found:
            return {"recipes": [], "note": "Nothing in the library matches that "
                    "(allergies, excluded ingredients and the time limit still "
                    "apply)."}
        return {"recipes": found}

    def _recipe_details(self, call: recipe_details) -> dict[str, Any]:
        c = self.facts.ids.get(call.recipe.strip().casefold())
        if c is None:
            return {"error": f"{call.recipe!r} isn't a candidate id."}
        recipe = self.facts.recipes.get(c.recipe_id)
        return {
            "recipe": call.recipe, "facts": _candidate_line(c),
            "ingredients": [
                " ".join(x for x in (i.quantity, i.unit, i.name) if x)
                for i in (recipe.ingredients if recipe else [])
            ][:40],
        }

    def _price_plan(self, call: price_plan) -> dict[str, Any]:
        if not self.plan:
            return {"error": "There's no plan to price yet: call plan_with first."}
        pricing = _pricing(self.facts)
        if pricing is None or not pricing.available:
            return {"error": "Prices can't be looked up for this person (no store "
                    "chosen, or the store isn't reachable). Plan without them."}
        _costs(self.facts, wait=False)
        priced = pricing.plan_cost(self.plan, _labels(self.facts))
        out: dict[str, Any] = {"cost": plan_cost.summary(priced)}
        if priced.get("status") == "ok":
            out["meals"] = [f"{m['meal_name']}: ${m['cost']:.2f}"
                            + (f" (adds ${m['marginal_cost']:.2f}; the rest is shared)"
                               if m.get("marginal_cost") is not None and m["cost"]
                               and m["marginal_cost"] < m["cost"] else "")
                            for m in priced["meals"] if m.get("cost") is not None]
        return out

    def _finish(self, call: finish) -> dict[str, Any]:
        if self.problems:
            return {"finished": False, "problems": self.problems}
        over = _over_budget(self.facts, self.plan)
        if over:
            return {"finished": False, "problems": [over]}
        self.finished = call
        return {"finished": True}


def _with_reasons(plan: list[PlannedMeal], reasons: list[_Reason]) -> list[PlannedMeal]:
    """The finish call's reason for each meal, on the meal (plan_with's
    meals have none of their own)."""
    by_slot = {(r.day, r.meal): r.why.strip() for r in reasons if r.why.strip()}
    return [p.model_copy(update={"why": by_slot[(p.day, p.meal)]}) if (p.day, p.meal) in by_slot else p
            for p in plan]


def batches(plan: list[PlannedMeal], facts: _Facts) -> list[PlannedMeal]:
    """How many times to make each cooked recipe: enough for its meal and
    every meal of leftovers from it, rounded up to a half batch."""
    eaters: dict[tuple[int, str], int] = {}
    for p in plan:
        source = (p.leftovers_from_day or p.day, p.recipe_id)
        eaters[source] = eaters.get(source, 0) + facts.req.servings
    out = []
    unknown = False
    for p in plan:
        if p.leftovers_from_day is None:
            recipe = facts.recipes.get(p.recipe_id)
            serves = recipe.servings if recipe else None
            need = eaters.get((p.day, p.recipe_id), facts.req.servings)
            if serves:
                p = p.model_copy(update={"batches": max(0.5, math.ceil(need / serves * 2) / 2)})
            else:
                unknown = True
        out.append(p)
    if unknown:
        facts.notes.append(
            "Some recipes don't say how many they serve, so they're shown as one "
            "batch. Add servings on the recipe page."
        )
    return out


# --- the model ---


def _cost(name: str, usage: dict[str, Any]) -> float:
    """Dollars for one call, from the API's own usage: input_tokens are the
    uncached ones; cache reads and writes are counted apart."""
    price_in, price_out, price_read = PRICES.get(name, (0.0, 0.0, 0.0))
    fresh = usage.get("input_tokens") or 0
    read = usage.get("cache_read_input_tokens") or 0
    written = usage.get("cache_creation_input_tokens") or 0
    logger.info(
        "meal plan: %s in, %s cached, %s cache written / %s out tokens (%s)",
        fresh, read, written, usage.get("output_tokens"), name,
    )
    return (
        fresh * price_in + written * price_in * 1.25 + read * price_read
        + (usage.get("output_tokens") or 0) * price_out
    ) / 1e6


SEARCH_HITS = 6  # recipes one search returns, at most


def _search_library(facts: _Facts, query: str, fits: set[str]) -> list[str]:
    """Recipe ids in `fits` that match `query`, best first: the library's
    semantic search, then plain word matches on titles and ingredients."""
    return meal_plan.search_pool(facts.user_id, query, facts.short.pool, fits)


def _label(pid: str) -> str:
    return next(p.label for p in meal_plan.PRIORITIES if p.id == pid)


def _rules() -> str:
    return (
        "Skipping: leave a meal out (plan_with's skip) only when the person "
        "says they're eating out, away or skipping it, or the calendar says "
        "it looks like a meal out and the person didn't ask for it; say so "
        "in the summary.\n"
        "Rules: fill every slot not skipped exactly once, with a candidate id. Don't cook "
        "the same recipe twice.\n"
        "Meal types are your call. Each candidate shows the meals it's tagged "
        "for, and the lists suggest candidates by tag, but any candidate may "
        "fill any meal when it suits it. Lunch recipes are usually lighter; "
        "dinners can be light or hearty, so a lunch recipe can make a light "
        "dinner and a light dinner can make a lunch. Breakfast recipes suit "
        "dinner only now and then (breakfast for dinner), and dinners rarely "
        "suit breakfast. Never plan a dessert, side, snack or drink as a meal. "
        "The app's own plan keeps to each meal's suggested list: to use a "
        "recipe at another meal, name it in plan_with's prefer or only.\n"
        "Leftovers are your call: a meal may be leftovers of a recipe cooked "
        "at an earlier meal (plan_with's leftovers, or set_plan's "
        "leftovers_from_day), eaten within "
        f"{LEFTOVER_DAYS} days of cooking. Use them where they help: the person "
        "asks for them (lunch from last night's dinner), they mean fewer "
        "recipes to cook and buy for, or a day is too busy to cook. Only with "
        "dishes that reheat or pack well (soups, chili, casseroles, pasta "
        "bakes, grain bowls), not leafy salads, fresh rolls or fried and crispy "
        "food: code refuses those (marked \"doesn't keep as leftovers\"). Don't serve the same "
        "dish so often the week feels repetitive. Code makes the cooked recipe "
        "big enough.\n"
        "Variety: code warns when the same main protein is eaten "
        f"{meal_plan.PROTEIN_STREAK} dinners in a row (leftovers count); change "
        "one unless the person asked for it.\n"
        "Wishes that aren't goals (favorites, quick meals, variety, kid-friendly, "
        "light, healthy, comfort food...): always act on them, never just plan "
        "with the goals. Judge every candidate against the wish from its facts "
        "(title, stars, minutes, ingredients), and if fewer fit than there are "
        "meals to plan, call search_recipes for more. Then call plan_with with "
        "the ones that fit in prefer (\"more of this\") and the ones that clearly "
        "don't in avoid (\"none of this\"). Check the plan: if a meal still "
        "doesn't fit the wish, change it. In finish, say how the plan meets "
        "the wishes in the summary, and give each meal its own reason that "
        "names the wish or goal it serves.\n"
        "Money: when the person mentions cost (cheap, save money, tight week, "
        "a budget), put cost_per_serving in plan_with's focus. When there's a "
        "budget, call price_plan before finish, and if the plan is over it, "
        "make it cheaper or say so in the trade-offs. Only state a total or a "
        "meal's cost that price_plan gave you."
    )


def _have(facts: _Facts, name: str) -> str:
    """How much of a pantry item there is, in words, if the pantry says."""
    from app.modules.shop import packages

    item = packages.find(name)
    amount = facts.short.on_hand.get(item.name) if item else None
    return packages.show(item, amount) if item and amount else ""


def _prefix(facts: _Facts) -> str:
    """The start of every request, the same each time so it can be cached."""
    goals = "\n".join(
        f"- {p}: {_label(p)}" + (f". {GUIDES[p]}" if p in GUIDES else "")
        for p in meal_plan.FOCUS
    )
    start = ", ".join(facts.req.priorities)
    fridge = ", ".join(
        name + (f" ({_have(facts, name)})" if _have(facts, name) else "")
        for name in facts.short.fridge
    )
    return (
        "You are helping plan a household's meals from their own recipes.\n\n"
        "Goals the app can optimize a plan for (id: what it means):\n"
        f"{goals}\n\n"
        f"The focus starts as: {start} (most important first; the first two "
        "count most). Set plan_with's focus from what the person asks for: "
        "\"use what's on sale\" puts sale first, \"use up my pantry\" puts "
        "pantry or fridge first, \"keep it cheap\" puts cost_per_serving first. "
        "Keep the goals they didn't ask about "
        "after theirs, and keep the starting focus when they don't say.\n\n"
        + (f"Perishables in their pantry now: {fridge}.\n\n" if fridge else "")
        + "The facts below were worked out from the recipes. Trust them and "
        "don't assume facts that aren't listed.\n\n"
        + facts.text()
        + "\n\n" + _rules()
    )


# --- running it ---


class _Job:
    def __init__(self, user_id: str, debate: MealDebate, facts: _Facts) -> None:
        self.user_id = user_id
        self.debate = debate
        self.facts = facts  # kept for revisions
        self.instructions: dict[str, Any] = {}  # the planner's last plan_with
        self.spent = 0.0  # dollars so far (lock held)
        # The planner graph (see _graph) and what it works on.
        self.bench = _Bench(facts)  # the working plan, beside the graph
        self.steps: list[AgentStep] = []  # what the planner did, for the page
        # (reply id, call position) per step, to keep a reply's calls in order.
        self.step_keys: list[tuple[str | None, int]] = []
        self.tool_lock = threading.Lock()  # one tool at a time on the bench
        self.graph: Any = None
        self.thread_id = ""  # the graph's conversation
        self.model_name: str | None = None  # the Claude model, for its price
        # The budget for the request being worked on (see _PlannerMiddleware).
        self.turns = 0
        self.started = time.monotonic()

    def set_steps(self, steps: list[AgentStep]) -> None:
        self.steps = list(steps)
        self.step_keys = [(None, 0)] * len(steps)

    def add_cost(self, dollars: float) -> None:
        with _lock:
            self.spent += dollars

    def cost(self) -> float:
        with _lock:
            return round(self.spent, 4)


_jobs: dict[str, _Job] = {}
_lock = threading.Lock()


def _spawn(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _update(job: _Job, **changes: Any) -> None:
    with _lock:
        job.debate = job.debate.model_copy(update=changes)


class AlreadyPlanning(RuntimeError):
    """The person already has a plan being made. Safe to show."""


def start(
    user_id: str, req: MealPlanRequest, short: MealShortlist, recipes: list[Recipe],
    request: str = "",
) -> MealDebate:
    """Start planning in the background. One plan at a time per person, so
    a double click can't pay for two. `request` is the person's own words
    ("Anything else this week?")."""
    request = request.strip()
    debate = MealDebate(
        debate_id=uuid.uuid4().hex, stage="Starting…",
        chat=[ChatTurn(role="person", text=request)] if request else [],
    )
    job = _Job(user_id, debate, _Facts(req, short, {r.recipe_id: r for r in recipes}))
    with _lock:
        _refuse_if_running(user_id)
        _jobs[debate.debate_id] = job
        for old in list(_jobs)[:-_KEEP]:
            if _jobs[old].debate.status != "running":
                del _jobs[old]
    job.facts.user_id = user_id
    _spawn(lambda: _run(job, job.facts, request))
    return debate


def revise(user_id: str, debate_id: str, message: str) -> MealDebate | None:
    """Send a finished plan back to the planner with a change to make.
    None if there's no such plan for this person."""
    message = message.strip()
    with _lock:
        job = _jobs.get(debate_id)
        if job is None or job.user_id != user_id:
            return None
        _refuse_if_running(user_id)
        if not job.debate.plan:
            raise ValueError("There's no plan to change yet. Choose your meals first.")
        job.debate = job.debate.model_copy(update={
            "status": "running", "stage": "The planner is reading your request…",
            "error": None,
            "chat": [*job.debate.chat, ChatTurn(role="person", text=message)],
        })
        debate = job.debate
    _spawn(lambda: _revise(job, message))
    return debate


def _refuse_if_running(user_id: str) -> None:
    """Lock held."""
    if any(j.user_id == user_id and j.debate.status == "running" for j in _jobs.values()):
        raise AlreadyPlanning("A plan is already being made. Wait for it to finish.")


def get(user_id: str, debate_id: str) -> MealDebate | None:
    with _lock:
        job = _jobs.get(debate_id)
        return job.debate if job and job.user_id == user_id else None


# --- the planner agent ---

def _plan_text(meals: list[PlannedMeal], facts: _Facts) -> str:
    return "\n".join(
        f"- {facts.day_label(p.day)} {p.meal}: {facts.short_id(p.recipe_id)} {p.title}"
        + (f" (leftovers from day {p.leftovers_from_day})" if p.leftovers_from_day else "")
        for p in meals
    )


def _what_it_uses(plan: list[PlannedMeal], facts: _Facts) -> dict[str, Any]:
    """Facts about a plan for the agent's summary: pantry items it uses
    (perishables first) and the sales it takes, each with its recipes."""
    by_id = {c.recipe_id: c for c in facts.ids.values()}
    cooked = list(dict.fromkeys(p.recipe_id for p in plan if p.leftovers_from_day is None))
    pantry: dict[str, list[str]] = {}
    sales: dict[tuple[str, str, float | None], list[str]] = {}
    for rid in cooked:
        c = by_id.get(rid)
        if c is None:
            continue
        for item in c.pantry:
            pantry.setdefault(item, []).append(c.title)
        for sale in c.sale_items:
            sales.setdefault(tuple(sale), []).append(c.title)
    perishable = [k for k in pantry if k in facts.short.fridge]
    out: dict[str, Any] = {
        "pantry_perishables": [f"{k} ({', '.join(pantry[k])})" for k in perishable],
        "pantry_staples": [f"{k} ({', '.join(pantry[k])})" for k in pantry
                           if k not in perishable],
    }
    if sales:
        out["store"] = facts.short.store or "the store"
        out["on_sale"] = [
            f"{ing}: {item or 'on sale'}"
            + (f", saves ${saved:.2f}" if saved else "")
            + f" ({', '.join(titles)})"
            for (ing, item, saved), titles in sales.items()
        ]
        total = sum(by_id[r].sale_savings or 0 for r in cooked if r in by_id)
        if total:
            out["sale_savings_total"] = f"${total:.2f}"
    return out


def _situation(bench: _Bench) -> str:
    """The working plan, for the agent: meals, the ones the person is
    making, and rule problems or what's left over."""
    facts = bench.facts
    problems = "\n".join(f"- {x}" for x in bench.problems)
    left = "\n".join(
        f"- {b.item}: needs {b.need}"
        + (f", have {b.have}" if b.have else "")
        + (f", buy {b.buy}" if b.buy else "")
        + f", {b.left} left over"
        for b in meal_plan.shopping(bench.plan, facts.short)
        if b.perishable and b.left_share >= 0.1
    )
    return (
        f"{_plan_text(bench.plan, facts)}\n\n"
        + (f"It breaks these rules:\n{problems}\n\n" if bench.problems else "")
        + (f"Perishables left over after buying whole packages:\n{left}\n\n"
           if left and not bench.problems else "")
    )


def _kept(facts: _Facts) -> str:
    kept = "\n".join(
        f"- {facts.day_label(d)} {m}: {facts.short_id(r)} {facts.ids[facts.short_id(r)].title}"
        for (d, m), r in sorted(facts.fixed.items()) if r in facts.sid
    )
    return (f"The person is already making these, so they stay as they are:\n{kept}\n\n"
            if kept else "")


_HOW = (
    "How to plan: turn what the person wants into plan_with instructions "
    "(keep, leftovers, avoid, prefer, only), then call it. The app does the "
    "arithmetic within them: pantry, packages and sales. Choose recipes for "
    "avoid, prefer and only from the candidates' facts. The candidates are "
    "only a shortlist: when the person asks for a dish, an ingredient or a "
    "kind of meal they don't cover, use search_recipes to find it in their "
    "whole library first. Use "
    "recipe_details when you need a recipe's ingredients. Check the plan it "
    "returns against what the person asked and as a real week of meals (each "
    "recipe suits its meal; the same main ingredient or cuisine isn't served "
    "too often in a row; leftovers reheat or pack well). If something is "
    "off, change the instructions and call plan_with again. Use set_plan "
    "only for a small change the instructions can't express. Name days by "
    "weekday (Thursday, or Thu), never \"day 2\", in why, the summary and "
    "the trade-offs. Fill in why on "
    "every plan_with, search_recipes and set_plan call: the person reads it "
    "as your reasoning."
)


def _review_task(bench: _Bench, request: str = "") -> str:
    """The agent's job on a new plan: plan the week the person asked for."""
    facts = bench.facts
    asked = (
        f"The person asked, in their own words: \"{request}\"\n"
        "Their words come first: plan the week they describe wherever the "
        "rules allow. If something can't be done, say why in your summary.\n\n"
        if request else
        "The person didn't ask for anything in particular: call plan_with with "
        "empty instructions for the app's own best plan, check it, and only "
        "change it if something is clearly wrong.\n\n"
    )
    return (
        "You are the planner. Plan the meals on the calendar above.\n\n"
        + _kept(facts)
        + asked
        + _HOW + "\n\n"
        "Then call finish with a 2-3 sentence summary in plain words of how "
        "the plan does what they asked (no scores), and the main trade-offs. "
        f"You have at most {MAX_TURNS} replies."
    )


def _revise_task(bench: _Bench, message: str, chat: list[ChatTurn]) -> str:
    """The agent's job when the person sends the plan back with a change."""
    earlier = "\n".join(
        f"- {'The person' if t.role == 'person' else 'You'}: {t.text}" for t in chat
    )
    import json as _json

    return (
        "You are the planner. You made this plan for the person:\n"
        + _situation(bench)
        + (f"You planned it with these plan_with instructions:\n"
           f"{_json.dumps(bench.instructions)}\n\n" if bench.instructions else "")
        + _kept(bench.facts)
        + (f"Earlier in this conversation:\n{earlier}\n\n" if earlier else "")
        + f"The person now asks: \"{message}\"\n\n"
        "Change the plan to do what they ask, keeping what they asked for "
        "before and changing as little else as you can: usually by adding to "
        "the instructions above and calling plan_with again. "
        + _HOW + " If it can't be done, or the request is unclear, leave the "
        "plan as it is and say why. Then call finish with a 1-2 sentence "
        "summary of what you changed (no scores). You have at most "
        f"{MAX_TURNS} replies."
    )


_NUDGE = "Use your tools. Call finish when the plan is ready."


def _planner_model(user_id: str) -> tuple[Any, str | None]:
    """The user's own chat model, and the Claude model's name (for its price
    and caching), or None for other providers. create_agent binds the tools.
    Tests replace this."""
    from app.modules.settings.store import get_store
    from app.modules.shared.llm import build_chat_model
    from app.modules.shop import model_call

    settings = get_store().get(user_id)
    provider = settings.provider_for("shop_agent")
    if provider == "anthropic":
        name = config.MEAL_PLANNER_CLAUDE_MODEL
        return model_call.claude(user_id, name, config.MEAL_PLANNER_CLAUDE_EFFORT), name
    model = build_chat_model(
        provider,
        openai_api_key=settings.openai_api_key,
        ollama_model=settings.ollama_model,
        temperature=0,
    )
    return model, None


def _said(reply: Any) -> str:
    """The text the model wrote alongside its tool calls."""
    content = reply.content
    if isinstance(content, str):
        return content.strip()
    return " ".join(
        b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
    ).strip()


def _titles(ids: list[str], facts: _Facts) -> list[str]:
    return [c.title if (c := facts.ids.get(str(x).strip().casefold())) else str(x)
            for x in ids][:4]


def _when(facts: _Facts, day: Any, meal: Any) -> str:
    """"Tue lunch" (or "day 2 lunch" without dates)."""
    try:
        day = int(day)
    except (TypeError, ValueError):
        return f"day {day} {meal}"
    if facts.req.start_date is None:
        return f"day {day} {meal}"
    return f"{facts.req.start_date + timedelta(days=day - 1):%a} {meal}"


def _step_text(name: str, args: dict[str, Any], result: dict[str, Any], facts: _Facts,
               plan: list[PlannedMeal] | None = None) -> str:
    """What one tool call did, for the page."""
    if "error" in result:
        return f"{name}: {result['error']}"
    if name == "set_plan":
        problems = result.get("problems") or []
        if problems:
            return f"Changed the plan, but it has {len(problems)} problem" + (
                "s" if len(problems) != 1 else "") + " to fix: " + " ".join(problems)
        return "Changed the plan."
    if name == "plan_with":
        if result.get("problems") and "plan" not in result:
            return "Tried instructions the app couldn't use: " + " ".join(result["problems"])
        said = []
        titles = {(p.day, p.meal): p.title for p in plan or []}
        if args.get("skip"):
            said.append("skipping " + ", ".join(
                f"{facts.day_label(k['day'])} {k['meal']} ({k.get('reason') or 'skipped'})"
                for k in args["skip"]))
        if args.get("focus"):
            said.append("the focus on " + ", ".join(
                _label(f)[:1].lower() + _label(f)[1:] for f in args["focus"]))
        if args.get("leftovers"):
            packed = []
            for link in args["leftovers"]:
                dish = titles.get((link.get("day"), link.get("meal")))
                packed.append(f"{_when(facts, link.get('day'), link.get('meal'))} from "
                              f"{_when(facts, link.get('from_day'), link.get('from_meal'))}"
                              + (f" ({dish})" if dish else ""))
            said.append("leftovers for " + ", ".join(packed))
        if args.get("keep"):
            said.append(f"{len(args['keep'])} kept as chosen")
        if args.get("avoid"):
            said.append("avoiding " + ", ".join(_titles(args["avoid"], facts)))
        if args.get("prefer"):
            said.append("favoring " + ", ".join(_titles(args["prefer"], facts)))
        if args.get("only"):
            said.append("some meals limited to chosen recipes")
        text = ("Planned the week with " + "; ".join(said) if said
                else "Planned the week with the app's best picks") + "."
        if result.get("problems"):
            text += " Problems to fix: " + " ".join(result["problems"])
        if result.get("warnings"):
            text += " Worth a look: " + " ".join(result["warnings"])
        return text
    if name == "search_recipes":
        titles = [r["facts"].split(" | ")[0] for r in result.get("recipes", [])]
        return f"Searched your recipes for \"{args.get('query', '')}\": " + (
            ", ".join(titles[:5]) if titles else "nothing fit")
    if name == "price_plan":
        return "Priced the plan: " + str(result.get("cost") or result.get("error", ""))
    if name == "recipe_details":
        return "Looked at " + str(result.get("facts", "")).split(" | ")[0]
    if name == "finish":
        return ("Finished: " + args.get("summary", "").strip()) if result.get("finished") else (
            "Tried to finish, but the plan has problems.")
    return name


# --- the graph ---
#
#   START -> planner -> save -> review (paused for the person)
#              ^                  |
#              +------------------+  "Change something": same conversation
#
# `planner` is a LangChain agent (create_agent): the model and its tools in a
# loop, with _PlannerMiddleware for what's particular to this planner. The
# bench (the working plan) lives beside the graph on the job, like the shop
# agent's ShopContext: every tool acts on it through code.


class PlannerState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def _config(job: _Job) -> dict[str, Any]:
    # The planner's own steps (model, tools, hooks) count toward the limit.
    return {"configurable": {"thread_id": job.thread_id},
            "recursion_limit": 6 * MAX_TURNS + 20}


def _opening(facts: _Facts, name: str | None, task: str) -> Any:
    """The first message: the facts (the same every time, so cached), then the job."""
    from langchain_core.messages import HumanMessage

    first: dict[str, Any] = {"type": "text", "text": _prefix(facts)}
    if name:
        first["cache_control"] = {"type": "ephemeral"}
    return HumanMessage(content=[first, {"type": "text", "text": task}])


def _change_task(bench: _Bench, message: str) -> str:
    """A change to a plan the planner just made, in the same conversation:
    it remembers how it got there, so this is only the new request."""
    return (
        "The person looked at the plan and asks for a change: "
        f"\"{message}\"\n\n"
        "The plan now:\n" + _situation(bench)
        + "Change the plan to do what they ask, keeping what they asked for "
        "before and changing as little else as you can: usually by adding to "
        "your last plan_with instructions and calling it again. If it can't be "
        "done, or the request is unclear, leave the plan as it is and say why. "
        "Then call finish with a 1-2 sentence summary of what you changed (no "
        f"scores). You have at most {MAX_TURNS} replies."
    )


def _tools(job: _Job) -> list[Any]:
    """The planner's tools as LangChain tools. Each runs on the job's bench."""
    from langchain_core.tools import StructuredTool

    def runner(name: str) -> Callable[..., str]:
        def run(**args: Any) -> str:
            return json.dumps(job.bench.run(name, args))
        return run

    return [
        StructuredTool.from_function(
            func=runner(name), name=name, args_schema=schema,
            description=" ".join((schema.__doc__ or name).split()),
        )
        for name, schema in PLANNER_TOOLS.items()
    ]


def _planner_middleware(job: _Job) -> Any:
    """What makes the planner more than a plain tool loop: it ends only on a
    valid finish, is nudged when it answers without tools, has a turn and
    time budget, retries the model once, counts what it costs, and records
    each tool call for the page."""
    from langchain.agents.middleware import AgentMiddleware, hook_config
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    class _PlannerMiddleware(AgentMiddleware):
        @hook_config(can_jump_to=["end"])
        def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
            # finish succeeded on the last tool call: the plan is done.
            if job.bench.finished is not None:
                return {"jump_to": "end"}
            if job.turns >= MAX_TURNS or time.monotonic() - job.started >= MAX_SECONDS:
                return {"jump_to": "end"}  # save keeps the last working plan
            return None

        def wrap_model_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
            """One reply within the time left, with one retry; a missing key
            (ValueError) or the deadline isn't retried."""
            last: Exception | None = None
            for _attempt in range(2):
                left = MAX_SECONDS - (time.monotonic() - job.started)
                try:
                    response = _within(lambda: handler(request), left)
                except (ValueError, TimeoutError):
                    raise
                except Exception as exc:
                    last = exc
                    continue
                job.turns += 1
                if job.model_name:
                    for reply in response.result:
                        if isinstance(reply, AIMessage):
                            usage = (reply.response_metadata or {}).get("usage") or {}
                            job.add_cost(_cost(job.model_name, usage))
                return response
            assert last is not None
            raise last

        @hook_config(can_jump_to=["model"])
        def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
            reply = state["messages"][-1]
            # Every call must get a reply, or the provider rejects the history.
            answers: list[Any] = [
                ToolMessage(json.dumps({"error": "That call wasn't valid JSON. Try again."}),
                            tool_call_id=bad.get("id") or "invalid")
                for bad in getattr(reply, "invalid_tool_calls", None) or []
            ]
            if not getattr(reply, "tool_calls", None):
                return {"messages": [*answers, HumanMessage(content=_NUDGE)], "jump_to": "model"}
            return {"messages": answers} if answers else None

        def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
            call = request.tool_call
            args = call.get("args") or {}
            with job.tool_lock:  # one tool at a time on the bench
                reply = _ai_for(request.state, call["id"])
                if job.bench.finished is not None:
                    message = ToolMessage("Ignored: you already finished.",
                                          tool_call_id=call["id"], status="error")
                    result: dict[str, Any] = {"error": "Ignored: you already finished."}
                else:
                    schema = PLANNER_TOOLS.get(call["name"])
                    try:
                        if schema is None:
                            raise KeyError(call["name"])
                        schema.model_validate(args)
                    except KeyError:
                        result = {"error": f"There's no tool called {call['name']!r}."}
                        message = ToolMessage(json.dumps(result), tool_call_id=call["id"])
                    except ValidationError as exc:
                        result = {"error": "Those arguments don't fit the tool: "
                                  + "; ".join(e["msg"] for e in exc.errors()[:3])}
                        message = ToolMessage(json.dumps(result), tool_call_id=call["id"])
                    else:
                        message = handler(request)
                        try:
                            result = json.loads(message.content)
                        except (TypeError, ValueError):
                            result = {"error": str(message.content)[:300]}
                _record(job, reply, call, args, result)
            return message

    return _PlannerMiddleware()


def _within(work: Callable[[], Any], seconds: float) -> Any:
    """Run `work`, giving up at the deadline even if the provider hangs."""
    import queue

    box: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            box.put((True, work()))
        except Exception as exc:  # noqa: BLE001 — re-raised in the caller
            box.put((False, exc))

    threading.Thread(target=run, daemon=True).start()
    try:
        ok, value = box.get(timeout=max(0.01, seconds))
    except queue.Empty as exc:
        raise TimeoutError from exc
    if not ok:
        raise value
    return value


def _ai_for(state: Any, call_id: str) -> Any:
    """The model reply that made a tool call."""
    for message in reversed(state["messages"]):
        if any(c.get("id") == call_id for c in getattr(message, "tool_calls", None) or []):
            return message
    return None


def _record(job: _Job, reply: Any, call: dict[str, Any], args: dict[str, Any],
            result: dict[str, Any]) -> None:
    """One step for the page, in the order the model made its calls (they
    can run in parallel). What the model wrote goes with its first call."""
    bench = job.bench
    ids = [c.get("id") for c in getattr(reply, "tool_calls", None) or []]
    position = ids.index(call["id"]) if call["id"] in ids else len(ids)
    why = str(args.get("why", "")).strip()
    step = AgentStep(
        tool=call["name"],
        thought=why or (_said(reply) if reply is not None and position == 0 else ""),
        text=_step_text(call["name"], args, result, bench.facts, bench.plan),
    )
    reply_id = getattr(reply, "id", None)
    # Steps from this same reply that came later in its calls go after this one.
    at = len(job.steps)
    while at > 0 and job.step_keys[at - 1][0] == reply_id and job.step_keys[at - 1][1] > position:
        at -= 1
    job.steps.insert(at, step)
    job.step_keys.insert(at, (reply_id, position))
    _update(job, steps=list(job.steps), cost=job.cost(), score=bench.valid_score())


def _graph(job: _Job) -> Any:
    """The planner for one plan, with its own memory of the conversation."""
    from langchain.agents import create_agent
    from langchain_core.messages import HumanMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import START, StateGraph
    from langgraph.types import interrupt

    model, name = _planner_model(job.user_id)
    job.model_name = name
    middleware = [_planner_middleware(job)]
    if name:
        from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

        # Cache the whole conversation so far on every reply: each turn
        # re-sends all the earlier ones, and cached input costs a tenth as much.
        middleware.append(AnthropicPromptCachingMiddleware())
    planner = create_agent(model, _tools(job), middleware=middleware, name="planner")

    def save(state: PlannerState) -> dict[str, Any]:
        """The plan the person sees: the finished one, or the last working one."""
        bench = job.bench
        facts = bench.facts
        plan = bench.plan
        notes = facts.notes
        if not plan:
            # The planner never planned: the app's own best plan instead.
            plan = meal_plan.optimize(facts.slots, facts.short, facts.priorities,
                                      fixed=facts.fixed, minutes=facts.minutes)
            bench.problems = []
        job.instructions = bench.instructions
        if bench.finished is None:
            notes.append(
                "The planner ran out of steps, so this is its last working plan"
                + (" with the gaps filled in by the app." if bench.problems else ".")
            )
            if bench.problems:
                plan = _fill_gaps(plan, facts)
        summary = bench.finished.summary.strip() if bench.finished else ""
        if bench.finished is not None:
            plan = _with_reasons(plan, bench.finished.reasons)
        if facts.skipped:
            notes.append("Not planned: " + ", ".join(
                f"{facts.day_label(d)} {m} ({why})" for (d, m), why in facts.skipped.items()) + ".")
        priced = _final_cost(facts, plan)
        with _lock:
            chat = list(job.debate.chat)
            draft = job.debate.draft_score  # the app's first plan stays the baseline
        chat.append(ChatTurn(role="planner", text=summary or "I ran out of steps; this is my "
                             "last working plan."))
        _update(
            job, status="done", stage="", error=None, plan=batches(plan, facts),
            steps=list(job.steps), summary=summary,
            trade_offs=[x.strip() for x in (bench.finished.trade_offs if bench.finished else [])
                        if x.strip()],
            draft_score=draft or bench.draft,
            score=meal_plan.score_plan(plan, facts.short, facts.priorities),
            packages=meal_plan.shopping(plan, facts.short),
            groceries=meal_plan.groceries(plan, facts.short),
            notes=notes, chat=chat, cost=job.cost(), budget=priced,
            skipped=[{"day": d, "meal": m, "reason": why} for (d, m), why in facts.skipped.items()],
        )
        return {}

    def review(state: PlannerState) -> Any:
        """Wait for the person. Runs again from the top when they answer, so
        nothing before interrupt() may change anything."""
        from langgraph.types import Command

        answer = interrupt({"plan_ready": True})
        message = str((answer or {}).get("message") or "").strip()
        if not message:
            return Command(goto="__end__")
        job.bench.finished = None
        job.turns, job.started = 0, time.monotonic()
        return Command(goto="planner",
                       update={"messages": [HumanMessage(content=_change_task(job.bench, message))]})

    graph = StateGraph(PlannerState)
    graph.add_node("planner", planner)
    graph.add_node("save", save)
    graph.add_node("review", review, destinations=("planner", "__end__"))
    graph.add_edge(START, "planner")
    graph.add_edge("planner", "save")
    graph.add_edge("save", "review")
    return graph.compile(checkpointer=InMemorySaver())


def _waiting(job: _Job) -> bool:
    """Paused at review, ready for a change, rather than stopped by an error."""
    if job.graph is None:
        return False
    return tuple(job.graph.get_state(_config(job)).next) == ("review",)


def _begin(job: _Job, task: str) -> None:
    """A new conversation with the planner on `task`."""
    job.thread_id = uuid.uuid4().hex
    job.graph = _graph(job)
    job.turns, job.started = 0, time.monotonic()
    job.graph.invoke(
        {"messages": [_opening(job.bench.facts, job.model_name, task)]}, _config(job))


def _run(job: _Job, facts: _Facts, request: str) -> None:
    """A new plan: the agent turns the person's words into instructions,
    the app plans under them, and the agent checks and reruns."""
    job.bench = _Bench(facts)
    job.set_steps([])
    try:
        if not facts.slots or not any(facts.short.candidates.values()):
            raise ValueError("There are no recipes to plan with. Check the shortlist's notes.")
        # Every plan fits the person's evenings, when the calendar can be read.
        _update(job, stage="Reading your calendar…")
        _calendar(job.user_id, facts)
        # Prices only when money matters: a budget, or cost as a goal. Kroger
        # lookups are the slowest part of planning, so a plain plan has none;
        # the planner turns them on if the person asks to save money.
        facts.price_for = job.user_id
        if facts.req.budget is not None or "cost_per_serving" in facts.priorities:
            _pricing(facts)
        if request:
            job.set_steps([AgentStep(tool="request", text=f"You asked: {request}")])
        _update(job, steps=list(job.steps), stage="The planner is reading your week…")
        _begin(job, _review_task(job.bench, request))
    except Exception as exc:
        _failed(job, facts, exc, keep_plan=False)


def _revise(job: _Job, message: str) -> None:
    """The person sent the finished plan back with a change to make: the
    same conversation picks up where it paused, so the planner remembers
    what it tried. After a failure there's nothing to resume, so it starts
    over from the current plan."""
    from langgraph.types import Command

    facts = job.facts
    facts.notes = list(facts.short.notes)
    with _lock:
        current = job.debate
    job.set_steps([*current.steps, AgentStep(tool="request", text=f"You asked: {message}")])
    try:
        _update(job, steps=list(job.steps), stage="The planner is changing the plan…")
        if _waiting(job):
            job.graph.invoke(Command(resume={"message": message}), _config(job))
            return
        job.bench = _Bench(facts)
        job.bench.instructions = dict(job.instructions)
        job.bench.start(current.plan)
        _begin(job, _revise_task(job.bench, message, current.chat[:-1]))
    except Exception as exc:
        _failed(job, facts, exc, keep_plan=True)


def _failed(job: _Job, facts: _Facts, exc: Exception, *, keep_plan: bool) -> None:
    logger.warning("meal plan failed", exc_info=True)
    message = str(exc) if isinstance(exc, ValueError) else "Planning stopped unexpectedly."
    if isinstance(exc, TimeoutError):
        message = "The planner took too long. Try again."
    # A failed change keeps the plan the person already has.
    _update(job, status="done" if keep_plan else "failed", stage="", error=message,
            notes=facts.notes, steps=list(job.steps), cost=job.cost())
