"""A time for one dinner on one day, for editing the week: the recipe you picked (add / move), or a different
one that fits (swap). Plain code, no model."""

from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.calendar import agent_tools, preferences
from app.modules.calendar.dinner_time import usual_dinner_time
from app.modules.calendar.schemas import AvailabilityRequest

SUGGESTIONS = 20


class NoSuggestion(Exception):
    pass


def slot(user_id: str, on: date, timezone_name: str, *, recipe_id: str | None = None, exclude: list[str] | None = None) -> dict[str, Any]:
    """{recipe_id, title, minutes, start, end, fits}. A picked recipe is placed even on a full evening (ending at
    the usual dinner time, fits False)."""
    dinner = usual_dinner_time(user_id)
    start_of_window = time(min(16, max(dinner.hour - 2, 0)), 0)
    day = agent_tools.get_cooking_availability(user_id, AvailabilityRequest(
        start_date=on, timezone_name=timezone_name, days=1, cooking_start=start_of_window, meal_time=dinner,
        buffer_minutes=15, flexible=True))["availability"][0]
    if recipe_id is None:
        recipe_id = _suggest(user_id, day, set(exclude or []))
    meal = preferences.fixed_meal(user_id, day, recipe_id, dinner, timezone_name)
    if meal["status"] != "proposed":
        raise NoSuggestion(meal.get("reason") or "That recipe isn't in your library.")
    end = datetime.fromisoformat(meal["end"])
    if end.tzinfo is None:
        end = end.replace(tzinfo=ZoneInfo(timezone_name))
    return {
        "recipe_id": meal["recipe_id"], "title": meal["meal_name"], "minutes": meal["duration_minutes"],
        "start": (end - timedelta(minutes=meal["duration_minutes"])).isoformat(), "end": end.isoformat(),
        "fits": meal.get("reason") is None,
    }


def _suggest(user_id: str, day: dict[str, Any], exclude: set[str]) -> str:
    from app.modules.calendar.meal_planner import is_main_meal

    free = day["longest_available_minutes"]
    found = agent_tools.find_meal_recipes(user_id=user_id, query="easy dinner main course", max_time_minutes=free or None, limit=SUGGESTIONS)
    choices = [r for r in found if is_main_meal(r) and r["recipe_id"] not in exclude]
    if not choices:
        raise NoSuggestion("I couldn't find another dinner that fits that evening.")
    return random.choice(choices[:5])["recipe_id"]
