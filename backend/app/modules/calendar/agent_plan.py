"""The Plan page's planner: the LangGraph planner agent (shop/meal_debate.py)
behind the page's chat endpoint (/api/calendar/chat).

The page sends its settings (the days, household, budget, Customize's
choices) and the person's words; the agent plans the dinners; this module
turns its plan into the page's plan, the same shape the old planner made, so
cooking events, leftovers nights, the budget card and "Add to calendar" work
as before. A change ("Swap Tuesday", "Make it cheaper", anything typed) goes
back to the same agent conversation, found by the plan's debate_id.
"""

from __future__ import annotations

import logging
import time as clock
from datetime import date, timedelta
from typing import Any

from app.modules.calendar.schemas import AvailabilityRequest, PlanSettings

log = logging.getLogger(__name__)

WAIT_SECONDS = 300.0  # how long the page's request waits for the agent
POLL_SECONDS = 0.5
REQUEST_CHARS = 500  # MealPlanRequest.request's limit

# The page's "Aim for" chips -> the agent's goals (calendar is always on).
AIM_GOALS = {"budget": "cost_per_serving"}  # a goal code counts; the rest are wishes the agent handles
AIM_WORDS = {"variety": "Lots of variety.", "favorites": "Make some of my favorites.",
             "quick": "Quick meals."}
BUSY_WORDS = {
    "slow_make_ahead": "On busy nights, I'd like slow-cooker or make-ahead meals.",
    "leftovers": "On busy nights, I'd like leftovers.",
    "quick": "On busy nights, I'd like quick recipes.",
}


class PlanFailed(RuntimeError):
    """The agent couldn't plan. The message is safe to show."""


def handle(user_id: str, message: str, timezone_name: str, current: dict[str, Any] | None,
           settings: PlanSettings) -> dict[str, Any]:
    """A plan for the page: a new one, or `current` changed as `message` asks."""
    from app.modules.shop import meal_debate

    debate_id = (current or {}).get("debate_id")
    revising = bool(debate_id) and meal_debate.get(user_id, debate_id) is not None
    req = request_for(user_id, settings, message if not current else "", timezone_name)
    try:
        if revising:
            found = meal_debate.revise(user_id, debate_id, message)
        else:
            if current:  # the agent's conversation is gone (a restart): plan again, with the change
                req = req.model_copy(update={"request": _clip(message)})
            found = _start(user_id, req, message if not current else req.request)
    except meal_debate.AlreadyPlanning as exc:
        raise PlanFailed(str(exc)) from exc
    if found is None:
        raise PlanFailed("That plan is gone. Start over to plan again.")
    done = _wait(user_id, found.debate_id)
    if done.status != "done":
        raise PlanFailed(done.error or "The planner couldn't finish. Try again.")
    plan = page_plan(user_id, done, req, settings, timezone_name)
    words = " ".join([done.summary.strip(), *(t.strip() for t in done.trade_offs)]).strip()
    return {
        "message": words or "Here's your plan.",
        "action": "generate_plan",
        "decision": {"action": "edit_plan" if current else "generate_plan"},
        "data": plan,
        "requires_confirmation": plan["requires_confirmation"],
        "calendar_events_created": 0,
        "pantry_updates": [],
    }


def request_for(user_id: str, settings: PlanSettings, words: str, timezone_name: str):
    """The page's settings as the agent's request: one dinner a day (day 1 =
    the first date), and Customize's choices in plain words for the agent."""
    from app.modules.settings.store import get_store
    from app.modules.shop.schemas import PLAN_PRIORITIES, FixedMeal, MealPlanRequest, PlanSlot

    dates = sorted(set(settings.dates))
    first = dates[0]
    slots = [PlanSlot(day=(d - first).days + 1, meal="dinner") for d in dates]
    goals = [AIM_GOALS[a] for a in (settings.aims or []) if a in AIM_GOALS]
    priorities = list(dict.fromkeys([*goals, *PLAN_PRIORITIES]))[:4]
    said = [words.strip()]
    if settings.no_time:
        said.append("I have no time to cook this week: plan leftovers and the quickest meals.")
    if settings.busy_style in BUSY_WORDS:
        said.append(BUSY_WORDS[settings.busy_style])
    if not settings.leftovers:
        said.append("No leftovers this week.")
    said += [AIM_WORDS[a] for a in (settings.aims or []) if a in AIM_WORDS]
    if settings.aims and "saved" in settings.aims:
        said.append("Include a recipe I saved recently.")
    servings = settings.servings or get_store().get(user_id).default_servings or 2
    return MealPlanRequest(
        slots=slots, servings=servings, max_minutes=settings.max_minutes, priorities=priorities,
        start_date=first, timezone=timezone_name,
        fixed=[FixedMeal(day=(f.date - first).days + 1, meal="dinner", recipe_id=f.recipe_id)
               for f in settings.fixed if f.date in dates],
        request=_clip(" ".join(s for s in said if s)),
        budget=settings.budget, strict_budget=settings.strict_budget,
    )


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= REQUEST_CHARS else text[: REQUEST_CHARS - 1].rstrip() + "…"


def _start(user_id: str, req, words: str):
    from app.modules.shop import meal_debate, meal_plan
    from app.modules.shop import router as shop_router

    from fastapi import HTTPException

    try:
        short, recipes = shop_router._shortlist(user_id, req)
    except HTTPException as exc:
        raise PlanFailed(str(exc.detail)) from exc
    short = meal_plan.remember(user_id, req, short)
    return meal_debate.start(user_id, req, short, recipes, words)


