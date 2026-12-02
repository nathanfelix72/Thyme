"""Choose recipes, step 2: the app optimizes, a planner agent reviews.

1. Code finds the plan that scores best on the person's priorities
   (meal_plan.optimize: a 3/2/1 weighted total, improved one change at a
   time until no change helps).
2. The planner agent (the user's model) reviews it for what the scores
   can't see: a soup for breakfast, the same meat three nights running, a
   salad as leftovers, a big batch that could feed later meals. It works
   through tools: set_plan rewrites the whole plan, find_swaps asks code
   for the changes that raise one priority most, recipe_details reads a
   recipe's facts, and finish submits the plan with a summary. Every
   change it makes shows its cost or gain in code's scores.

Code does all the measuring and checks every plan: only shortlisted
recipes, every slot filled once, no recipe cooked twice, leftovers only
when allowed, from an earlier day's cooking, at most 3 days old and no
more often than the person allows. It also works out how much of each
recipe to make, so no model does arithmetic.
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
        self.short = short
        self.recipes = recipes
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
        self.days = max(short.slots.values(), default=0)
        self.slots = [
            (day, meal)
            for day in range(1, self.days + 1)
            for meal in meal_plan.PLANNED_MEALS
            if day <= short.slots.get(meal, 0)
        ]
        # (day, meal) -> recipe id of the meals the person is already making.
        self.fixed: dict[tuple[int, str], str] = {(f.day, f.meal): f.recipe_id for f in req.fixed}
        self.calendar: list[str] = []
        self.notes: list[str] = list(short.notes)

    def day_label(self, day: int) -> str:
        if self.req.start_date is None:
            return f"Day {day}"
        when = self.req.start_date + timedelta(days=day - 1)
        return f"Day {day} ({when:%a %b} {when.day})"

    def short_id(self, recipe_id: str) -> str:
        return self.sid.get(recipe_id, "?")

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
        kept = facts.fixed.get((m.day, m.meal))
        if kept and (rid != kept or m.leftovers_from_day is not None):
            title = facts.ids[facts.short_id(kept)].title if kept in facts.sid else "it"
            problems.append(
                f"{where}: the person is already making {title} for this meal; keep it."
            )
            continue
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
    """Write the whole plan; call it again with the whole revised plan to
    make any change. Returns the rule problems, or, once there are none,
    the plan's score on each priority."""

    meals: list[_Meal]


class find_swaps(BaseModel):
    """Changes to the working plan that raise one priority's score most,
    worked out exactly by code, with what each does to the total."""

    priority: str = Field(description="A priority's number in the person's order: 1, 2 or 3.")


class recipe_details(BaseModel):
    """Every fact about one candidate recipe."""

    recipe: str = Field(description="The recipe's id, such as r3.")


class finish(BaseModel):
    """Finish: submit the working plan. Refused while it breaks a rule."""

    summary: str = Field(description="2-3 sentences on how the plan balances the priorities.")
    trade_offs: list[str] = Field(
        default_factory=list, description="The main trade-offs, one line each."
    )


PLANNER_TOOLS: dict[str, type[BaseModel]] = {
    tool.__name__: tool for tool in (set_plan, find_swaps, recipe_details, finish)
}


