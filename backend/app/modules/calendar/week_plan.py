"""The Plan page's week strip: what each evening looks like on the calendar (Open / Some time / Busy, or Eating
out when an event or the person says it's a meal out) and the settings the page defaults from. Planning itself is the conversational planner (calendar/agent.py,
/api/calendar/chat); nothing here writes to the calendar.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.budget import planning
from app.modules.calendar import eating_out, extras, google_client
from app.modules.calendar.agent_tools import EARLY, LATE, LATEST
from app.modules.calendar.availability import TimeWindow, find_free_windows, weekly_availability
from app.modules.calendar.dinner_time import usual_dinner_time
from app.modules.settings.store import get_store

log = logging.getLogger("thyme.week_plan")

WINDOW_START = time(16, 0)  # the evening cooking window runs from here to the usual dinner time
BUFFER_MINUTES = 15
OPEN_MINUTES = 60  # at least this much free: "Open"
SOME_MINUTES = 20  # at least this much: "Some time"; less is "Busy"
# An event inside this stretch around dinner time overlaps dinner: the evening reads "Busy", with its times.
BEFORE_DINNER, AFTER_DINNER = timedelta(minutes=30), timedelta(minutes=30)
MEAL_OUT_BEFORE, MEAL_OUT_AFTER = timedelta(minutes=60), timedelta(minutes=90)  # where a meal out counts


# ---- the week --------------------------------------------------------------------------------------------


@dataclass
class Evenings:
    """Per local date: free cooking time before dinner, the busy times around dinner, and a meal-out event's title."""

    windows: dict[date, list[TimeWindow]]
    busy: dict[date, list[tuple[datetime, datetime]]]
    meals_out: dict[date, str]
    dinner: time
    room: dict[date, bool]  # a gap of half an hour or more somewhere near dinner, before or after


def _merged(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    out: list[tuple[datetime, datetime]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def evenings(user_id: str, first: date, days: int, timezone_name: str) -> Evenings | None:
    """None when Google Calendar isn't connected (or can't be read)."""
    settings = get_store().get(user_id)
    if not settings.google_refresh_token:
        return None
    dinner = usual_dinner_time(user_id)
    zone = ZoneInfo(timezone_name)
    last = first + timedelta(days=days - 1)
    start = datetime.combine(first, time(12, 0), tzinfo=zone)  # wide enough to give busy times their real ends
    end = datetime.combine(last, time(23, 0), tzinfo=zone)
    try:
        busy = google_client.list_busy_windows(
            settings.google_refresh_token, start=start.astimezone(timezone.utc), end=end.astimezone(timezone.utc),
            inactive_calendar_ids=settings.inactive_calendar_ids, include_primary=True,
            ignore_thyme=True,  # a planned dinner doesn't make its own evening "busy"
        )
        free = weekly_availability(first, busy, timezone_name, WINDOW_START, dinner, days, BUFFER_MINUTES, 1)
    except Exception as exc:  # noqa: BLE001 - Google down / token revoked: plan without calendar info
        log.info("calendar not readable for the week plan: %s", exc)
        return None
    now = datetime.now(timezone.utc)
    windows: dict[date, list[TimeWindow]] = {}
    around: dict[date, list[tuple[datetime, datetime]]] = {}
    room: dict[date, bool] = {}
    for day, found in free.items():
        windows[day] = [TimeWindow(max(w.start.astimezone(timezone.utc), now).astimezone(w.start.tzinfo), w.end)
                        for w in found if w.end.astimezone(timezone.utc) > now + timedelta(minutes=1)]
        at = datetime.combine(day, dinner, tzinfo=zone)
        spans = _merged([(b.start.astimezone(zone), b.end.astimezone(zone)) for b in busy if b.start.astimezone(zone).date() == day])
        around[day] = [(a, b) for a, b in spans if a < at + AFTER_DINNER and b > at - BEFORE_DINNER]
        near = TimeWindow(at - EARLY, min(at + LATE, datetime.combine(day, LATEST, tzinfo=zone)))
        room[day] = bool(find_free_windows(near, busy, BUFFER_MINUTES, 30))
    return Evenings(windows, around, _meals_out(settings, first, days, zone, dinner, busy), dinner, room)


def _meals_out(settings, first: date, days: int, zone: ZoneInfo, dinner: time, busy: list[TimeWindow]) -> dict[date, str]:
    """Titles are only read when something sits around some evening's dinner."""
    def stretch(day: date) -> tuple[datetime, datetime]:
        at = datetime.combine(day, dinner, tzinfo=zone)
        return at - MEAL_OUT_BEFORE, at + MEAL_OUT_AFTER

    dates = [first + timedelta(days=i) for i in range(days)]
    taken = [d for d in dates if any(b.start < stretch(d)[1] and b.end > stretch(d)[0] for b in busy)]
    if not taken:
        return {}
    try:
        events = google_client.list_event_titles(
            settings.google_refresh_token, start=stretch(taken[0])[0], end=stretch(taken[-1])[1],
            inactive_calendar_ids=settings.inactive_calendar_ids)
    except Exception as exc:  # noqa: BLE001 - without titles the evening is just busy
        log.info("event titles not readable: %s", exc)
        return {}
    found: dict[date, str] = {}
    for title, when in events:
        for d in taken:
            if when.start < stretch(d)[1] and when.end > stretch(d)[0] and eating_out.is_meal_out(title):
                found.setdefault(d, title)
    return found


def day_label(free_minutes: int | None, out: bool = False, over_dinner: bool = False) -> str:
    if out:
        return "eating_out"
    if free_minutes is None:
        return "unknown"
    if over_dinner:
        return "busy"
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
    # Free time and the meals already planned are separate reads of the
    # calendar: ask for both at once.
    with ThreadPoolExecutor(max_workers=2) as pool:
        asked_evenings = pool.submit(evenings, user_id, first, 7, timezone_name)
        asked_events = pool.submit(confirmed_events, user_id, first, 7, timezone_name)
        ev, read = asked_evenings.result(), asked_events.result()
    today = datetime.now(ZoneInfo(timezone_name)).date()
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

    marked = eating_out.marks(user_id)
    days = []
    for i in range(7):
        d = first + timedelta(days=i)
        if d < today:
            days.append({"date": d.isoformat(), "label": "past", "free_minutes": None, "dinner": dinners.get(d), "events": events.get(d, []), **off_calendar(d)})
            continue
        free = sum(w.duration_minutes for w in ev.windows.get(d, [])) if ev else None
        mine = marked.get(d.isoformat())
        title = ev.meals_out.get(d) if ev else None
        out = mine if mine is not None else title is not None
        days.append({
            "date": d.isoformat(), "label": day_label(free, out, bool(ev and ev.busy.get(d))),
            "free_minutes": free, "dinner": dinners.get(d), "events": events.get(d, []), **off_calendar(d),
            "longest_minutes": max((w.duration_minutes for w in ev.windows.get(d, [])), default=0) if ev else None,
            "room_near_dinner": ev.room.get(d) if ev else None,
            "busy_times": [{"start": a.isoformat(), "end": b.isoformat()} for a, b in ev.busy.get(d, [])] if ev else [],
            "eating_out": ({"by": "you" if mine else "calendar", "title": None if mine else title} if out else None),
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