def _wait(user_id: str, debate_id: str):
    from app.modules.shop import meal_debate

    stop = clock.monotonic() + WAIT_SECONDS
    while True:
        found = meal_debate.get(user_id, debate_id)
        if found is None:
            raise PlanFailed("That plan is gone. Start over to plan again.")
        if found.status != "running":
            return found
        if clock.monotonic() > stop:
            raise PlanFailed("The planner is taking too long. Try again in a minute.")
        clock.sleep(POLL_SECONDS)


# --- the agent's plan as the page's plan ---


def page_plan(user_id: str, debate, req, settings: PlanSettings, timezone_name: str) -> dict[str, Any]:
    """The agent's dinners on the person's evenings: cooking times from the
    calendar, leftovers and skipped nights as the page shows them, then the
    page's usual bookkeeping (busy_days.finalize) and price (budget attach)."""
    from app.modules.budget import planning as budget_planning
    from app.modules.calendar import busy_days, preferences
    from app.modules.calendar.dinner_time import usual_dinner_time

    first = req.start_date
    dates = sorted(set(settings.dates))
    meal_time = usual_dinner_time(user_id)
    days = _evenings(user_id, first, dates, meal_time, timezone_name)
    planned = {first + timedelta(days=p.day - 1): p for p in debate.plan if p.meal == "dinner"}
    skipped = _skipped(debate, first)
    meals: list[dict[str, Any]] = []
    by_date: dict[str, dict[str, Any]] = {}
    for on in dates:
        day = days[on]
        p = planned.get(on)
        if p is None:
            meals.append(_skip(day, skipped.get(on.isoformat(), "Nothing planned for this night.")))
            continue
        if p.leftovers_from_day is not None:
            source = first + timedelta(days=p.leftovers_from_day - 1)
            meal = {**_base(day), "status": "busy_day", "busy_day": True, "plan_mode": busy_days.LEFTOVERS,
                    "busy_selected": busy_days.LEFTOVERS, "busy_options": [], "events": [],
                    "recipe_id": p.recipe_id, "meal_name": p.title, "leftovers_of": p.recipe_id,
                    "leftovers_from": source.isoformat()}
        else:
            meal = preferences.fixed_meal(user_id, day, p.recipe_id, meal_time, timezone_name)
            meal.pop("fixed", None)  # the person didn't choose it; the planner did
        if p.why:
            meal["why"] = p.why
        meals.append(meal)
        by_date[on.isoformat()] = meal
    # The cooked meal feeding leftovers is made big enough.
    for meal in meals:
        source = by_date.get(meal.get("leftovers_from") or "")
        if source is not None and source.get("status") == "proposed":
            source.update(batch="double", leftovers_for=meal["date"])
    proposed = [m for m in meals if m.get("status") == "proposed"]
    plan: dict[str, Any] = {
        "timezone": timezone_name, "start_date": first.isoformat(),
        "requested_days": (dates[-1] - first).days + 1, "buffer_minutes": 15,
        "planned_meals": len(proposed), "already_scheduled_days": 0, "unavailable_days": 0,
        "unmatched_days": sum(m.get("status") == "no_matching_recipe" for m in meals),
        "total_cooking_minutes": sum(m.get("duration_minutes") or 0 for m in proposed),
        "requires_confirmation": bool(proposed), "calendar_events_created": 0, "meals": meals,
        "busy_days": 0, "servings": req.servings, "planner": "agent", "debate_id": debate.debate_id,
        "summary": debate.summary, "trade_offs": list(debate.trade_offs),
        "planning_preferences": {"query": "", "include_ingredients": [], "exclude_ingredients": [],
                                 "max_time_minutes": settings.max_minutes,
                                 "cooking_start": _cook_from().isoformat(), "meal_time": meal_time.isoformat()},
    }
    if req.budget:
        plan["budget_cap"] = req.budget
    plan = busy_days.finalize(plan, user_id)
    # Priced only when money mattered (a budget, or the planner priced it):
    # Kroger lookups are slow, and a plain plan doesn't need them.
    return budget_planning.attach(plan, user_id) if req.budget or debate.budget else plan


def _skipped(debate, first: date) -> dict[str, str]:
    """Nights the planner left out (eating out, away), by date: why."""
    return {(first + timedelta(days=s["day"] - 1)).isoformat(): f"Not planned: {s['reason']}."
            for s in debate.skipped if s.get("meal") == "dinner"}


def _base(day: dict[str, Any]) -> dict[str, Any]:
    return {"date": day["date"], "day": day["day"]}


def _skip(day: dict[str, Any], note: str) -> dict[str, Any]:
    from app.modules.calendar import busy_days

    return {**_base(day), "status": "busy_day", "busy_day": True, "plan_mode": busy_days.SKIP,
            "busy_selected": busy_days.SKIP, "busy_options": [], "events": [], "busy_note": note}


def _cook_from():
    from app.modules.calendar.week_plan import WINDOW_START

    return WINDOW_START


def _evenings(user_id: str, first: date, dates: list[date], meal_time, timezone_name: str) -> dict[date, dict[str, Any]]:
    """Each evening's free cooking windows (Google Calendar), by date. Without
    the calendar, an evening with no windows: the meal is set for dinner time."""
    from app.modules.calendar.agent_tools import get_cooking_availability

    out = {on: {"date": on.isoformat(), "day": on.strftime("%A"), "available_windows": [],
                "longest_available_minutes": 0} for on in dates}
    try:
        found = get_cooking_availability(user_id, AvailabilityRequest(
            start_date=first, timezone_name=timezone_name, cooking_start=_cook_from(),
            meal_time=meal_time, flexible=True, days=(dates[-1] - first).days + 1))
    except Exception:  # noqa: BLE001 - no calendar: meals go at dinner time
        log.info("no calendar for the plan's cooking times", exc_info=True)
        return out
    for day in found.get("availability", []):
        on = date.fromisoformat(day["date"])
        if on in out:
            out[on] = day
    return out
