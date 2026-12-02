"""Choose recipes, step 2: a planner agent that plans with tools.

The planner (the user's model) works on a plan held by code, through
tools: set_plan writes a plan, find_swaps asks code for the changes that
raise one priority's score most, swap_meal changes one meal,
recipe_details reads a recipe's facts, and finish submits the plan. It
decides what to look at and which changes to take, until it finishes or
runs out of steps.

Code does all the measuring: it works out the facts (meal_plan.shortlist),
scores every plan on each priority with a total weighted 3/2/1
(meal_plan.score_plan), and checks every plan: only shortlisted recipes,
every slot filled once, no recipe cooked twice, leftovers only when
allowed, from an earlier day's cooking, at most 3 days old and no more
often than the person allows. It also works out how much of each recipe
to make, so no model does arithmetic.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import uuid
from datetime import date, timedelta
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from app.modules.recipes.schemas import Recipe
from app.modules.shared import config
from app.modules.shop import meal_plan
from app.modules.shop.schemas import (
    AgentStep,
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


# --- running it ---


class _Job:
    def __init__(self, user_id: str, debate: MealDebate) -> None:
        self.user_id = user_id
        self.debate = debate
        self.spent = 0.0  # dollars so far (lock held)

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


# --- the planner agent ---

_TASK = (
    "You are the planner. Plan the meals with your tools:\n"
    "1. set_plan with your best first plan, weighing the priorities by "
    "their order (the total weighs them 3, 2 and 1).\n"
    "2. Improve it: find_swaps on the priorities where it scores lowest, "
    "then swap_meal for the changes worth making. A change that lowers "
    "the total is worth it only for something the scores can't see (a "
    "dish that won't reheat, the same meat twice in a row). Use "
    "recipe_details when a recipe's facts matter.\n"
    "3. finish when no change would clearly help, with a short summary "
    "and the main trade-offs.\n"
    "Every result shows the plan's scores: trust them rather than working "
    f"numbers out yourself. You have at most {MAX_TURNS} replies, so "
    "don't check what you already know."
)
_NUDGE = "Use your tools. Call finish when the plan is ready."


def _planner_model(user_id: str) -> tuple[Any, str | None]:
    """The user's own model with the planner's tools, and the Claude model's
    name (for its price), or None for other providers. Tests replace this."""
    from app.modules.settings.store import get_store
    from app.modules.shared.llm import build_chat_model
    from app.modules.shop import model_call

    settings = get_store().get(user_id)
    provider = settings.provider_for("shop_agent")
    tools = list(PLANNER_TOOLS.values())
    if provider == "anthropic":
        name = config.MEAL_PLANNER_CLAUDE_MODEL
        model = model_call.claude(user_id, name, config.MEAL_PLANNER_CLAUDE_EFFORT)
        # Cache the whole conversation so far on every reply, not just the
        # facts: each turn re-sends all the earlier ones, and cached input
        # costs a tenth as much.
        return model.bind_tools(tools).bind(cache_control={"type": "ephemeral"}), name
    model = build_chat_model(
        provider,
        openai_api_key=settings.openai_api_key,
        ollama_model=settings.ollama_model,
        temperature=0,
    )
    return model.bind_tools(tools), None


def _said(reply: Any) -> str:
    """The text the model wrote alongside its tool calls."""
    content = reply.content
    if isinstance(content, str):
        return content.strip()
    return " ".join(
        b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
    ).strip()


def _step_text(name: str, args: dict[str, Any], result: dict[str, Any], facts: _Facts) -> str:
    """What one tool call did, for the page."""
    if "error" in result:
        return f"{name}: {result['error']}"
    if name == "set_plan":
        total = (result.get("score") or {}).get("total")
        problems = result.get("problems") or []
        return "Wrote a plan" + (f" (score {total})" if total is not None else "") + (
            f" with {len(problems)} problem{'s' if len(problems) != 1 else ''} to fix"
            if problems else "")
    if name == "swap_meal":
        where = f"{facts.day_label(args.get('day', 0))} {args.get('meal', '')}"
        c = facts.ids.get(str(args.get("recipe", "")).casefold())
        what = c.title if c else str(args.get("recipe"))
        if args.get("leftovers_from_day"):
            what += f" (leftovers from day {args['leftovers_from_day']})"
        if not result.get("changed"):
            return f"Tried {what} for {where}, but: " + "; ".join(result.get("problems", []))
        change = result.get("total_change")
        sign = f" (total {change:+.1f})" if isinstance(change, (int, float)) else ""
        return f"{where}: {what}{sign}. {args.get('why', '')}".strip()
    if name == "find_swaps":
        if result.get("note"):
            return result["note"]
        swaps = result.get("swaps") or []
        return f"Asked code for swaps on {result.get('priority')}: " + (
            "; ".join(
                f"{s['title']} for {s['replaces']} (+{s['gain']}"
                + (f", total {s['total_change']:+.1f}" if s.get("total_change") is not None else "")
                + ")"
                for s in swaps
            ) or "none would help")
    if name == "recipe_details":
        return "Looked at " + str(result.get("facts", "")).split(" | ")[0]
    if name == "finish":
        return "Finished." if result.get("finished") else "Tried to finish, but the plan has problems."
    return name


def _ask_model(job: _Job, model: Any, name: str | None, messages: list[Any], seconds: float) -> Any:
    """One reply, with one retry; a missing key isn't retried."""
    from app.modules.shop.agent import invoke_within

    last: Exception | None = None
    for _attempt in range(2):
        try:
            reply = invoke_within(model, messages, seconds)
        except Exception as exc:
            last = exc
            if isinstance(exc, (ValueError, TimeoutError)):
                raise
            continue
        if name:
            usage = (getattr(reply, "response_metadata", None) or {}).get("usage") or {}
            job.add_cost(_cost(name, usage))
        return reply
    assert last is not None
    raise last


