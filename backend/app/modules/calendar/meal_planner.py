"""Calendar-aware meal proposals with controlled recipe variety.

No calendar events are created by this module.
"""
from __future__ import annotations

import random
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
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
    if day.get('max_minutes') and duration > day['max_minutes']:
        return None
    slot = choose_cooking_slot(windows, duration, datetime.fromisoformat(day['target']) if day.get('target') else None)
    if slot is None:
        return None
    return {
        'date': day['date'], 'day': day['day'], 'status': 'proposed',
        'recipe_id': recipe['recipe_id'], 'meal_name': recipe['title'],
        'duration_minutes': duration, 'start': slot.start.isoformat(), 'end': slot.end.isoformat(),
        'servings': recipe.get('servings'), 'source_url': recipe.get('source_url'), 'score': recipe.get('score'),
    }


def select_daily_meal(day: dict[str, Any], recipes: list[dict[str, Any]], used_recipe_ids: set[str], allow_repeats: bool = False, *, rng: random.Random | None = None, pick=None, eligible_limit: int = 5, narrow=None) -> dict[str, Any]:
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
            if len(eligible) == eligible_limit and narrow is None:
                break
    if narrow is not None and eligible:  # the "Aim for" chips (calendar/preferences.py)
        eligible = narrow(eligible, used_recipe_ids)[:eligible_limit]
    if eligible:
        if pick is not None:  # budget-aware choice (budget/planning.py); None keeps the original behavior
            return pick(eligible)
        # Rank weighting retains relevance without always selecting the same meal.
        # Without an RNG, preserve the original deterministic behavior for callers
        # outside new weekly plan generation.
        if rng is None:
            return eligible[0]
        return rng.choices(eligible, weights=list(range(len(eligible), 0, -1)), k=1)[0]
    return {'date': day['date'], 'day': day['day'], 'status': 'no_matching_recipe',
            'available_minutes': available_minutes, 'reason': 'No suitable unused main meal fits the available cooking time and preferences.'}


def scheduled_meals_by_date(user_id: str, request: AvailabilityRequest) -> dict[str, list[dict]]:
    """Check entire local dates, not only the requested cooking window."""
    from app.modules.calendar.google_client import list_thyme_cooking_events
    from app.modules.settings.store import get_store
    settings = get_store().get(user_id)
    if not settings.google_refresh_token:
        raise ValueError('Connect Google Calendar first.')
    zone = ZoneInfo(request.timezone_name)
    start = datetime.combine(request.start_date, time.min, tzinfo=zone)
    end = datetime.combine(request.start_date + timedelta(days=request.days), time.min, tzinfo=zone)
    result = {}
    for event in list_thyme_cooking_events(settings.google_refresh_token, start=start, end=end, include_prep=True):
        local = datetime.fromisoformat(event['start']).astimezone(zone)
        # A prep step belongs to the dinner it serves (a busy day), not the day it happens on.
        day = event.get('serves_date') or local.date().isoformat()
        if start <= local < end or (event.get('serves_date') and start.date().isoformat() <= day < end.date().isoformat()):
            result.setdefault(day, []).append(event)
    return result


def scheduled_day_message(events, timezone_name):
    zone = ZoneInfo(timezone_name)
    def clock(value):
        return datetime.fromisoformat(value).astimezone(zone).strftime('%I:%M %p').lstrip('0')
    return 'Already scheduled: ' + '; '.join(f"{e['meal_name']} ({clock(e['start'])}–{clock(e['end'])})" for e in events)