class _Bench:
    """The planner agent's working plan. Every tool acts on it through
    code, so the rules are always checked and every number is exact."""

    def __init__(self, facts: _Facts) -> None:
        self.facts = facts
        self.plan: list[PlannedMeal] = []
        self.problems: list[str] = ["There's no plan yet: call set_plan first."]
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
            self.draft = self.score()
            self.total = self.draft.total

    def valid_score(self) -> PlanScore | None:
        """The working plan's score, or None while it breaks a rule (an
        unfinished plan's score would compare unfairly)."""
        return None if self.problems else self.score()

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
        return {"problems": [], "total_change": change, "score": self._card()}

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
        swaps = meal_plan.best_swaps(pid, self.plan, self.facts.short, ranked,
                                     fixed=set(self.facts.fixed))
        return {
            "priority": _label(pid),
            "swaps": [
                {"day": w.day, "meal": w.meal,
                 "recipe": self.facts.short_id(w.recipe_id), "title": w.title,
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


def _have(facts: _Facts, name: str) -> str:
    """How much of a pantry item there is, in words, if the pantry says."""
    from app.modules.shop import packages

    item = packages.find(name)
    amount = facts.short.on_hand.get(item.name) if item else None
    return packages.show(item, amount) if item and amount else ""


def _prefix(facts: _Facts) -> str:
    """The start of every request, the same each time so it can be cached."""
    priorities = "\n".join(
        f"{n}. {_label(p)}" + (f": {GUIDES[p]}" if p in GUIDES else "")
        for n, p in enumerate(facts.req.priorities, 1)
    )
    fridge = ", ".join(
        name + (f" ({_have(facts, name)})" if _have(facts, name) else "")
        for name in facts.short.fridge
    )
    return (
        "You are helping plan a household's meals from their own recipes.\n\n"
        f"Their priorities, most important first:\n{priorities}\n\n"
        + (f"Perishables in their pantry now: {fridge}.\n\n" if fridge else "")
        + "The facts below were worked out from the recipes. Trust them and "
        "don't assume facts that aren't listed.\n\n"
        + facts.text()
        + "\n\n" + _rules(facts.req.leftovers)
    )


# --- running it ---


class _Job:
    def __init__(self, user_id: str, debate: MealDebate, facts: _Facts) -> None:
        self.user_id = user_id
        self.debate = debate
        self.facts = facts  # kept for revisions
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


def _situation(bench: _Bench) -> str:
    """The plan as it stands, for the agent: meals, the ones the person is
    making, rule problems, scores, and the next-best change per priority."""
    facts = bench.facts
    card = bench.score()
    scores = "\n".join(
        f"- {p.rank}. {p.label} (counts x{p.weight}): "
        + (f"{p.score}/100, {p.detail}" if p.score is not None else f"not scored, {p.detail}")
        for p in card.priorities
    )
    nearby = []
    if not bench.problems:
        for pid in facts.req.priorities:
            for w in meal_plan.best_swaps(pid, bench.plan, facts.short, facts.req.priorities,
                                          limit=2, fixed=set(facts.fixed)):
                nearby.append(
                    f"- {facts.day_label(w.day)} {w.meal}: {facts.short_id(w.recipe_id)} "
                    f"{w.title} for {w.replaces}: {_label(pid)} +{w.gain}, total "
                    + (f"{w.total_change:+.1f}" if w.total_change is not None else "?")
                )
    problems = "\n".join(f"- {x}" for x in bench.problems)
    left = "\n".join(
        f"- {b.item}: needs {b.need}"
        + (f", have {b.have}" if b.have else "")
        + (f", buy {b.buy}" if b.buy else "")
        + f", {b.left} left over"
        for b in meal_plan.shopping(bench.plan, facts.short)
        if b.perishable and b.left_share >= 0.1
    )
    kept ="\n".join(
        f"- {facts.day_label(d)} {m}: {facts.short_id(r)} {facts.ids[facts.short_id(r)].title}"
        for (d, m), r in sorted(facts.fixed.items()) if r in facts.sid
    )
    return (
        f"{_plan_text(bench.plan, facts)}\n\n"
        + (f"The person is already making these, so they stay as they are "
           f"(plan the rest around them):\n{kept}\n\n" if kept else "")
        + (f"It breaks these rules; fix them first:\n{problems}\n\n" if bench.problems else
           f"Its scores (total {card.total}):\n{scores}\n\n")
        + (f"Perishables this plan leaves over after buying whole packages "
           f"(people often can't use a whole package in one meal):\n{left}\n\n"
           if left and not bench.problems else "")
        + ("Changes that would raise one priority (each lowers the total or "
           "barely moves it):\n" + "\n".join(nearby) + "\n\n" if nearby else "")
    )


_HOW = (
    "Change the plan by calling set_plan with the whole revised plan; every "
    "change shows what it costs or gains in the scores. Use recipe_details "
    "when you need a recipe's facts (time, ingredients, servings), and "
    "find_swaps for more options on a priority."
)


def _review_task(bench: _Bench, request: str = "") -> str:
    """The agent's job on a new plan: do what the person asked, if anything,
    and review the app's plan for what the scores can't see."""
    asked = (
        f"The person asked, in their own words: \"{request}\"\n"
        "Do what they ask wherever the rules allow, even if it lowers the "
        "scores: their words come before the priorities. If something can't "
        "be done, say why in your summary.\n\n"
        if request else ""
    )
    return (
        "You are the planner. The app has already found the plan that scores "
        "best on the person's priorities (total weighted 3, 3, 2, 1):\n"
        + _situation(bench)
        + asked
        + "Then review the plan for what the scores can't see, as a real "
        "week of meals: does each recipe suit its meal (no soup for "
        "breakfast)? Is the same main ingredient or cuisine served too often "
        "in a row? Is a perishable package (cream, herbs, a big pack of "
        "chicken) bought for one meal and mostly wasted, where another "
        "recipe could finish it? Would a dish make poor leftovers, or could a big batch "
        "feed a later meal (only if leftovers are allowed)? Is a long recipe "
        "on a day that's likely busy?\n\n"
        + _HOW + " Apart from the person's request, change the plan only where "
        "it's clearly better for them: a score loss needs a good reason, and "
        "keeping the plan as it is is fine. Then call finish with a 2-3 "
        "sentence summary that says what you changed and why (or why the plan "
        f"is good as it is), and the main trade-offs. You have at most {MAX_TURNS} "
        "replies."
    )


def _revise_task(bench: _Bench, message: str, chat: list[ChatTurn]) -> str:
    """The agent's job when the person sends the plan back with a change."""
    earlier = "\n".join(
        f"- {'The person' if t.role == 'person' else 'You'}: {t.text}" for t in chat
    )
    return (
        "You are the planner. You and the app made this plan for the person:\n"
        + _situation(bench)
        + (f"Earlier in this conversation:\n{earlier}\n\n" if earlier else "")
        + f"The person now asks: \"{message}\"\n\n"
        "Change the plan to do what they ask wherever the rules allow, even "
        "if it lowers the scores, and change as little else as you can. "
        + _HOW + " If it can't be done, or the request is unclear, leave the "
        "plan as it is and say why. Then call finish with a 1-2 sentence "
        "summary of what you changed (and the main trade-offs, if any). You "
        f"have at most {MAX_TURNS} replies."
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
        problems = result.get("problems") or []
        if problems:
            return f"Changed the plan, but it has {len(problems)} problem" + (
                "s" if len(problems) != 1 else "") + " to fix: " + " ".join(problems)
        total = (result.get("score") or {}).get("total")
        change = result.get("total_change")
        if total is None:
            return "Changed the plan."
        return f"Changed the plan (score {total}" + (
            f", {change:+.1f}" if change is not None else "") + ")"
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
        return ("Finished: " + args.get("summary", "").strip()) if result.get("finished") else (
            "Tried to finish, but the plan has problems.")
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


def _run(job: _Job, facts: _Facts, request: str) -> None:
    """A new plan: code optimizes, then the agent reviews it (and does
    what the person asked, if anything)."""
    bench = _Bench(facts)
    steps: list[AgentStep] = []
    try:
        if not facts.slots or not any(facts.short.candidates.values()):
            raise ValueError("There are no recipes to plan with. Check the shortlist's notes.")
        if "calendar" in facts.req.priorities:
            _update(job, stage="Reading your calendar…")
            _calendar(job.user_id, facts)
        _update(job, stage="Finding the plan that scores best…")
        bench.start(meal_plan.optimize(facts.slots, facts.short, facts.req.priorities,
                                       fixed=facts.fixed))
        steps.append(AgentStep(
            tool="optimize",
            text="The app found the plan that scores best"
            + (f" (score {bench.total})." if bench.total is not None else "."),
        ))
        if request:
            steps.append(AgentStep(tool="request", text=f"You asked: {request}"))
        _update(job, steps=list(steps), score=bench.valid_score(), draft_score=bench.draft,
                stage="The planner is reviewing the plan…")
        _agent(job, bench, steps, _review_task(bench, request), draft=bench.draft)
    except Exception as exc:
        _failed(job, facts, steps, exc, keep_plan=False)


def _revise(job: _Job, message: str) -> None:
    """The person sent the finished plan back with a change to make."""
    facts = job.facts
    facts.notes = list(facts.short.notes)
    with _lock:
        current = job.debate
    steps = [*current.steps, AgentStep(tool="request", text=f"You asked: {message}")]
    bench = _Bench(facts)
    try:
        bench.start(current.plan)
        _update(job, steps=list(steps), stage="The planner is changing the plan…")
        _agent(job, bench, steps, _revise_task(bench, message, current.chat[:-1]),
               draft=current.draft_score)
    except Exception as exc:
        _failed(job, facts, steps, exc, keep_plan=True)


def _failed(job: _Job, facts: _Facts, steps: list[AgentStep], exc: Exception, *,
            keep_plan: bool) -> None:
    logger.warning("meal plan failed", exc_info=True)
    message = str(exc) if isinstance(exc, ValueError) else "Planning stopped unexpectedly."
    if isinstance(exc, TimeoutError):
        message = "The planner took too long. Try again."
    # A failed change keeps the plan the person already has.
    _update(job, status="done" if keep_plan else "failed", stage="", error=message,
            notes=facts.notes, steps=steps, cost=job.cost())


def _agent(job: _Job, bench: _Bench, steps: list[AgentStep], task: str, *,
           draft: PlanScore | None) -> None:
    """Run the planner agent on `task` until it finishes or runs out of
    steps, then save its plan. `draft` is the app's plan's score."""
    from langchain_core.messages import HumanMessage, ToolMessage

    facts = bench.facts
    model, name = _planner_model(job.user_id)
    # The facts are the same on every turn (and every revision): cached.
    first: dict[str, Any] = {"type": "text", "text": _prefix(facts)}
    if name:
        first["cache_control"] = {"type": "ephemeral"}
    messages: list[Any] = [HumanMessage(content=[first, {"type": "text", "text": task}])]
    started = time.monotonic()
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
        _update(job, steps=list(steps), cost=job.cost(), score=bench.valid_score())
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
    summary = bench.finished.summary.strip() if bench.finished else ""
    with _lock:
        chat = list(job.debate.chat)
    chat.append(ChatTurn(role="planner", text=summary or "I ran out of steps; this is my "
                         "last working plan."))
    _update(
        job, status="done", stage="", error=None, plan=batches(plan, facts), steps=steps,
        summary=summary,
        trade_offs=[x.strip() for x in (bench.finished.trade_offs if bench.finished else [])
                    if x.strip()],
        draft_score=draft, score=meal_plan.score_plan(plan, facts.short, facts.req.priorities),
        packages=meal_plan.shopping(plan, facts.short),
        notes=notes, chat=chat, cost=job.cost(),
    )
