"""Calendar-aware meal proposals with controlled recipe variety.

No calendar events are created by this module.
"""
from __future__ import annotations

import random
from datetime import datetime
from typing import Any

from app.modules.calendar.agent_tools import get_cooking_availability, find_meal_recipes
from app.modules.calendar.availability import TimeWindow, choose_cooking_slot
from app.modules.calendar.schemas import AvailabilityRequest


def is_main_meal(recipe: dict[str, Any]) -> bool:
    tags = {str(tag).strip().lower() for tag in recipe.get('tags', [])}
    return bool(tags & {'dinner', 'main course', 'main dish', 'main dishes', 'main', 'entree', 'entrée'})


def match_recipe_to_day(recipe: dict[str, Any], day: dict[str, Any]) -> dict[str, Any] | None:
    duration = recipe.get('duration_minutes')
    if not isinstance(duration, int) or duration <= 0:
        return None
    windows = [TimeWindow(start=datetime.fromisoformat(w['start']), end=datetime.fromisoformat(w['end'])) for w in day.get('available_windows', [])]
    slot = choose_cooking_slot(windows, duration)
    if slot is None:
        return None
    return {
        'date': day['date'], 'day': day['day'], 'status': 'proposed',
        'recipe_id': recipe['recipe_id'], 'meal_name': recipe['title'],
        'duration_minutes': duration, 'start': slot.start.isoformat(), 'end': slot.end.isoformat(),
        'servings': recipe.get('servings'), 'source_url': recipe.get('source_url'), 'score': recipe.get('score'),
    }


def select_daily_meal(day: dict[str, Any], recipes: list[dict[str, Any]], used_recipe_ids: set[str], allow_repeats: bool = False, *, rng: random.Random | None = None) -> dict[str, Any]:
    """Choose among the five highest-ranked eligible recipes, favoring higher ranks."""
    available_minutes = day['longest_available_minutes']
    if available_minutes <= 0:
        return {'date': day['date'], 'day': day['day'], 'status': 'unavailable', 'reason': 'No available cooking time.'}
    ranked = sorted(recipes, key=lambda r: r.get('score') or 0, reverse=True)
    eligible = []
    seen = set()
    for recipe in ranked:
        rid = recipe['recipe_id']
        if rid in seen or not is_main_meal(recipe) or (not allow_repeats and rid in used_recipe_ids):
            continue
        proposal = match_recipe_to_day(recipe, day)
        if proposal is not None:
            seen.add(rid)
            eligible.append(proposal)
            if len(eligible) == 5:
                break
    if eligible:
        # Rank weighting retains relevance without always selecting the same meal.
        # Without an RNG, preserve the original deterministic behavior for callers
        # outside new weekly plan generation.
        if rng is None:
            return eligible[0]
        return rng.choices(eligible, weights=list(range(len(eligible), 0, -1)), k=1)[0]
    return {'date': day['date'], 'day': day['day'], 'status': 'no_matching_recipe',
            'available_minutes': available_minutes, 'reason': 'No suitable unused main meal fits the available cooking time and preferences.'}


def generate_meal_plan(user_id: str, request: AvailabilityRequest, query: str = 'easy dinner main course', include_ingredients: list[str] | None = None, exclude_ingredients: list[str] | None = None, allow_repeats: bool = False, include_web: bool = False) -> dict[str, Any]:
    """Generate a fresh plan; cache searches with identical duration limits."""
    calendar = get_cooking_availability(user_id, request)
    constrained_days = sorted(calendar['availability'], key=lambda day: day['longest_available_minutes'])
    recipe_cache: dict[int, list[dict[str, Any]]] = {}
    used_recipe_ids: set[str] = set()
    proposals = []
    rng = random.Random()
    for day in constrained_days:
        available_minutes = day['longest_available_minutes']
        if available_minutes <= 0:
            proposals.append(select_daily_meal(day, [], used_recipe_ids, allow_repeats))
            continue
        if available_minutes not in recipe_cache:
            recipe_cache[available_minutes] = find_meal_recipes(user_id=user_id, query=query, max_time_minutes=available_minutes, include_ingredients=include_ingredients, exclude_ingredients=exclude_ingredients, include_web=include_web, limit=20)
        proposal = select_daily_meal(day, recipe_cache[available_minutes], used_recipe_ids, allow_repeats, rng=rng)
        if proposal['status'] == 'proposed':
            used_recipe_ids.add(proposal['recipe_id'])
        proposals.append(proposal)
    proposals.sort(key=lambda p: p['date'])
    planned_meals = sum(p['status'] == 'proposed' for p in proposals)
    return {
        'timezone': calendar['timezone'], 'start_date': request.start_date.isoformat(),
        'requested_days': request.days, 'buffer_minutes': request.buffer_minutes,
        'planned_meals': planned_meals,
        'unavailable_days': sum(p['status'] == 'unavailable' for p in proposals),
        'unmatched_days': sum(p['status'] == 'no_matching_recipe' for p in proposals),
        'total_cooking_minutes': sum(p.get('duration_minutes', 0) for p in proposals),
        'requires_confirmation': bool(planned_meals), 'calendar_events_created': 0, 'meals': proposals,
    }