def _run(job: _Job, facts: _Facts) -> None:
    from langchain_core.messages import HumanMessage, ToolMessage

    bench = _Bench(facts)
    steps: list[AgentStep] = []
    try:
        if not facts.slots or not any(facts.short.candidates.values()):
            raise ValueError("There are no recipes to plan with. Check the shortlist's notes.")
        if "calendar" in facts.req.priorities:
            _update(job, stage="Reading your calendar…")
            _calendar(job.user_id, facts)
        model, name = _planner_model(job.user_id)
        # The facts are the same on every turn: cached after the first.
        first: dict[str, Any] = {"type": "text", "text": _prefix(facts)}
        if name:
            first["cache_control"] = {"type": "ephemeral"}
        messages: list[Any] = [HumanMessage(content=[first, {"type": "text", "text": _TASK}])]
        started = time.monotonic()
        _update(job, stage="The planner is drafting the meals…")
        for _turn in range(MAX_TURNS):
            left = MAX_SECONDS - (time.monotonic() - started)
            if left <= 0:
                break
            reply = _ask_model(job, model, name, messages, left)
            messages.append(reply)
            thought = _said(reply)
            calls = list(reply.tool_calls or [])
            # Every call must get a reply, or the provider rejects the history.
            for bad in reply.invalid_tool_calls or []:
                messages.append(ToolMessage(
                    json.dumps({"error": "That call wasn't valid JSON. Try again."}),
                    tool_call_id=bad.get("id") or "invalid",
                ))
            if not calls:
                messages.append(HumanMessage(content=_NUDGE))
                continue
            for call in calls:
                try:
                    result = bench.run(call["name"], call.get("args") or {})
                except ValidationError as exc:
                    result = {"error": "Those arguments don't fit the tool: "
                              + "; ".join(e["msg"] for e in exc.errors()[:3])}
                messages.append(ToolMessage(json.dumps(result), tool_call_id=call["id"]))
                steps.append(AgentStep(
                    tool=call["name"], thought=thought,
                    text=_step_text(call["name"], call.get("args") or {}, result, facts),
                ))
                thought = ""  # shown once, with the first call it led to
            _update(
                job, steps=list(steps), cost=job.cost(),
                score=bench.score() if bench.plan else None, draft_score=bench.draft,
                stage="The planner is checking swaps…" if bench.plan else "",
            )
            if bench.finished:
                break

        plan = bench.plan
        notes = facts.notes
        if bench.finished is None:
            notes.append(
                "The planner ran out of steps, so this is its last working plan"
                + (" with the gaps filled in by the app." if bench.problems else ".")
            )
            if bench.problems:
                plan = _fill_gaps(plan, facts)
        final = meal_plan.score_plan(plan, facts.short, facts.req.priorities)
        _update(
            job, status="done", stage="", plan=batches(plan, facts), steps=steps,
            summary=bench.finished.summary.strip() if bench.finished else "",
            trade_offs=[x.strip() for x in (bench.finished.trade_offs if bench.finished else [])
                        if x.strip()],
            draft_score=bench.draft, score=final, notes=notes, cost=job.cost(),
        )
    except Exception as exc:
        logger.warning("meal plan failed", exc_info=True)
        message = str(exc) if isinstance(exc, ValueError) else "Planning stopped unexpectedly."
        if isinstance(exc, TimeoutError):
            message = "The planner took too long. Try again."
        _update(job, status="failed", stage="", error=message, notes=facts.notes,
                steps=steps, cost=job.cost())