def generate_meal_plan(user_id: str, request: AvailabilityRequest, query: str = 'easy dinner main course', include_ingredients: list[str] | None = None, exclude_ingredients: list[str] | None = None, allow_repeats: bool = False, include_web: bool = False, *, only_dates: set[str] | None = None, day_queries: dict[str, str] | None = None, servings: int | None = None, budget_cap: float | None = None, max_minutes: int | None = None, leftovers: bool = True, fixed: dict[str, str] | None = None, aims: set[str] | None = None, lunches: bool = False, busy_style: str | None = None, no_time: bool = False, strict_budget: bool = False) -> dict[str, Any]:
    """Generate a fresh plan; cache searches with identical duration limits."""
    scheduled = scheduled_meals_by_date(user_id, request)
    if only_dates is not None:  # nights with a kept no-cook dinner are planned too: never overwrite them
        from app.modules.calendar import extras
        for kept in extras.all_for(user_id):
            if kept['slot'] == 'dinner' and kept['date'] in only_dates and kept['date'] not in scheduled:
                scheduled[kept['date']] = [{'meal_name': kept['title'], 'start': f"{kept['date']}T{request.meal_time.isoformat()}", 'end': f"{kept['date']}T{request.meal_time.isoformat()}"}]
    # The Plan page names its days: dinner time is a target there, not a block.
    calendar = get_cooking_availability(user_id, request if only_dates is None else request.model_copy(update={'flexible': True}))
    from app.modules.calendar import preferences
    aims = {'calendar', 'budget'} if aims is None else aims
    wanted = [d for d in calendar['availability'] if only_dates is None or d['date'] in only_dates]
    if 'calendar' not in aims:
        wanted = [preferences.open_evening(d, request.cooking_start, request.meal_time, request.timezone_name) for d in wanted]
    narrow = preferences.narrower(user_id, aims)
    fixed = fixed or {}
    constrained_days = sorted(wanted, key=lambda day: day['longest_available_minutes'])
    day_queries = day_queries or {}
    recipe_cache: dict[tuple[int, str], list[dict[str, Any]]] = {}
    used_recipe_ids: set[str] = set()
    proposals = []
    rng = random.Random()
    # Budget-aware drafting: only when a budget is saved AND Kroger prices work; otherwise None and nothing changes.
    from app.modules.budget import planning as budget_planning
    budget_session = budget_planning.open_drafting_session(user_id, servings=servings, cap=budget_cap) if 'budget' in aims else None
    # Meals the person is making go in first, so everything else is chosen around them.
    for day in wanted:
        if day['date'] in fixed and day['date'] not in scheduled:
            meal = preferences.fixed_meal(user_id, day, fixed[day['date']], request.meal_time, request.timezone_name)
            proposals.append(meal)
            if meal['status'] == 'proposed':
                used_recipe_ids.add(meal['recipe_id'])
                if budget_session is not None:
                    budget_session.plan_ids.append(meal['recipe_id'])
    constrained_days = [d for d in constrained_days if d['date'] in scheduled or d['date'] not in fixed]
    if 'saved' in aims:  # "Try a saved recipe": placed first, on evenings they fit
        open_days = [d for d in constrained_days if d['date'] not in scheduled and d['longest_available_minutes'] > 0]
        picks = preferences.saved_picks(user_id, open_days, used=used_recipe_ids, max_minutes=max_minutes,
                                        include=include_ingredients, exclude=exclude_ingredients, session=budget_session)
        proposals.extend(picks)
        taken = {p['date'] for p in picks}
        constrained_days = [d for d in constrained_days if d['date'] not in taken]
    days_left = sum(1 for d in constrained_days if d['date'] not in scheduled and d['longest_available_minutes'] > 0)
    for day in constrained_days:
        if day['date'] in scheduled:
            proposals.append({'date': day['date'], 'day': day['day'], 'status': 'already_scheduled', 'reason': scheduled_day_message(scheduled[day['date']], request.timezone_name)})
            continue
        available_minutes = 0 if no_time else day['longest_available_minutes']
        if no_time:
            day = {**day, 'longest_available_minutes': 0}
        if available_minutes <= 0:
            proposals.append(select_daily_meal(day, [], used_recipe_ids, allow_repeats))
            continue
        if max_minutes:
            available_minutes = min(available_minutes, max_minutes)
        day_query = day_queries.get(day['date'], query)
        key = (available_minutes, day_query)
        if key not in recipe_cache:
            recipe_cache[key] = find_meal_recipes(user_id=user_id, query=day_query, max_time_minutes=available_minutes, include_ingredients=include_ingredients, exclude_ingredients=exclude_ingredients, include_web=include_web, limit=20)
        if budget_session is not None:
            try:
                proposal = select_daily_meal(day, recipe_cache[key], used_recipe_ids, allow_repeats, rng=rng, narrow=narrow,
                                             pick=budget_session.picker(days_left, rng), eligible_limit=budget_planning.WIDENED_CANDIDATES)
            except Exception:  # noqa: BLE001 - pricing must never break planning
                import logging
                logging.getLogger('thyme.budget').warning('budget-aware pick failed; using the normal pick', exc_info=True)
                budget_session = None
                proposal = select_daily_meal(day, recipe_cache[key], used_recipe_ids, allow_repeats, rng=rng, narrow=narrow)
        else:
            proposal = select_daily_meal(day, recipe_cache[key], used_recipe_ids, allow_repeats, rng=rng, narrow=narrow)
        days_left -= 1
        if proposal['status'] == 'proposed':
            used_recipe_ids.add(proposal['recipe_id'])
        proposals.append(proposal)
    proposals.sort(key=lambda p: p['date'])
    # The Plan page (it names its days): a night with no time still gets something, in the style asked for.
    busy_prefs = {} if only_dates is None else {
        'never_empty': True, **({'busy_style': busy_style} if busy_style and busy_style != 'auto' else {}), **({'no_quick': True} if no_time else {})}
    # Busy days (no or too little time) get options -- slow cooker, leftovers, make-ahead, quick, skip -- instead of
    # being dropped. A no-op unless some day found no meal; see calendar/busy_days.py.
    from app.modules.calendar import busy_days
    proposals = busy_days.add_busy_day_options(user_id, request, proposals, prefs={
        'query': query, 'include_ingredients': include_ingredients or [], 'exclude_ingredients': exclude_ingredients or [],
        **({'max_time_minutes': max_minutes} if max_minutes else {}), **({'no_leftovers': True} if not leftovers else {}),
        **busy_prefs}, household=servings)
    planned_meals = sum(p['status'] == 'proposed' for p in proposals)
    result = {
        'timezone': calendar['timezone'], 'start_date': request.start_date.isoformat(),
        'requested_days': request.days, 'buffer_minutes': request.buffer_minutes,
        'planned_meals': planned_meals,
        'already_scheduled_days': sum(p['status'] == 'already_scheduled' for p in proposals),
        'unavailable_days': sum(p['status'] == 'unavailable' for p in proposals),
        'unmatched_days': sum(p['status'] == 'no_matching_recipe' for p in proposals),
        'total_cooking_minutes': sum(p.get('duration_minutes', 0) for p in proposals),
        'requires_confirmation': bool(planned_meals), 'calendar_events_created': 0, 'meals': proposals,
    }
    # These travel with the draft, so later edits keep them.
    if servings:
        result['servings'] = servings
    if budget_cap:
        result['budget_cap'] = budget_cap
    if 'saved' in aims:
        result['saved_requested'] = True
    if not leftovers:
        result['no_leftovers'] = True
    if max_minutes:
        result['max_minutes'] = max_minutes
    if busy_prefs:
        result['busy_preferences'] = busy_prefs
    if lunches:
        from app.modules.calendar import lunches as lunch_planner
        wanted_dates = [p['date'] for p in proposals if only_dates is None or p['date'] in only_dates]
        lunch_planner.plan(user_id, result, wanted_dates, request.timezone_name, session=budget_session, cheapest=strict_budget)
    if day_queries:
        result['day_preferences'] = {d: {'query': q} for d, q in day_queries.items()}
    planned = budget_planning.attach(busy_days.finalize(result, user_id), user_id)
    if strict_budget and budget_cap:
        from app.modules.calendar import cheapest
        planned = cheapest.fit(user_id, planned, request.timezone_name, budget_cap)
    return planned
