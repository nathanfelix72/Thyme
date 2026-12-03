"""The Budget page's weekly view: the Thyme meals confirmed to the calendar for a
week, what they cost, and the combined grocery list.

Events created by Thyme carry the recipe id in a private extended property
(thyme_recipe_id). Older events don't, so they're matched to a recipe by meal name:
exact title first, then a normalized title; the user's own copy wins over the shared one.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.budget import planning
from app.modules.recipes.shared_library import SHARED_USER_ID
from app.modules.recipes.store import get_recipe_store
from app.modules.settings.store import get_store  # read-only use

log = logging.getLogger("thyme.budget")


def normalize_title(value: str) -> str:
    text = re.sub(r"^\s*cook:\s*", "", value or "", flags=re.I).casefold()
    text = re.sub(r"['\u2019`]", "", text)  # "Mom's" and "Moms" are the same title
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text)).strip()


def match_recipe_by_title(user_id: str, meal_name: str) -> str | None:
    """Recipe id for an event with no stored recipe: exact title, then normalized;
    your own copy before the shared library's. None when nothing matches."""
    store = get_recipe_store()
    mine = list(store.list_for_user(user_id))
    shared = list(store.list_for_user(SHARED_USER_ID))
    wanted = (meal_name or "").strip()
    for pool in (mine, shared):
        for recipe in pool:
            if recipe.title.strip() == wanted:
                return recipe.recipe_id
    key = normalize_title(wanted)
    if not key:
        return None
    for pool in (mine, shared):
        for recipe in pool:
            if normalize_title(recipe.title) == key:
                return recipe.recipe_id
    return None


def week_summary(user_id: str, start: date | None, timezone_name: str) -> dict[str, Any]:
    from app.modules.calendar import google_client

    week_start, week_end = google_client.week_bounds(start)
    base: dict[str, Any] = {
        "week_start": week_start.isoformat(),
        "week_end": (week_end - timedelta(days=1)).isoformat(),
        "calendar_connected": True,
        "events": [],
    }
    settings = get_store().get(user_id)
    if not settings.google_refresh_token:
        return {**base, "calendar_connected": False, "budget": planning.unavailable("no_calendar") | {"message": "Connect Google Calendar to see this week's meals."}}

    zone = ZoneInfo(timezone_name)
    begin = datetime.combine(week_start, time.min, tzinfo=zone)
    end = datetime.combine(week_end, time.min, tzinfo=zone)
    try:
        events = google_client.list_thyme_cooking_events(settings.google_refresh_token, start=begin, end=end, include_prep=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("could not read cooking events for the budget week", exc_info=True)
        return {**base, "calendar_connected": False, "budget": planning.unavailable("no_calendar") | {"message": f"Couldn't read your calendar: {exc}"}}

    meals: list[dict[str, Any]] = []
    for event in events:
        recipe_id = event.get("recipe_id")
        matched_by = "event" if recipe_id else None
        if not recipe_id:
            recipe_id = match_recipe_by_title(user_id, event["meal_name"])
            matched_by = "title" if recipe_id else None
        # A busy-day prep step (and a make-ahead's reheat) is part of the dinner it serves: one meal, on that date.
        day = event.get("serves_date") or datetime.fromisoformat(event["start"]).astimezone(zone).date().isoformat()
        key = (day, recipe_id or event["meal_name"].casefold())
        existing = next((m for m in meals if m["_key"] == key), None)
        if existing:
            existing["batch"] = existing.get("batch") or event.get("batch")
            continue
        meals.append({
            "_key": key,
            "date": day,
            "meal_name": event["meal_name"],
            "start": event["start"],
            "end": event["end"],
            "recipe_id": recipe_id,
            "matched_by": matched_by,
            "batch": event.get("batch"),
        })

    for meal in meals:
        meal.pop("_key", None)
    # Lunches and no-cook dinners Thyme kept (not calendar events) are part of the week's groceries too.
    from app.modules.calendar import extras

    for item in extras.between(user_id, week_start, week_end - timedelta(days=1)):
        if item.get("recipe_id"):
            meals.append({"date": item["date"], "meal_name": item["title"], "recipe_id": item["recipe_id"], "start": None, "end": None,
                          "matched_by": "event", "batch": None, "extra": item["slot"],
                          **({"leftovers_of": item["recipe_id"]} if item.get("leftovers") else {})})
    summary = planning.estimate_plan_cost(user_id, [m for m in meals if m["recipe_id"]])
    by_recipe = {m["recipe_id"]: m for m in summary.get("meals", [])}
    for meal in meals:
        costed = by_recipe.get(meal["recipe_id"]) if meal["recipe_id"] else None
        meal["cost"] = costed["cost"] if costed else None
        meal["marginal_cost"] = costed["marginal_cost"] if costed else None
        meal["on_sale"] = bool(costed and costed["on_sale"])
    if summary["status"] == "ok":
        for meal in meals:
            if not meal["recipe_id"]:
                summary["unpriced"].append({"name": meal["meal_name"], "reason": "Couldn't match this event to a recipe, so it isn't priced"})
    return {**base, "events": meals, "budget": summary}
