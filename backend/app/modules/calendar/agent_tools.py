
"""
Thyme meal planning agent tools.

Provides controlled access to existing calendar and
recipe functionality.

The AI interprets user requests, while these tools
retrieve real data and perform deterministic calculations.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.modules.calendar import google_client
from app.modules.calendar.availability import (
    weekly_availability,
    choose_cooking_slot,
)
from app.modules.calendar.schemas import AvailabilityRequest
from app.modules.rag.schemas import SearchRequest
from app.modules.rag.service import search
from app.modules.recipes.service import get_recipe
from app.modules.settings.store import get_store


EARLY = timedelta(hours=3)  # a flexible dinner can be ready this long before the usual time...
LATE = timedelta(hours=3, minutes=30)  # ...or this long after it
LATEST = time(22, 0)


def flexible_window(request: AvailabilityRequest) -> tuple[time, time] | None:
    """The wider evening to search, or None. Only for the default cooking window: times a person asked for hold."""
    meal = datetime.combine(request.start_date, request.meal_time)
    usual = {time(16, 0), time(max(request.meal_time.hour - 2, 0), request.meal_time.minute), time(min(16, max(request.meal_time.hour - 2, 0)), 0)}
    if not request.flexible or request.cooking_start not in usual:
        return None
    first = max(meal - EARLY, datetime.combine(request.start_date, time(0, 0)))
    last = min(meal + LATE, datetime.combine(request.start_date, LATEST))
    return min(request.cooking_start, first.time()), max(request.meal_time, last.time())


# ==================================================
# TOOL 1: CHECK COOKING AVAILABILITY
# ==================================================

def get_cooking_availability(
    user_id: str,
    request: AvailabilityRequest,
) -> dict:
    """Retrieve available cooking time from Google Calendar."""

    # Retrieve the authenticated user's settings.
    settings = get_store().get(user_id)

    if not settings.google_refresh_token:
        raise ValueError("Connect Google Calendar first.")

    # Validate scheduling preferences.
    zone = ZoneInfo(request.timezone_name)

    if (
        request.cooking_start.tzinfo is not None
        or request.meal_time.tzinfo is not None
    ):
        raise ValueError("Use local cooking and meal times.")

    if request.cooking_start >= request.meal_time:
        raise ValueError(
            "Cooking must start before the meal time."
        )

    end_date = request.start_date + timedelta(
        days=request.days - 1
    )

    buffer = timedelta(minutes=request.buffer_minutes)

    wide = flexible_window(request)
    search_start, search_end = wide or (request.cooking_start, request.meal_time)
    # A recipe is never longer than the usual window allows, however wide the search.
    usual_minutes = int((datetime.combine(request.start_date, request.meal_time)
                         - datetime.combine(request.start_date, request.cooking_start)).total_seconds() // 60)

    # Determine the period to retrieve from Google.
    query_start = datetime.combine(
        request.start_date,
        search_start,
        tzinfo=zone,
    ).astimezone(timezone.utc) - buffer

    query_end = datetime.combine(
        end_date,
        search_end,
        tzinfo=zone,
    ).astimezone(timezone.utc) + buffer

    busy_windows = google_client.list_busy_windows(
        settings.google_refresh_token,
        start=query_start,
        end=query_end,
        inactive_calendar_ids=settings.inactive_calendar_ids,
        include_primary=True,
    )

    # Calculate cooking availability using our existing tool.
    availability = weekly_availability(
        start_date=request.start_date,
        busy_windows=busy_windows,
        timezone_name=request.timezone_name,
        cooking_start=search_start,
        meal_time=search_end,
        days=request.days,
        buffer_minutes=request.buffer_minutes,
        minimum_minutes=request.minimum_minutes,
    )

    # Convert availability into data the AI can understand.
    results = []

    now = datetime.now(timezone.utc)

    for day, windows in availability.items():

        # Exclude elapsed time from future meal planning.
        future_windows = []

        for window in windows:
            start = max(
                window.start.astimezone(timezone.utc),
                now,
            )

            end = window.end.astimezone(timezone.utc)

            if end - start >= timedelta(
                minutes=request.minimum_minutes
            ):
                from app.modules.calendar.availability import TimeWindow

                future_windows.append(
                    TimeWindow(
                        start.astimezone(zone),
                        end.astimezone(zone),
                    )
                )

        longest = max(
            (
                window.duration_minutes
                for window in future_windows
            ),
            default=0,
        )

        target = datetime.combine(day, request.meal_time, tzinfo=zone) if wide else None
        if wide:
            longest = min(longest, usual_minutes)

        suggested_slot = None

        if request.recipe_duration_minutes is not None and not (wide and request.recipe_duration_minutes > usual_minutes):
            slot = choose_cooking_slot(
                future_windows,
                request.recipe_duration_minutes,
                target,
            )

            if slot:
                suggested_slot = {
                    "start": slot.start.isoformat(),
                    "end": slot.end.isoformat(),
                    "duration_minutes": slot.duration_minutes,
                }

        results.append({
            "date": day.isoformat(),
            "day": day.strftime("%A"),
            "longest_available_minutes": longest,
            "total_available_minutes": sum(
                window.duration_minutes
                for window in future_windows
            ),
            "available_windows": [
                {
                    "start": window.start.isoformat(),
                    "end": window.end.isoformat(),
                    "duration_minutes": window.duration_minutes,
                }
                for window in future_windows
            ],
            "suggested_slot": suggested_slot,
            **({"target": target.isoformat(), "max_minutes": usual_minutes} if target else {}),
        })

    return {
        "timezone": request.timezone_name,
        "availability": results,
    }


# ==================================================
# TOOL 2: FIND RECIPES
# ==================================================

def find_meal_recipes(
    user_id: str,
    query: str = "dinner recipes",
    max_time_minutes: int | None = None,
    include_ingredients: list[str] | None = None,
    exclude_ingredients: list[str] | None = None,
    include_web: bool = False,
    limit: int = 10,
) -> list[dict]:
    """Find recipes suitable for meal planning."""

    if not 1 <= limit <= 30:
        raise ValueError("Recipe limit must be between 1 and 30.")

    if max_time_minutes is not None and max_time_minutes < 1:
        raise ValueError("Maximum cooking time must be positive.")

    # Reuse the existing RAG recipe search system.
    request = SearchRequest(
        query=query,
        max_time_minutes=max_time_minutes,
        include_ingredients=include_ingredients or [],
        exclude_ingredients=exclude_ingredients or [],
        include_library=True,
        include_web=include_web,
        limit=min(limit * 3, 90),
    )

    response = search(user_id, request)

    results = []

    for hit in response.results:

        recipe = hit.recipe
        duration = recipe.total_time_minutes

        # Recipes with missing or invalid durations cannot
        # be reliably matched to a cooking window.
        if duration is None or duration <= 0:
            continue

        if (
            max_time_minutes is not None
            and duration > max_time_minutes
        ):
            continue

        results.append({
            "recipe_id": recipe.recipe_id,
            "title": recipe.title,
            "duration_minutes": duration,
            "difficulty": recipe.difficulty,
            "servings": recipe.servings,
            "cuisine": recipe.cuisine,
            "tags": recipe.tags,
            "ingredient_keywords": recipe.ingredient_keywords,
            "source_url": recipe.source_url,
            "origin": hit.origin,
            "score": hit.score,
        })

    return results[:limit]


# ==================================================
# TOOL 3: GET RECIPE DETAILS
# ==================================================

def get_recipe_details(
    user_id: str,
    recipe_id: str,
) -> dict:
    """Retrieve a specific recipe from the user's library."""

    recipe = get_recipe(user_id, recipe_id)

    if recipe is None:
        raise ValueError("Recipe not found in your library.")

    return {
        "recipe_id": recipe.recipe_id,
        "title": recipe.title,
        "duration_minutes": recipe.total_time_minutes,
        "servings": recipe.servings,
        "difficulty": recipe.difficulty,
        "cuisine": recipe.cuisine,
        "tags": recipe.tags,
        "ingredients": [
            ingredient.model_dump(mode="json")
            for ingredient in recipe.ingredients
        ],
        "steps": recipe.steps,
        "raw_text": recipe.raw_text,
        "source_url": recipe.source_url,
    }


# ==================================================
# TOOLS 4 & 5: BUDGET (logic lives in budget/planning.py)
# ==================================================

def estimate_plan_cost(user_id: str, meals: list[dict], cap: float | None = None) -> dict:
    """Estimated grocery cost of a plan's meals (pantry excluded, shared ingredients
    priced once), or an "unavailable" summary when prices can't be looked up."""
    from app.modules.budget import planning

    return planning.estimate_plan_cost(user_id, meals, cap=cap)


def find_cheaper_swap(user_id: str, plan: dict, day: str, timezone_name: str, limit: int = 5) -> list[dict]:
    """Cheaper replacements for one day of a draft plan: recipes that fit that day's time
    and the plan's filters, cheapest-to-add first. Empty when prices are unavailable."""
    from datetime import date as _date

    from app.modules.budget import planning

    session, _reason = planning.open_session(user_id)
    if session is None:
        return []
    found = [
        i for i, m in enumerate(plan.get("meals", []))
        if _date.fromisoformat(m["date"]).strftime("%A").casefold() == day.casefold()
    ]
    if len(found) != 1:
        raise ValueError("Choose a weekday that occurs exactly once in the draft.")
    return planning.cheaper_alternatives(user_id, plan, found[0], limit, timezone_name, session=session)
