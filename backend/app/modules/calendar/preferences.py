"""The "Aim for" chips the planner can honor (Variety, My favorites, Quick) and meals the person fixed in
place. A preference only narrows the recipes that already fit a day, and never empties them."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app.modules.calendar.busy_days import NON_DINNER_DISH_TYPES
from app.modules.recipes.service import get_recipe

QUICK_MINUTES = 30
FAVORITE_STARS = 4
FIXED_DEFAULT_MINUTES = 45  # when a recipe you're making doesn't say how long it takes
_PROTEINS = {
    "chicken": r"chicken", "turkey": r"turkey", "beef": r"beef|steak|brisket|meatball", "pork": r"pork|sausage|bacon|ham|carnitas",
    "seafood": r"salmon|shrimp|fish|tuna|cod|tilapia|scallop|crab", "meatless": r"tofu|lentil|chickpea|black bean",
}


def main_protein(user_id: str, recipe_id: str | None, title: str = "") -> str | None:
    """A rough "what's it made of", from the title first, then the ingredient names."""
    recipe = get_recipe(user_id, recipe_id) if recipe_id else None
    texts = [title or (recipe.title if recipe else "")]
    if recipe:
        texts.append(" ".join(i.name for i in recipe.ingredients if not re.search(r"broth|stock", i.name, re.I)))
    for text in texts:
        for name, pattern in _PROTEINS.items():
            if re.search(r"\b(?:" + pattern + r")", text, re.I):
                return name
    return None


def narrower(user_id: str, aims: set[str]) -> Callable[[list[dict], set[str]], list[dict]] | None:
    """(recipes that fit a day, ids already in the plan) -> the ones the chips prefer. None when no chip applies."""
    if not aims & {"quick", "favorites", "variety"}:
        return None
    from app.modules.recipes.marks import ratings_for_user, recipe_ref

    ratings = ratings_for_user(user_id) if "favorites" in aims else {}

    def stars(recipe_id: str) -> int:
        return max((ratings.get(recipe_ref(owner, recipe_id)) or 0 for owner in ("me", "shared")), default=0)

    def narrow(eligible: list[dict], used: set[str]) -> list[dict]:
        found = eligible
        if "quick" in aims:
            found = [p for p in found if p["duration_minutes"] <= QUICK_MINUTES] or found
        if "favorites" in aims:
            found = [p for p in found if stars(p["recipe_id"]) >= FAVORITE_STARS] or found
        if "variety" in aims:
            had = {main_protein(user_id, rid) for rid in used} - {None}
            found = [p for p in found if main_protein(user_id, p["recipe_id"], p["meal_name"]) not in had] or found
        return found

    return narrow


def fixed_meal(user_id: str, day: dict[str, Any], recipe_id: str, meal_time: time, timezone_name: str) -> dict[str, Any]:
    """The person is making this recipe that night: it stays, whether or not the evening looks free."""
    recipe = get_recipe(user_id, recipe_id)
    if recipe is None:
        return {"date": day["date"], "day": day["day"], "status": "no_matching_recipe", "reason": "The recipe you picked is no longer in your library."}
    from app.modules.calendar.meal_planner import match_recipe_to_day

    minutes = recipe.total_time_minutes or FIXED_DEFAULT_MINUTES
    info = {"recipe_id": recipe.recipe_id, "title": recipe.title, "duration_minutes": minutes, "servings": recipe.servings, "source_url": recipe.source_url}
    meal = match_recipe_to_day(info, day)
    if meal is None:  # no free window: have it ready at dinner time and say so
        end = datetime.combine(datetime.fromisoformat(day["date"]).date(), meal_time, tzinfo=ZoneInfo(timezone_name))
        meal = {"date": day["date"], "day": day["day"], "status": "proposed", "recipe_id": recipe.recipe_id, "meal_name": recipe.title,
                "duration_minutes": minutes, "start": (end - timedelta(minutes=minutes)).isoformat(), "end": end.isoformat(),
                "servings": recipe.servings, "source_url": recipe.source_url, "score": None, "reason": "Your calendar looks full at that time."}
    meal["fixed"] = True
    return meal


MAX_SAVED_PICKS = 2
NOT_DINNER = NON_DINNER_DISH_TYPES | {"desserts", "drinks", "snack", "snacks", "side", "side dish", "appetizer", "appetizers"}


def saved_picks(
    user_id: str, days: list[dict[str, Any]], *, used: set[str], max_minutes: int | None = None,
    include: list[str] | None = None, exclude: list[str] | None = None, session: Any = None,
) -> list[dict[str, Any]]:
    """One or two saved recipes placed on evenings they fit (free time, cook limit, budget, allergies), newest
    saved first. Plain code: no model, no search. `days` are the open evenings of the week."""
    from app.modules.calendar.meal_planner import is_main_meal, match_recipe_to_day
    from app.modules.rag.service import merge_excludes, passes_ingredient_filters
    from app.modules.recipes.marks import saved_marks
    from app.modules.settings.store import get_store

    settings = get_store().get(user_id)
    excludes = merge_excludes(settings.always_exclude_ingredients, list(exclude or []))
    wanted = 2 if len(days) >= 4 else 1
    free = sorted(days, key=lambda d: (-d["longest_available_minutes"], d["date"]))
    chosen: list[dict[str, Any]] = []
    for mark in saved_marks(user_id):
        if len(chosen) >= min(wanted, MAX_SAVED_PICKS):
            break
        recipe = get_recipe(user_id, mark.recipe_id)
        if recipe is None or recipe.recipe_id in used or not recipe.total_time_minutes:
            continue
        # Saved waffles or cookies stay for later. Untagged recipes (most of a person's own) are given the
        # benefit of the doubt: saving one is a sign they want it.
        labels = {str(tag).strip().casefold() for tag in recipe.tags} | {recipe.dish_type_user or recipe.dish_type or ""}
        if labels & NOT_DINNER and not is_main_meal({"tags": recipe.tags}):
            continue
        if max_minutes and recipe.total_time_minutes > max_minutes:
            continue
        if set(settings.allergies or []) & set(recipe.allergens) or not passes_ingredient_filters(recipe, list(include or []), excludes):
            continue
        if session is not None and session.weekly and session.total([*session.plan_ids, recipe.recipe_id]) > session.weekly:
            continue
        info = {"recipe_id": recipe.recipe_id, "title": recipe.title, "duration_minutes": recipe.total_time_minutes,
                "servings": recipe.servings, "source_url": recipe.source_url}
        for day in free:
            if any(m["date"] == day["date"] for m in chosen):
                continue
            meal = match_recipe_to_day(info, day)
            if meal is not None:
                meal["saved_pick"] = True
                chosen.append(meal)
                used.add(recipe.recipe_id)
                if session is not None:
                    session.plan_ids.append(recipe.recipe_id)
                break
    return chosen


def open_evening(day: dict[str, Any], cooking_start: time, meal_time: time, timezone_name: str) -> dict[str, Any]:
    """"Fit my calendar" turned off: the whole cooking window counts as free."""
    on = datetime.fromisoformat(day["date"]).date()
    zone = ZoneInfo(timezone_name)
    start, end = datetime.combine(on, cooking_start, tzinfo=zone), datetime.combine(on, meal_time, tzinfo=zone)
    minutes = int((end - start).total_seconds() // 60)
    return {**day, "longest_available_minutes": minutes, "total_available_minutes": minutes,
            "available_windows": [{"start": start.isoformat(), "end": end.isoformat(), "duration_minutes": minutes}]}
