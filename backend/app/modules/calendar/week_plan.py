"""The Plan page's calendar layer around the shop planner (Choose recipes).

Brynn's planner (shop/meal_plan.py + meal_debate.py, reached through /api/shop/plan/*) picks and revises the
week's meals. This module adds what the Plan page needs around it, without touching shop/:

  week_overview   what each evening looks like on the calendar (Open / Some time / Busy / Eating out), the
                  settings the prompt box defaults from, and whether an AI model is set up for planning
  review          for a plan the planner produced: the budget estimate and per-meal cost (budget/planning.py),
                  which dinners fit that night's free time, and the calendar events "Add to calendar" would
                  create: a cook event in the evening, or a prep reminder (slow cooker / pressure cooker /
                  make-ahead, from calendar/busy_days.py) when there is no time that night

Nothing here writes to the calendar: events are created by the existing /api/calendar/cooking-events.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.budget import planning
from app.modules.calendar import busy_days, google_client
from app.modules.calendar.availability import TimeWindow, choose_cooking_slot, weekly_availability
from app.modules.calendar.dinner_time import usual_dinner_time
from app.modules.recipes import prep_style
from app.modules.recipes.service import get_recipe
from app.modules.settings.store import get_store

log = logging.getLogger("thyme.week_plan")

WINDOW_START = time(16, 0)  # the evening cooking window runs from here to the usual dinner time
BUFFER_MINUTES = 15
OPEN_MINUTES = 60  # at least this much free: "Open"
SOME_MINUTES = 20  # at least this much: "Some time"; less is "Busy"
DEFAULT_COOK_MINUTES = 45  # when a recipe doesn't say how long it takes
DOUBLE_BATCH_AT = 1.5  # the planner's batches >= this is a bigger cook: priced as a double batch

AI_MESSAGE = "Planning needs an AI model. Set one up in AI settings."


# ---- the week --------------------------------------------------------------------------------------------


@dataclass
class Evenings:
    """Free cooking windows per local date, and which evenings an event covers completely."""

    windows: dict[date, list[TimeWindow]]
    all_evening: set[date]
    dinner: time


def evenings(user_id: str, first: date, days: int, timezone_name: str) -> Evenings | None:
    """None when Google Calendar isn't connected (or can't be read)."""
    settings = get_store().get(user_id)
    if not settings.google_refresh_token:
        return None
    dinner = usual_dinner_time(user_id)
    zone = ZoneInfo(timezone_name)
    buffer = timedelta(minutes=BUFFER_MINUTES)
    start = datetime.combine(first, WINDOW_START, tzinfo=zone).astimezone(timezone.utc) - buffer
    end = datetime.combine(first + timedelta(days=days - 1), dinner, tzinfo=zone).astimezone(timezone.utc) + buffer
    try:
        busy = google_client.list_busy_windows(
            settings.google_refresh_token, start=start, end=end,
            inactive_calendar_ids=settings.inactive_calendar_ids, include_primary=True,
        )
        free = weekly_availability(first, busy, timezone_name, WINDOW_START, dinner, days, BUFFER_MINUTES, 1)
    except Exception as exc:  # noqa: BLE001 - Google down / token revoked: plan without calendar info
        log.info("calendar not readable for the week plan: %s", exc)
        return None
    now = datetime.now(timezone.utc)
    windows: dict[date, list[TimeWindow]] = {}
    covered: set[date] = set()
    for day, found in free.items():
        clipped = [TimeWindow(max(w.start.astimezone(timezone.utc), now).astimezone(w.start.tzinfo), w.end)
                   for w in found if w.end.astimezone(timezone.utc) > now + timedelta(minutes=1)]
        windows[day] = clipped
        span_start = datetime.combine(day, WINDOW_START, tzinfo=zone)
        span_end = datetime.combine(day, dinner, tzinfo=zone)
        if any(b.start <= span_start and b.end >= span_end for b in busy):  # one event spans the whole evening
            covered.add(day)
    return Evenings(windows, covered, dinner)


def day_label(free_minutes: int | None, all_evening: bool) -> str:
    if all_evening:
        return "eating_out"
    if free_minutes is None:
        return "unknown"
    return "open" if free_minutes >= OPEN_MINUTES else "some" if free_minutes >= SOME_MINUTES else "busy"


def ai_ready(settings: Any, *, aws: bool) -> bool:
    provider = settings.provider_for("shop_agent")
    if provider == "anthropic":
        return bool(settings.anthropic_api_key)
    if provider == "openai":
        return bool(settings.openai_api_key)
    return not aws  # ollama runs on this computer; the AWS server has none


def ai_status(user_id: str) -> dict[str, Any]:
    """Whether the planner (the shop planner's agent) has a model to run on, for a clear message up front."""
    from app.modules.shared import config

    settings = get_store().get(user_id)
    ready = ai_ready(settings, aws=config.THYME_ENV == "aws")
    return {"ready": ready, "provider": settings.provider_for("shop_agent"), "message": None if ready else AI_MESSAGE}


def week_overview(user_id: str, first: date, timezone_name: str) -> dict[str, Any]:
    ev = evenings(user_id, first, 7, timezone_name)
    today = datetime.now(ZoneInfo(timezone_name)).date()
    days = []
    for i in range(7):
        d = first + timedelta(days=i)
        if d < today:
            days.append({"date": d.isoformat(), "label": "past", "free_minutes": None})
            continue
        free = sum(w.duration_minutes for w in ev.windows.get(d, [])) if ev else None
        days.append({
            "date": d.isoformat(), "label": day_label(free, bool(ev and d in ev.all_evening)),
            "free_minutes": free, "longest_minutes": max((w.duration_minutes for w in ev.windows.get(d, [])), default=0) if ev else None,
        })
    settings = get_store().get(user_id)
    from app.modules.budget.store import get_budget_store

    return {
        "calendar_connected": ev is not None,
        "dinner_time": (ev.dinner if ev else usual_dinner_time(user_id)).strftime("%H:%M"),
        "days": days,
        "defaults": {
            "household": int(settings.default_servings or 4),
            "weekly_budget": planning.weekly_budget(get_budget_store().get(user_id)),
            "shopping_preference": settings.shopping_preference,
            "allergies": list(settings.allergies or []),
        },
        "ai": ai_status(user_id),
    }


# ---- reviewing a plan --------------------------------------------------------------------------------------


def _is_dinner_event(meal: dict[str, Any]) -> bool:
    return meal["meal"] == "dinner" and not meal.get("leftovers_from_day")


def review(
    user_id: str, *, first: date, timezone_name: str, servings: int, budget: float | None, meals: list[dict[str, Any]],
) -> dict[str, Any]:
    """Cost, fit and proposed calendar events for the planner's meals ({day, meal, recipe_id, batches, leftovers_from_day})."""
    recipes = {m["recipe_id"]: get_recipe(user_id, m["recipe_id"]) for m in meals}
    dates = {m["day"]: first + timedelta(days=m["day"] - 1) for m in meals}

    # ---- budget (my estimator; the household is this plan's servings)
    cost_meals = []
    for m in meals:
        recipe = recipes[m["recipe_id"]]
        item: dict[str, Any] = {"recipe_id": m["recipe_id"], "date": dates[m["day"]].isoformat(), "meal_name": recipe.title if recipe else m.get("title", "")}
        if m.get("leftovers_from_day"):
            item["leftovers_of"] = m["recipe_id"]
        elif float(m.get("batches") or 1) >= DOUBLE_BATCH_AT:
            item["batch"] = "double"
        cost_meals.append(item)
    session, reason = planning.open_session(user_id)
    if session is not None:
        session.household = servings
        summary = planning.estimate_plan_cost(user_id, cost_meals, cap=budget, session=session)
    else:
        summary = planning.unavailable(reason or planning.REASON_LOOKUP_FAILED, cap=budget)
    rows = summary.get("meals", []) if summary.get("status") == "ok" else []

    # ---- fit + events
    ev = evenings(user_id, first, max(7, max((m["day"] for m in meals), default=1)), timezone_name)
    zone = ZoneInfo(timezone_name)
    out_meals: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    misfits: list[dict[str, Any]] = []
    ctx = None
    taken: set[date] = set()
    if ev is not None:
        from app.modules.calendar.meal_planner import scheduled_meals_by_date
        from app.modules.calendar.schemas import AvailabilityRequest

        try:
            taken = {date.fromisoformat(d) for d in scheduled_meals_by_date(user_id, AvailabilityRequest(
                start_date=first, timezone_name=timezone_name, days=max(7, max(m["day"] for m in meals)), meal_time=ev.dinner))}
        except Exception:  # noqa: BLE001
            taken = set()

    for index, m in enumerate(sorted(meals, key=lambda x: (x["day"], ["breakfast", "lunch", "dinner"].index(x["meal"])))):
        recipe = recipes[m["recipe_id"]]
        day = dates[m["day"]]
        info = prep_style.effective(recipe) if recipe else None
        minutes = recipe.total_time_minutes if recipe and recipe.total_time_minutes else None
        windows = ev.windows.get(day, []) if ev else None
        longest = max((w.duration_minutes for w in windows), default=0) if windows is not None else None
        leftovers = bool(m.get("leftovers_from_day"))
        fits = None
        if _is_dinner_event(m) and windows is not None:
            fits = (minutes or DEFAULT_COOK_MINUTES) <= (longest or 0)
        cost_row = next((r for r in rows if r.get("date") == day.isoformat() and r.get("recipe_id") == m["recipe_id"]), None)
        out_meals.append({
            "day": m["day"], "meal": m["meal"], "date": day.isoformat(), "recipe_id": m["recipe_id"],
            "title": recipe.title if recipe else m.get("title", ""), "leftovers": leftovers,
            "cost": cost_row["cost"] if cost_row else None, "marginal_cost": cost_row["marginal_cost"] if cost_row else None,
            "minutes": minutes, "hands_on_minutes": info.hands_on_minutes if info else None,
            "prep_styles": info.prep_styles if info else [], "free_minutes": longest, "fits": fits,
        })
        if not _is_dinner_event(m) or recipe is None or ev is None:
            continue
        title = recipe.title
        if day in taken:
            skipped.append({"date": day.isoformat(), "title": title, "reason": "That day already has a Thyme meal on your calendar."})
            continue
        if fits:
            slot = choose_cooking_slot(windows or [], minutes or DEFAULT_COOK_MINUTES)
            event = busy_days._event("cook", None, title, recipe.recipe_id, slot, zone, day)  # noqa: SLF001 - same event shape the busy-day flow posts
            events.append(event)
            if ctx is not None:
                ctx.meals.append({"date": day.isoformat(), "status": "proposed", "start": event["start"], "end": event["end"]})
            continue
        # No time that night: a prep reminder for a recipe that can cook itself or be made ahead.
        if ctx is None:
            ctx = busy_days.Context(user_id, zone, [], ev.dinner, BUFFER_MINUTES, plan_prefs={}, cooking_start=WINDOW_START, household=servings)
            ctx.load_windows([first + timedelta(days=i) for i in range(max(7, max(x["day"] for x in meals)))])
            for e in events:  # keep prep steps from landing on top of cooking already placed
                ctx.meals.append({"date": e["date"], "status": "proposed", "start": e["start"], "end": e["end"]})
        cand = busy_days.Candidate(recipe, "me", None, info)
        option = None
        for kind in (busy_days.SLOW_COOKER, busy_days.PRESSURE_COOKER):
            if kind in info.prep_styles:
                option = busy_days._prep_option(ctx, day, cand, kind)  # noqa: SLF001
                if option:
                    break
        if option is None and busy_days.MAKE_AHEAD in info.prep_styles:
            option = busy_days._make_ahead_option(ctx, day, cand)  # noqa: SLF001
        if option:
            events.extend(option["events"])
            ctx.meals.append({"date": day.isoformat(), "status": "busy_day", "events": option["events"]})
            out_meals[-1]["prep_reminder"] = True
        else:
            needs = minutes or DEFAULT_COOK_MINUTES
            skipped.append({"date": day.isoformat(), "title": title, "reason": f"No time to cook it that night ({needs} min needed, {longest or 0} free)."})
            misfits.append({"day": m["day"], "date": day.isoformat(), "title": title, "minutes": needs, "free_minutes": longest or 0})

    return {
        "budget": summary, "meals": out_meals, "events": events, "skipped": skipped, "misfits": misfits,
        "calendar_connected": ev is not None,
    }
