"""Lunches, chosen by code: leftovers of the dinner the night before (cooked bigger), else a cheap no-cook or
quick pick. They count toward the budget and shopping list and are never calendar events."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

GENERIC = "Sandwich or salad"


def _previous(meals: list[dict[str, Any]], on: str) -> dict[str, Any] | None:
    before = (date.fromisoformat(on) - timedelta(days=1)).isoformat()
    return next((m for m in meals if m["date"] == before), None)


def _cooked(meal: dict[str, Any] | None) -> bool:
    return bool(meal and meal.get("status") == "proposed" and meal.get("recipe_id"))


def plan(user_id: str, plan: dict[str, Any], dates: list[str], timezone_name: str, session: Any = None, cheapest: bool = False) -> None:
    """Set plan["lunches"] for `dates`, doubling the dinners whose leftovers are eaten. `cheapest` (a typed
    budget) repeats the cheapest pick instead of varying."""
    from app.modules.calendar import busy_days

    meals = plan.get("meals") or []
    zone = ZoneInfo(timezone_name)
    quick = busy_days.no_cook_recipes(user_id)
    used = {m.get("recipe_id") for m in meals}
    lunches: list[dict[str, Any]] = []
    for on in sorted(dates):
        prev = _previous(meals, on)
        if _cooked(prev) and not prev.get("leftovers_for") and not prev.get("fixed"):
            if prev.get("batch") != "double":  # cook it bigger
                prev["batch"] = "double"
                slot_start, slot_end = datetime.fromisoformat(prev["start"]), datetime.fromisoformat(prev["end"])
                prev["events"] = [{
                    "role": "cook", "title": f"Cook {prev['meal_name']} (double batch)", "meal_name": prev["meal_name"],
                    "recipe_id": prev["recipe_id"], "date": slot_start.astimezone(zone).date().isoformat(), "serves_date": prev["date"],
                    "start": slot_start.isoformat(), "end": slot_end.isoformat(), "event_type": "cooking", "batch": "double",
                }]
            lunches.append({"date": on, "meal_name": f"Leftover {prev['meal_name']}", "recipe_id": prev["recipe_id"], "leftovers_of": prev["recipe_id"]})
            continue
        choices = quick if cheapest else [r for r in quick if r.recipe_id not in used] or quick
        pick = None
        if choices:
            if session is not None:
                costs = {r.recipe_id: session.standalone(r.recipe_id) if cheapest else session.marginal(r.recipe_id, list(session.plan_ids)) for r in choices[:25]}
                priced = [r for r in choices[:25] if costs[r.recipe_id] is not None]
                pick = min(priced, key=lambda r: costs[r.recipe_id]) if priced else choices[0]
                session.plan_ids.append(pick.recipe_id)
            else:
                pick = choices[0]
            used.add(pick.recipe_id)
        lunches.append({"date": on, "meal_name": pick.title if pick else GENERIC, "recipe_id": pick.recipe_id if pick else None})
    plan["lunches"] = lunches


def reconcile(plan: dict[str, Any]) -> None:
    """After a dinner changes, a lunch can't be the leftovers of a meal that's gone."""
    meals = plan.get("meals") or []
    for lunch in plan.get("lunches") or []:
        if lunch.get("leftovers_of"):
            prev = _previous(meals, lunch["date"])
            if not (_cooked(prev) and prev["recipe_id"] == lunch["leftovers_of"]):
                lunch.pop("leftovers_of")
                lunch.update(meal_name=GENERIC, recipe_id=None)
