"""Hard settings the Plan page sends with a planning request (the week strip, the prompt's plain facts, and
Customize). The model only interprets food preferences; these are applied by code, so it can't move a day."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

_DAY = r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_DESC = r"(light|lighter|quick|easy|simple|healthy|hearty|comforting|cozy|vegetarian|vegan|meatless|special)"
_DAY_REQUESTS = [
    # "something light Tuesday", "a quick dinner on Thursday"
    re.compile(r"\b" + _DESC + r"(?:\s+(?:dinner|meal))?\s+(?:on\s+|for\s+)?" + _DAY + r"\b", re.I),
    # "Tuesday should be light", "Tuesday something light"
    re.compile(r"\b" + _DAY + r"(?:'s)?(?:\s+(?:dinner|meal))?\s*(?:should be|can be|:)?\s+(?:something\s+)?" + _DESC + r"\b", re.I),
]
_WITH_REQUEST = re.compile(r"\bsomething with ([a-z][a-z ]{2,30}?)\s+(?:on|for)\s+" + _DAY + r"\b", re.I)


# "include something I saved", "try one of my saved recipes"
_ASKS_SAVED = re.compile(r"\b(?:something|one|a recipe|a meal|a dinner)\b[^.!?]{0,30}?\bsaved\b|\b(?:include|try|use|add)\b[^.!?]{0,30}?\bsaved\b|\bsaved (?:recipes?|meals?|dinners?)\b", re.I)


def asks_for_saved(message: str) -> bool:
    return bool(_ASKS_SAVED.search(message or ""))


_NO_TIME = re.compile(r"\bno time (?:to|for) cook(?:ing)?\b|\bcan(?:'t|not) cook\b|\btoo busy to cook\b|\b(?:don't|do not) have (?:any )?time to cook\b", re.I)
_REMAINING = re.compile(r"\b(?:remaining|rest of(?: the| this)?) (?:days?(?: (?:of|in))?(?: this| the)? ?week|week)\b|\bremaining days\b|\brest of the days\b", re.I)
_TYPED_BUDGET = re.compile(r"(?:\b(?:under|below|less than|at most|no more than|max(?:imum)?(?: of)?|budget of)\s*\$\s*(\d+(?:\.\d{1,2})?))|(?:\$\s*(\d+(?:\.\d{1,2})?)\s*(?:budget|or less|max))|(?:\bunder\s+(\d+)\s*(?:dollars|bucks))", re.I)
_TYPED_PEOPLE = re.compile(r"\bfor (\d{1,2})(?: (?:people|of us|adults|servings|portions))?\b(?!\s*(?:min|minutes|hours?|days?|dollars|bucks|\$|-))|\b(\d{1,2}) (?:people|of us)\b", re.I)


def override_from_text(settings: Any, message: str, timezone_name: str) -> Any:
    """What was typed beats what the page defaulted to: days, budget, people, lunches, "no time to cook"."""
    if settings is None:
        return None
    text = (message or "").replace("’", "'")
    changes: dict[str, Any] = {}
    if _REMAINING.search(text):  # today through Sunday
        today = datetime.now(ZoneInfo(timezone_name)).date()
        changes["dates"] = [today + timedelta(days=i) for i in range((6 - today.weekday()) % 7 + 1)]
    if _NO_TIME.search(text):
        changes["no_time"] = True
    budget = _TYPED_BUDGET.search(text)
    if budget:
        value = float(next(g for g in budget.groups() if g))
        if value > 0:
            changes.update(budget=value, strict_budget=True)
    people = _TYPED_PEOPLE.search(text)
    if people and 1 <= int(next(g for g in people.groups() if g)) <= 24:
        changes["servings"] = int(next(g for g in people.groups() if g))
    if re.search(r"\blunch(?:es)?\b", text, re.I):
        changes["lunches"] = True
    return settings.model_copy(update=changes)


def day_requests(message: str) -> dict[str, str]:
    """{"Tuesday": "light"} for wishes about one named day."""
    text = (message or "").replace("’", "'")
    found: dict[str, str] = {}
    for match in _WITH_REQUEST.finditer(text):
        found[match.group(2).capitalize()] = match.group(1).strip().lower()
    for index, pattern in enumerate(_DAY_REQUESTS):
        for match in pattern.finditer(text):
            desc, day = (match.group(1), match.group(2)) if index == 0 else (match.group(2), match.group(1))
            found.setdefault(day.capitalize(), desc.lower())
    return found


def _weekday(value: date) -> str:
    return value.strftime("%A")


def apply_to_decision(decision: Any, settings: Any, message: str, timezone_name: str, *, fresh: bool) -> Any:
    """Pin a plan request to the dates the page asked for. A new request from the prompt box is always a plan
    (unless it's a question or one named homemade meal); with a draft open, only a re-plan is pinned."""
    if settings is None:
        return decision
    if fresh and decision.action in ("respond", "search_recipes", "check_availability") and not message.strip().endswith("?"):
        decision.action = "generate_plan"
    if decision.action != "generate_plan":
        return decision
    today = datetime.now(ZoneInfo(timezone_name)).date()
    dates = sorted({d for d in settings.dates if d >= today})
    if not dates:
        decision.action = "respond"
        decision.message = "Those days have already passed. Move to next week and try again."
        return decision
    if settings.no_time or settings.lunches:  # code handles these; a model tends to turn them into search limits
        decision.max_time_minutes = None
        decision.include_ingredients = [i for i in decision.include_ingredients if not re.search(r"lunch|dinner|meal|time", i, re.I)]
        if settings.no_time:
            decision.query = "easy dinner main course"
    decision.start_date = dates[0]
    decision.days = min((dates[-1] - dates[0]).days + 1, 31)
    # A wish for one day ("something light Tuesday") shouldn't colour every day's search.
    for word in set(day_requests(message).values()):
        decision.query = re.sub(r"\b" + re.escape(word) + r"\b", " ", decision.query, flags=re.I)
    decision.query = " ".join(decision.query.split()) or "easy dinner main course"
    if asks_for_saved(message):  # handled by code; keep it out of the recipe search
        decision.query = " ".join(re.sub(r"\bsaved\b", " ", decision.query, flags=re.I).split()) or "easy dinner main course"
        decision.include_ingredients = [i for i in decision.include_ingredients if "saved" not in i.lower()]
    # "Use up the spinach" is a wish, not a rule that every dinner contains spinach.
    spare = " ".join(m.group(1) for m in re.finditer(r"\b(?:use up|using up|finish off)\b([^.,;!?]*)", message, re.I)).lower()
    decision.include_ingredients = [i for i in decision.include_ingredients if i.lower() not in spare]
    return decision


def plan_options(settings: Any, message: str) -> dict[str, Any]:
    """Keyword arguments for generate_meal_plan."""
    if settings is None:
        return {}
    wishes = day_requests(message)
    aims = {"calendar", "budget"} if settings.aims is None else set(settings.aims)
    if asks_for_saved(message):
        aims.add("saved")
    return {
        "only_dates": {d.isoformat() for d in settings.dates},
        "day_queries": {d.isoformat(): f"{wishes[_weekday(d)]} dinner main course" for d in settings.dates if _weekday(d) in wishes},
        "servings": settings.servings,
        "budget_cap": settings.budget,
        "max_minutes": settings.max_minutes,
        "leftovers": settings.leftovers,
        "fixed": {f.date.isoformat(): f.recipe_id for f in settings.fixed},
        "aims": aims,
        "lunches": settings.lunches,
        "busy_style": settings.busy_style,
        "no_time": settings.no_time,
        "strict_budget": settings.strict_budget,
    }
