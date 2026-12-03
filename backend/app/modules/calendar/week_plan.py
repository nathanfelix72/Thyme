"""The Plan page's week strip: what each evening looks like on the calendar (Open / Some time / Busy / Eating
out) and the settings the page defaults from. Planning itself is the conversational planner (calendar/agent.py,
/api/calendar/chat); nothing here writes to the calendar.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.budget import planning
from app.modules.calendar import extras, google_client
from app.modules.calendar.availability import TimeWindow, weekly_availability
from app.modules.calendar.dinner_time import usual_dinner_time
from app.modules.settings.store import get_store

log = logging.getLogger("thyme.week_plan")

WINDOW_START = time(16, 0)  # the evening cooking window runs from here to the usual dinner time
BUFFER_MINUTES = 15
OPEN_MINUTES = 60  # at least this much free: "Open"
SOME_MINUTES = 20  # at least this much: "Some time"; less is "Busy"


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
            ignore_thyme=True,  # a planned dinner doesn't make its own evening "busy"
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


def confirmed_events(user_id: str, first: date, days: int, timezone_name: str) -> dict[date, list[dict[str, Any]]] | None:
    """The Thyme events on the calendar, by the night they're for (a prep step counts for the dinner it serves).
    None when the calendar is connected but couldn't be read: that is not the same as no meals."""
    token = get_store().get(user_id).google_refresh_token
    if not token:
        return {}
    zone = ZoneInfo(timezone_name)
    try:
        events = google_client.list_thyme_cooking_events(
            token, start=datetime.combine(first, time.min, tzinfo=zone),
            end=datetime.combine(first + timedelta(days=days), time.min, tzinfo=zone), include_prep=True)
        found: dict[date, list[dict[str, Any]]] = {}
        for event in events:
            served = event.get("serves_date")
            night = date.fromisoformat(served) if served else datetime.fromisoformat(event["start"]).astimezone(zone).date()
            keys = ("event_id", "title", "meal_name", "recipe_id", "event_type", "start", "end", "batch", "serves_date")
            found.setdefault(night, []).append({key: event.get(key) for key in keys})
        return found
    except Exception as exc:  # noqa: BLE001 - the week view works without them
        log.info("confirmed dinners not readable: %s", exc)
        return None


def week_overview(user_id: str, first: date, timezone_name: str) -> dict[str, Any]:
    ev = evenings(user_id, first, 7, timezone_name)
    today = datetime.now(ZoneInfo(timezone_name)).date()
    read = confirmed_events(user_id, first, 7, timezone_name)
    events = read or {}
    dinners = {night: found[0]["meal_name"] for night, found in events.items()}
    kept = {(e["date"], e["slot"]): e for e in extras.between(user_id, first, first + timedelta(days=6))}
    for (on, slot), item in kept.items():
        if slot == "dinner":
            dinners.setdefault(date.fromisoformat(on), item["title"])

    def off_calendar(d: date) -> dict[str, Any]:
        lunch, dinner = kept.get((d.isoformat(), "lunch")), kept.get((d.isoformat(), "dinner"))
        return {
            "lunch": {"date": lunch["date"], "meal_name": lunch["title"], "recipe_id": lunch.get("recipe_id")} if lunch else None,
            "kept_dinner": {"title": dinner["title"], "recipe_id": dinner.get("recipe_id"), "leftovers": dinner.get("leftovers", False)} if dinner else None,
        }

    days = []
    for i in range(7):
        d = first + timedelta(days=i)
        if d < today:
            days.append({"date": d.isoformat(), "label": "past", "free_minutes": None, "dinner": dinners.get(d), "events": events.get(d, []), **off_calendar(d)})
            continue
        free = sum(w.duration_minutes for w in ev.windows.get(d, [])) if ev else None
        days.append({
            "date": d.isoformat(), "label": day_label(free, bool(ev and d in ev.all_evening)),
            "free_minutes": free, "dinner": dinners.get(d), "events": events.get(d, []), **off_calendar(d), "longest_minutes": max((w.duration_minutes for w in ev.windows.get(d, [])), default=0) if ev else None,
        })
    settings = get_store().get(user_id)
    from app.modules.budget.store import get_budget_store

    return {
        "calendar_connected": ev is not None,
        "events_loaded": read is not None,
        "dinner_time": (ev.dinner if ev else usual_dinner_time(user_id)).strftime("%H:%M"),
        "days": days,
        "defaults": {
            "household": int(settings.default_servings or 4),
            "weekly_budget": planning.weekly_budget(get_budget_store().get(user_id)),
            "shopping_preference": settings.shopping_preference,
            "allergies": list(settings.allergies or []),
        },
    }
