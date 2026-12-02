"""Choose recipes, step 2: a planner and three checkers.

1. The planner (a stronger model) drafts the meals, weighing the person's
   priorities in their order.
2. Three checkers (a small model each, at the same time) look at the draft
   through one priority each, and suggest a few swaps with the gain in
   numbers.
3. The planner takes or turns down each swap, weighing them by the
   priorities' order, and writes the final plan.

Code works out the facts (meal_plan.shortlist) and checks every plan: only
shortlisted recipes, every slot filled once, no recipe cooked twice,
leftovers only when allowed, from an earlier day's cooking, at most 3
days old and no more often than the person allows. It
also works out how much of each recipe to make, so no model does arithmetic.
"""

from __future__ import annotations

import logging
import math
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

from app.modules.recipes.schemas import Recipe
from app.modules.shared import config
from app.modules.shop import meal_plan
from app.modules.shop.schemas import (
    DebateTurn,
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
_SWAPS = 3  # suggestions per checker, at most

# What each priority means, and the facts that show it.
GUIDES = {
    "pantry": "Use the most pantry items (the 'pantry' fact), so less has to "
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
}


class _Meal(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe: str = Field(description="The candidate's id, such as d3.")
    leftovers_from_day: int | None = Field(
        default=None,
        description="Set when this meal is leftovers of that earlier day's recipe.",
    )
    why: str = Field(description="One short sentence on why it works.")


class _PlannerAnswer(BaseModel):
    """The planner's answer, for the draft and the final plan alike: one
    schema, because a different one would miss the cached facts."""

    # Meals first, so the rest is written about the plan as decided.
    meals: list[_Meal]
    reasoning: str = Field(description="2-3 sentences on how the plan balances the priorities.")
    decisions: list[str] = Field(
        default_factory=list,
        description="Final plan only: one line per suggested swap, taken or not, and why.",
    )
    trade_offs: list[str] = Field(
        default_factory=list, description="Final plan only: the main trade-offs, one line each."
    )


class _Swap(BaseModel):
    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe: str = Field(description="The candidate id to put in this slot.")
    leftovers_from_day: int | None = Field(
        default=None, description="Set to make this slot leftovers of that day's recipe."
    )
    reason: str = Field(description="What it gains, in numbers, and what it costs.")


class _Check(BaseModel):
    verdict: str = Field(description="1-2 sentences: how well the draft does on your priority.")
    swaps: list[_Swap] = Field(description=f"At most {_SWAPS}; none if the draft does well.")


# --- the shared facts ---


class _Facts:
    """The shortlist with short ids (d1, l2, ...) the models use."""

    def __init__(self, req: MealPlanRequest, short: MealShortlist, recipes: dict[str, Recipe]):
        self.req = req
        self.short = short
        self.recipes = recipes
        self.ids: dict[str, MealCandidate] = {}  # short id -> candidate
        self.sid: dict[tuple[str, str], str] = {}  # (meal, recipe id) -> short id
        self.by_meal: dict[str, set[str]] = {}  # meal -> recipe ids allowed
        for meal, found in short.candidates.items():
            for n, c in enumerate(found, 1):
                self.ids[f"{meal[0]}{n}"] = c
                self.sid[(meal, c.recipe_id)] = f"{meal[0]}{n}"
            self.by_meal[meal] = {c.recipe_id for c in found}
        self.days = max(short.slots.values(), default=0)
        self.slots = [
            (day, meal)
            for day in range(1, self.days + 1)
            for meal in meal_plan.PLANNED_MEALS
            if day <= short.slots.get(meal, 0)
        ]
        self.calendar: list[str] = []
        self.notes: list[str] = list(short.notes)

    def day_label(self, day: int) -> str:
        if self.req.start_date is None:
            return f"Day {day}"
        when = self.req.start_date + timedelta(days=day - 1)
        return f"Day {day} ({when:%a %b} {when.day})"

    def short_id(self, meal: str, recipe_id: str) -> str:
        found = self.sid.get((meal, recipe_id))
        return found or next((s for (_m, r), s in self.sid.items() if r == recipe_id), "?")

    def text(self) -> str:
        lines = [f"{self.req.servings} servings per meal.", "", "Slots to fill:"]
        for day in range(1, self.days + 1):
            meals = [m for d, m in self.slots if d == day]
            lines.append(f"- {self.day_label(day)}: {', '.join(meals)}")
        if self.calendar:
            lines += ["", "Free cooking time (from the person's calendar):", *self.calendar]
        for meal in meal_plan.PLANNED_MEALS:
            if meal not in self.short.slots:
                continue
            lines += ["", f"{meal.upper()} candidates:"]
            for sid, c in self.ids.items():
                if sid[0] == meal[0]:
                    lines.append(f"{sid} | {_candidate_line(c)}")
        return "\n".join(lines)


def _candidate_line(c: MealCandidate) -> str:
    parts = [
        c.title,
        f"{c.total_time_minutes} min" if c.total_time_minutes is not None else "time ?",
        f"serves {c.servings}" if c.servings else "serves ?",
    ]
    if c.cuisine:
        parts.append(c.cuisine)
    if c.sale_savings:
        parts.append(f"sale saves ${c.sale_savings:.2f}")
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
    """Free cooking time per day, for "Fits my calendar"."""
    from app.modules.calendar.agent_tools import get_cooking_availability
    from app.modules.calendar.schemas import AvailabilityRequest

    try:
        found = get_cooking_availability(user_id, AvailabilityRequest(
            start_date=facts.req.start_date or date.today(),
            timezone_name=facts.req.timezone or "UTC",
            days=max(1, min(facts.days, 31)),
        ))
    except Exception as exc:  # not connected, or Google is down
        logger.info("no calendar for the meal plan: %s", exc)
        facts.notes.append(
            "Your calendar couldn't be read, so \"Fits my calendar\" had no "
            "free times to go on. Connect Google Calendar in your Profile."
        )
        return
    for n, day in enumerate(found.get("availability", [])[: facts.days], 1):
        facts.calendar.append(
            f"- {facts.day_label(n)}: longest free stretch "
            f"{day.get('longest_available_minutes', 0)} min before the meal"
        )


# --- checking plans ---


def _check(meals: list[_Meal], facts: _Facts) -> tuple[list[PlannedMeal], list[str]]:
    """The plan's valid meals, and what's wrong with it."""
    allowed = facts.req.leftovers  # times one dish may be eaten again
    problems: list[str] = []
    out: dict[tuple[int, str], PlannedMeal] = {}
    cooked: dict[int, set[str]] = {}  # day -> recipe ids cooked that day
    eaten_again: dict[tuple[int, str], int] = {}  # (day cooked, recipe) -> times
    slots = set(facts.slots)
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
        if m.leftovers_from_day is not None:
            if not allowed:
                problems.append(f"{where}: leftovers aren't allowed in this plan.")
                continue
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
            source = (m.leftovers_from_day, rid)
            if eaten_again.get(source, 0) >= allowed:
                problems.append(
                    f"{where}: {candidate.title} is already eaten again {allowed} "
                    f"time{'s' if allowed != 1 else ''}, the most allowed."
                )
                continue
            eaten_again[source] = eaten_again.get(source, 0) + 1
        else:
            if rid not in facts.by_meal.get(m.meal, set()):
                problems.append(f"{where}: {candidate.title} isn't a {m.meal} candidate.")
                continue
            if any(rid in ids for ids in cooked.values()) and len(
                facts.by_meal.get(m.meal, ())
            ) >= facts.short.slots.get(m.meal, 0):
                problems.append(
                    f"{where}: {candidate.title} is already cooked; choose another "
                    "recipe" + (" or mark it leftovers" if allowed else "") + "."
                )
                continue
            cooked.setdefault(m.day, set()).add(rid)
        out[(m.day, m.meal)] = PlannedMeal(
            day=m.day, meal=m.meal, recipe_id=rid, title=candidate.title,
            leftovers_from_day=m.leftovers_from_day, why=m.why.strip(),
        )
    missing = [s for s in facts.slots if s not in out]
    if missing:
        problems.append(
            "Not filled: " + ", ".join(f"{facts.day_label(d)} {m}" for d, m in missing) + "."
        )
    return [out[s] for s in facts.slots if s in out], problems


def _fill_gaps(plan: list[PlannedMeal], facts: _Facts) -> list[PlannedMeal]:
    """Fill empty slots with the first unused candidate (only when the
    planner's plan still has gaps after a retry)."""
    have = {(p.day, p.meal): p for p in plan}
    used = {p.recipe_id for p in plan}
    for day, meal in facts.slots:
        if (day, meal) in have:
            continue
        found = facts.short.candidates.get(meal, [])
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


class set_plan(BaseModel):
    """Start here: write the whole plan. Replaces the working plan. Returns
    any rule problems and the plan's score on each priority."""

    meals: list[_Meal]


class swap_meal(BaseModel):
    """Change one meal of the working plan. Returns the new scores, or why
    the change wasn't made."""

    day: int
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe: str = Field(description="The candidate's id, such as d3.")
    leftovers_from_day: int | None = Field(
        default=None, description="Set to make this meal leftovers of that day's recipe."
    )
    why: str = Field(description="One short sentence on why.")


class find_swaps(BaseModel):
    """Changes to the working plan that raise one priority's score most,
    worked out exactly by code, with what each does to the total."""

    priority: str = Field(description="A priority's number in the person's order: 1, 2 or 3.")


class recipe_details(BaseModel):
    """Every fact about one candidate recipe."""

    recipe: str = Field(description="The candidate's id, such as d3.")


class finish(BaseModel):
    """Finish: submit the working plan. Refused while it breaks a rule."""

    summary: str = Field(description="2-3 sentences on how the plan balances the priorities.")
    trade_offs: list[str] = Field(
        default_factory=list, description="The main trade-offs, one line each."
    )


PLANNER_TOOLS: dict[str, type[BaseModel]] = {
    tool.__name__: tool for tool in (set_plan, swap_meal, find_swaps, recipe_details, finish)
}


class _Bench:
    """The planner agent's working plan. Every tool acts on it through
    code, so the rules are always checked and every number is exact."""

    def __init__(self, facts: _Facts) -> None:
        self.facts = facts
        self.plan: list[PlannedMeal] = []
        self.problems: list[str] = ["There's no plan yet: call set_plan first."]
        self.draft: PlanScore | None = None  # the score of the first plan
        self.finished: finish | None = None

    def score(self) -> PlanScore:
        return meal_plan.score_plan(self.plan, self.facts.short, self.facts.req.priorities)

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

    def _as_meals(self, plan: list[PlannedMeal]) -> list[_Meal]:
        return [
            _Meal(day=p.day, meal=p.meal, recipe=self.facts.short_id(p.meal, p.recipe_id),
                  leftovers_from_day=p.leftovers_from_day, why=p.why or "-")
            for p in plan
        ]

    def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """One tool call; the result goes back to the model as JSON."""
        tool = PLANNER_TOOLS.get(name)
        if tool is None:
            return {"error": f"There's no tool called {name!r}."}
        call = tool.model_validate(args)  # ValidationError: the caller reports it
        return getattr(self, f"_{name}")(call)

    def _set_plan(self, call: set_plan) -> dict[str, Any]:
        self.plan, self.problems = _check(call.meals, self.facts)
        if self.draft is None:
            self.draft = self.score()
        return {"problems": self.problems, "score": self._card()}

    def _swap_meal(self, call: swap_meal) -> dict[str, Any]:
        new = _Meal(day=call.day, meal=call.meal, recipe=call.recipe,
                    leftovers_from_day=call.leftovers_from_day, why=call.why)
        meals = [m for m in self._as_meals(self.plan) if (m.day, m.meal) != (call.day, call.meal)]
        plan, problems = _check([*meals, new], self.facts)
        added = [p for p in problems if p not in self.problems]
        if added:
            return {"changed": False, "problems": added}
        before = self.score().total
        self.plan, self.problems = plan, problems
        after = self.score()
        change = None if before is None or after.total is None else round(after.total - before, 1)
        return {"changed": True, "total_change": change, "problems": problems,
                "score": self._card()}

    def _find_swaps(self, call: find_swaps) -> dict[str, Any]:
        ranked = self.facts.req.priorities
        pid = call.priority.strip()
        if pid.isdigit() and 1 <= int(pid) <= len(ranked):
            pid = ranked[int(pid) - 1]
        elif pid not in ranked:
            pid = next((p for p in ranked if _label(p).casefold() == pid.casefold()), "")
        if not pid:
            return {"error": f"Give a priority's number, 1 to {len(ranked)}."}
        if pid not in meal_plan.MEASURES:
            return {"swaps": [], "note": f"Code can't measure \"{_label(pid)}\"; judge it yourself."}
        if self.problems:
            return {"error": "Fix the plan's problems first.", "problems": self.problems}
        swaps = meal_plan.best_swaps(pid, self.plan, self.facts.short, ranked)
        return {
            "priority": _label(pid),
            "swaps": [
                {"day": w.day, "meal": w.meal,
                 "recipe": self.facts.short_id(w.meal, w.recipe_id), "title": w.title,
                 "replaces": w.replaces, "gain": w.gain, "total_change": w.total_change}
                for w in swaps
            ],
        }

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

    def _finish(self, call: finish) -> dict[str, Any]:
        if self.problems:
            return {"finished": False, "problems": self.problems}
        self.finished = call
        return {"finished": True}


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


def _swap_text(swap: _Swap, plan: list[PlannedMeal], facts: _Facts) -> str | None:
    """"Day 2 dinner: Taco Soup → Chili. Saves $4." or None when the swap
    names a slot or recipe that can't be used there."""
    candidate = facts.ids.get(swap.recipe.strip().casefold())
    if (swap.day, swap.meal) not in set(facts.slots) or candidate is None:
        return None
    if swap.leftovers_from_day is None and candidate.recipe_id not in facts.by_meal.get(
        swap.meal, set()
    ):
        return None
    now = next((p for p in plan if (p.day, p.meal) == (swap.day, swap.meal)), None)
    new = candidate.title + (
        f" (leftovers from day {swap.leftovers_from_day})" if swap.leftovers_from_day else ""
    )
    before = f"{now.title} → " if now else ""
    return f"{facts.day_label(swap.day)} {swap.meal}: {before}{new}. {swap.reason.strip()}"


# --- the models ---


def _ask(
    user_id: str, prefix: str, task: str, schema: type[BaseModel], *, planner: bool
) -> tuple[Any, float]:
    """One answer from the user's own model, and its cost in dollars.

    `prefix` (the priorities and facts) is the same for every call, so the
    planner's second call reads it from Claude's cache. With Claude: a
    stronger model plans, a small one checks. Other providers use the
    user's usual model. Tests replace this."""
    from langchain_core.messages import HumanMessage

    from app.modules.recipes.normalize import invoke_structured
    from app.modules.settings.store import get_store
    from app.modules.shop import model_call

    if get_store().get(user_id).provider_for("shop_agent") != "anthropic":
        return invoke_structured(user_id, prefix + "\n\n" + task, schema, task="shop_agent"), 0.0

    name = config.MEAL_PLANNER_CLAUDE_MODEL if planner else config.MEAL_CHECKER_CLAUDE_MODEL
    effort = config.MEAL_PLANNER_CLAUDE_EFFORT if planner else ""
    # Only the planner reads the facts twice; the checkers run at the same
    # time, so caching for them would only cost the write.
    first: dict[str, Any] = {"type": "text", "text": prefix}
    if planner:
        first["cache_control"] = {"type": "ephemeral"}
    message = HumanMessage(content=[first, {"type": "text", "text": task}])
    cost = 0.0

    def price(raw: Any) -> None:
        nonlocal cost
        usage = (getattr(raw, "response_metadata", None) or {}).get("usage") or {}
        cost += _cost(name, usage)

    try:
        answer = model_call.ask(model_call.claude(user_id, name, effort), schema, [message],
                                on_raw=price)
    except Exception as exc:
        # Tokens already paid for still count toward the plan's cost.
        exc.spent = cost  # type: ignore[attr-defined]
        raise
    return answer, cost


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


def _label(pid: str) -> str:
    return next(p.label for p in meal_plan.PRIORITIES if p.id == pid)


def _rules(leftovers: int) -> str:
    rules = (
        "Rules: fill every slot exactly once, with a candidate id from that "
        "meal's list. Don't cook the same recipe twice."
    )
    if leftovers:
        times = "once" if leftovers == 1 else f"up to {leftovers} times"
        rules += (
            " Leftovers are allowed, not required: a meal may be leftovers of "
            "a recipe cooked on an earlier day (give that recipe's id and set "
            "leftovers_from_day), eaten at any meal within "
            f"{LEFTOVER_DAYS} days of cooking. One cooked dish may be eaten "
            f"again {times}. Use leftovers where they help the priorities "
            "(fewer recipes to cook and buy for), with recipes that reheat "
            "well (soups, chili, casseroles, pasta bakes), not salads or "
            "fried food. Code makes the cooked recipe big enough."
        )
    else:
        rules += " No leftovers: every meal is cooked fresh."
    return rules


def _prefix(facts: _Facts) -> str:
    """The start of every request, the same each time so it can be cached."""
    priorities = "\n".join(
        f"{n}. {_label(p)}: {GUIDES[p]}" for n, p in enumerate(facts.req.priorities, 1)
    )
    return (
        "You are helping plan a household's meals from their own recipes.\n\n"
        f"Their priorities, most important first:\n{priorities}\n\n"
        "The facts below were worked out from the recipes. Trust them and "
        "don't assume facts that aren't listed.\n\n"
        + facts.text()
        + "\n\n" + _rules(facts.req.leftovers)
    )


def _plan_text(meals: list[PlannedMeal], facts: _Facts) -> str:
    return "\n".join(
        f"- {facts.day_label(p.day)} {p.meal}: {facts.short_id(p.meal, p.recipe_id)} {p.title}"
        + (f" (leftovers from day {p.leftovers_from_day})" if p.leftovers_from_day else "")
        for p in meals
    )


_DRAFT_TASK = (
    "You are the planner. Choose the meals: the plan that does best across "
    "all the priorities, weighted by their order (the first matters most). "
    "For each meal, one sentence on why it works. Then 2-3 sentences of "
    "reasoning on how the plan balances the priorities. Leave decisions and "
    "trade_offs empty for now."
)


def _check_task(pid: str, rank: int, draft: DebateTurn, facts: _Facts) -> str:
    return (
        "A planner has drafted the plan below. You check it for one "
        f"priority: \"{_label(pid)}\" (their number {rank}).\n\n"
        f"The draft:\n{_plan_text(draft.meals, facts)}\n\n"
        f"The planner's reasoning: {draft.argument}\n\n"
        "Look at the draft only through your priority: where does it do worse "
        f"on it than it could? Suggest at most {_SWAPS} swaps that would "
        "clearly help, each naming a slot and the candidate id to put there. "
        "Use the facts and put numbers on the gain (dollars, minutes, "
        "ingredients shared, pantry items used). Don't suggest a swap that "
        "costs a higher-ranked priority more than it gains. If the draft "
        "already does well on your priority, say so and suggest no swaps."
    )


def _final_task(draft: DebateTurn, checks: list[DebateTurn], facts: _Facts) -> str:
    notes = "\n\n".join(
        f"Checker for \"{c.priority}\" (their number {c.rank}): {c.argument}\n"
        + ("\n".join(f"- {s}" for s in c.swaps) if c.swaps else "- No swaps.")
        for c in checks
    )
    return (
        f"You are the planner. Your draft:\n{_plan_text(draft.meals, facts)}\n\n"
        f"Your reasoning: {draft.argument}\n\n"
        "Checkers each looked at the draft through one priority:\n\n"
        f"{notes}\n\n"
        "Decide on each suggested swap: take it when it makes the plan better "
        "overall, weighing the priorities by their order; otherwise keep your "
        "meal. You may make other changes the checks point to. Write the "
        "final plan, one sentence per meal on why it works. Then the "
        "decisions: one line per suggested swap saying whether you took it "
        "and why. Then reasoning: a 2-3 sentence summary of the final plan. "
        "Then its main trade-offs."
    )


# --- running it ---


class _Job:
    def __init__(self, user_id: str, debate: MealDebate) -> None:
        self.user_id = user_id
        self.debate = debate
        self.spent = 0.0  # dollars so far, failed calls included (lock held)

    def ask(self, prefix: str, task: str, schema: type[BaseModel], *, planner: bool) -> Any:
        """_ask, adding what it cost to the plan's total, even if it fails."""
        try:
            answer, cost = _ask(self.user_id, prefix, task, schema, planner=planner)
        except Exception as exc:
            with _lock:
                self.spent += getattr(exc, "spent", 0.0)
            raise
        with _lock:
            self.spent += cost
        return answer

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


def start(user_id: str, req: MealPlanRequest, short: MealShortlist, recipes: list[Recipe]) -> MealDebate:
    """Start planning in the background. One plan at a time per person, so
    a double click can't pay for two."""
    debate = MealDebate(debate_id=uuid.uuid4().hex, stage="Starting…")
    job = _Job(user_id, debate)
    with _lock:
        if any(j.user_id == user_id and j.debate.status == "running" for j in _jobs.values()):
            raise AlreadyPlanning("A plan is already being made. Wait for it to finish.")
        _jobs[debate.debate_id] = job
        for old in list(_jobs)[:-_KEEP]:
            if _jobs[old].debate.status != "running":
                del _jobs[old]
    facts = _Facts(req, short, {r.recipe_id: r for r in recipes})
    _spawn(lambda: _run(job, facts))
    return debate


def get(user_id: str, debate_id: str) -> MealDebate | None:
    with _lock:
        job = _jobs.get(debate_id)
        return job.debate if job and job.user_id == user_id else None


def _plan_until_valid(
    job: _Job, prefix: str, task: str, facts: _Facts
) -> tuple[_PlannerAnswer, list[PlannedMeal]]:
    """Ask the planner; one retry with the problems listed; then fill gaps."""
    answer = job.ask(prefix, task, _PlannerAnswer, planner=True)
    meals, problems = _check(answer.meals, facts)
    if problems:
        answer = job.ask(
            prefix,
            task + "\n\nYour last plan had problems:\n- " + "\n- ".join(problems)
            + "\nFix them.",
            _PlannerAnswer, planner=True,
        )
        meals, problems = _check(answer.meals, facts)
        if problems:
            meals = _fill_gaps(meals, facts)
    return answer, meals


def _checks(job: _Job, prefix: str, draft: DebateTurn, facts: _Facts) -> list[DebateTurn]:
    """Every priority's checker, at the same time."""

    def check(rank_pid: tuple[int, str]) -> DebateTurn:
        rank, pid = rank_pid
        found = job.ask(prefix, _check_task(pid, rank, draft, facts), _Check, planner=False)
        swaps = [_swap_text(s, draft.meals, facts) for s in found.swaps[:_SWAPS]]
        return DebateTurn(
            role="checker", priority=_label(pid), rank=rank,
            argument=found.verdict.strip(), swaps=[s for s in swaps if s],
        )

    ranked = list(enumerate(facts.req.priorities, 1))
    with ThreadPoolExecutor(max_workers=len(ranked)) as pool:
        # Every checker finishes (and its cost is counted) before a failure
        # is raised.
        futures = [pool.submit(check, r) for r in ranked]
    return [f.result() for f in futures]


def _run(job: _Job, facts: _Facts) -> None:
    try:
        if not facts.slots or not any(facts.short.candidates.values()):
            raise ValueError("There are no recipes to plan with. Check the shortlist's notes.")
        if "calendar" in facts.req.priorities:
            _update(job, stage="Reading your calendar…")
            _calendar(job.user_id, facts)
        prefix = _prefix(facts)

        _update(job, stage="The planner is drafting the meals…")
        answer, meals = _plan_until_valid(job, prefix, _DRAFT_TASK, facts)
        draft = DebateTurn(role="planner", argument=answer.reasoning.strip(), meals=meals)
        _update(job, turns=[draft], cost=job.cost(),
                stage="Checking the draft against each priority…")

        checks = _checks(job, prefix, draft, facts)
        _update(job, turns=[draft, *checks], cost=job.cost(),
                stage="The planner is weighing the suggestions…")

        final, plan = _plan_until_valid(job, prefix, _final_task(draft, checks, facts), facts)
        _update(
            job, status="done", stage="", plan=batches(plan, facts),
            summary=final.reasoning.strip(),
            trade_offs=[t.strip() for t in final.trade_offs if t.strip()],
            decisions=[d.strip() for d in final.decisions if d.strip()],
            notes=facts.notes, cost=job.cost(),
        )
    except Exception as exc:
        logger.warning("meal plan failed", exc_info=True)
        message = str(exc) if isinstance(exc, ValueError) else "Planning stopped unexpectedly."
        _update(job, status="failed", stage="", error=message, notes=facts.notes,
                cost=job.cost())
