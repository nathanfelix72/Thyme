
"""
Thyme Meal Planner

Combines calendar availability and recipe search results
to generate realistic meal plan proposals.

All scheduling calculations are deterministic.
No calendar events are created by this module.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.modules.calendar.agent_tools import (
    get_cooking_availability,
    find_meal_recipes,
)
from app.modules.calendar.availability import (
    TimeWindow,
    choose_cooking_slot,
)
from app.modules.calendar.schemas import AvailabilityRequest


# ==================================================
# RECIPE CLASSIFICATION
# ==================================================

def is_main_meal(recipe: dict[str, Any]) -> bool:
    """Identify recipes suitable for a main meal."""

    tags = {
        str(tag).strip().lower()
        for tag in recipe.get("tags", [])
    }

    main_meal_tags = {
        "dinner",
        "main course",
        "main dish",
        "main dishes",
        "main",
        "entree",
        "entrée",
    }

    return bool(tags & main_meal_tags)


# ==================================================
# MATCH A RECIPE TO AVAILABLE COOKING TIME
# ==================================================

def match_recipe_to_day(
    recipe: dict[str, Any],
    day: dict[str, Any],
) -> dict[str, Any] | None:
    """Find a valid cooking slot for a particular recipe."""

    duration = recipe.get("duration_minutes")

    # Never schedule a recipe with an unknown duration.
    if not isinstance(duration, int) or duration <= 0:
        return None

    # Reconstruct the calendar windows.
    windows = [
        TimeWindow(
            start=datetime.fromisoformat(window["start"]),
            end=datetime.fromisoformat(window["end"]),
        )
        for window in day.get("available_windows", [])
    ]

    # Reuse our existing deterministic scheduling logic.
    slot = choose_cooking_slot(windows, duration)

    if slot is None:
        return None

    return {
        "date": day["date"],
        "day": day["day"],
        "status": "proposed",
        "recipe_id": recipe["recipe_id"],
        "meal_name": recipe["title"],
        "duration_minutes": duration,
        "start": slot.start.isoformat(),
        "end": slot.end.isoformat(),
        "servings": recipe.get("servings"),
        "source_url": recipe.get("source_url"),
        "score": recipe.get("score"),
    }


# ==================================================
# SELECT THE BEST MEAL FOR A DAY
# ==================================================

def select_daily_meal(
    day: dict[str, Any],
    recipes: list[dict[str, Any]],
    used_recipe_ids: set[str],
    allow_repeats: bool = False,
) -> dict[str, Any]:
    """Select the highest-ranked suitable recipe."""

    available_minutes = day["longest_available_minutes"]

    if available_minutes <= 0:
        return {
            "date": day["date"],
            "day": day["day"],
            "status": "unavailable",
            "reason": "No available cooking time.",
        }

    # Preserve semantic ranking from recipe search.
    ranked_recipes = sorted(
        recipes,
        key=lambda recipe: recipe.get("score") or 0,
        reverse=True,
    )

    for recipe in ranked_recipes:

        if not is_main_meal(recipe):
            continue

        if (
            not allow_repeats
            and recipe["recipe_id"] in used_recipe_ids
        ):
            continue

        proposal = match_recipe_to_day(recipe, day)

        if proposal is not None:
            return proposal

    return {
        "date": day["date"],
        "day": day["day"],
        "status": "no_matching_recipe",
        "available_minutes": available_minutes,
        "reason": (
            "No suitable unused main meal fits "
            "the available cooking time and preferences."
        ),
    }


# ==================================================
# GENERATE A MULTI-DAY MEAL PLAN
# ==================================================

def generate_meal_plan(
    user_id: str,
    request: AvailabilityRequest,
    query: str = "easy dinner main course",
    include_ingredients: list[str] | None = None,
    exclude_ingredients: list[str] | None = None,
    allow_repeats: bool = False,
    include_web: bool = False,
) -> dict[str, Any]:
    """Generate a proposed meal plan from real calendar data."""

    # Retrieve the user's live calendar availability.
    calendar = get_cooking_availability(
        user_id,
        request,
    )

    days = calendar["availability"]

    # Process the most restrictive days first.
    # This prevents using all the quick recipes on
    # days where longer recipes could have worked.
    constrained_days = sorted(
        days,
        key=lambda day: day["longest_available_minutes"],
    )

    # Cache searches for days with identical time limits.
    recipe_cache: dict[int, list[dict[str, Any]]] = {}

    used_recipe_ids: set[str] = set()
    proposals = []

    for day in constrained_days:

        available_minutes = day["longest_available_minutes"]

        if available_minutes <= 0:
            proposals.append({
                "date": day["date"],
                "day": day["day"],
                "status": "unavailable",
                "reason": "No available cooking time.",
            })
            continue

        # Find meals specifically suited to this day's
        # available uninterrupted cooking time.
        if available_minutes not in recipe_cache:

            recipe_cache[available_minutes] = find_meal_recipes(
                user_id=user_id,
                query=query,
                max_time_minutes=available_minutes,
                include_ingredients=include_ingredients,
                exclude_ingredients=exclude_ingredients,
                include_web=include_web,
                limit=20,
            )

        recipes = recipe_cache[available_minutes]

        proposal = select_daily_meal(
            day=day,
            recipes=recipes,
            used_recipe_ids=used_recipe_ids,
            allow_repeats=allow_repeats,
        )

        if proposal["status"] == "proposed":
            used_recipe_ids.add(proposal["recipe_id"])

        proposals.append(proposal)

    # Restore chronological order for display.
    proposals.sort(key=lambda proposal: proposal["date"])

    planned_meals = sum(
        proposal["status"] == "proposed"
        for proposal in proposals
    )

    unavailable_days = sum(
        proposal["status"] == "unavailable"
        for proposal in proposals
    )

    unmatched_days = sum(
        proposal["status"] == "no_matching_recipe"
        for proposal in proposals
    )

    total_cooking_minutes = sum(
        proposal.get("duration_minutes", 0)
        for proposal in proposals
    )

    return {
        "timezone": calendar["timezone"],
        "start_date": request.start_date.isoformat(),
        "requested_days": request.days,
        "buffer_minutes": request.buffer_minutes,
        "planned_meals": planned_meals,
        "unavailable_days": unavailable_days,
        "unmatched_days": unmatched_days,
        "total_cooking_minutes": total_cooking_minutes,
        "requires_confirmation": True,
        "calendar_events_created": 0,
        "meals": proposals,
    }
