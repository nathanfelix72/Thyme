"""Budget intents for an existing, unscheduled meal-plan draft.

  "make it cheaper" (and variants)     -> swap the priciest meals for cheaper ones
  "keep it under $N" (and variants)    -> set a cap for this plan only, then get under it
  "swap <day> for something cheaper"   -> cheaper swap for one day

Deterministic pattern matching only: the model never writes a plan or picks a recipe.
Called from calendar/agent.py run_agent just before the other draft edits; returns None
for anything it doesn't recognise (or when there's no draft), so those fall through.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.modules.budget import planning

_DAY = r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_CHEAP = r"(?:cheaper|less expensive|less costly|more affordable|more economical)"
_MONEY = r"\$\s*(\d+(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s*(?:dollars|bucks)\b"

# "keep it under $120", "stay under $90", "budget of $100", "$100 budget", "come in below 80 dollars"
_CAP_PATTERNS = [
    re.compile(
        r"\b(?:keep|stay|staying|come in|make it|spend|spending|total|costs?|get it)\b[^$\d]{0,40}?"
        r"\b(?:under|below|within|less than|at most|no more than|max(?:imum)? of|up to)\s+(?:" + _MONEY + r")",
        re.I,
    ),
    re.compile(r"\bbudget\s+(?:of|is|at|to)\s+(?:" + _MONEY + r")", re.I),
    re.compile(r"(?:" + _MONEY + r")\s+(?:grocery |food )?budget\b", re.I),
]

_WHOLE_PLAN = re.compile(
    r"\b(?:" + _CHEAP + r"|save (?:me )?(?:some |a little )?money|lower (?:the |my )?(?:cost|price|total)s?"
    r"|cut (?:down )?(?:the |my )?(?:cost|price|total)s?|reduce (?:the |my )?(?:cost|price|total)s?"
    r"|fit (?:in |within )?(?:my |the )?budget|(?:get|bring|come|be|stay|keep)(?: it| this| the plan)? "
    r"(?:in|within|under) (?:my |the )?budget|under budget|within budget|(?:cut|trim) costs?)\b",
    re.I,
)
_STARTS_NEW_PLAN = re.compile(r"^(?:please )?(?:plan|generate|create|find|search|show|check|what|which|how|is|are|do|does)\b", re.I)


@dataclass
class BudgetEdit:
    message: str
    plan: dict[str, Any] | None


@dataclass
class Intent:
    kind: str  # "cheaper" | "cap" | "cheaper_day" | "ambiguous"
    day: str | None = None
    cap: float | None = None


def _money(match: re.Match) -> float | None:
    groups = [g for g in match.groups() if g]
    try:
        value = round(float(groups[0]), 2)
    except (IndexError, ValueError):
        return None
    return value if 0 < value < 100000 else None


def parse(message: str) -> Intent | None:
    text = message.strip().rstrip(".!?").replace("’", "'")
    if not text or _STARTS_NEW_PLAN.match(text):
        return None
    for pattern in _CAP_PATTERNS:
        found = pattern.search(text)
        if found and (cap := _money(found)) is not None:
            return Intent("cap", cap=cap)
    cheap_word = re.search(_CHEAP, text, re.I)
    if not cheap_word and not _WHOLE_PLAN.search(text):
        return None
    days = {d.casefold() for d in re.findall(r"\b" + _DAY + r"\b", text, re.I)}
    if len(days) == 1 and cheap_word:
        return Intent("cheaper_day", day=next(iter(days)).capitalize())
    if len(days) > 1:
        return Intent("ambiguous")  # asks which day instead of guessing
    return Intent("cheaper")


def _index_for_day(plan: dict[str, Any], day: str) -> int | None:
    found = [
        i for i, m in enumerate(plan["meals"])
        if date.fromisoformat(m["date"]).strftime("%A").casefold() == day.casefold()
    ]
    return found[0] if len(found) == 1 else None


def _money_text(value: float) -> str:
    return f"${value:,.0f}" if abs(value - round(value)) < 0.005 else f"${value:,.2f}"


def _recompute(plan: dict[str, Any]) -> None:
    meals = plan["meals"]
    plan["planned_meals"] = sum(m["status"] == "proposed" for m in meals)
    plan["total_cooking_minutes"] = sum(m.get("duration_minutes", 0) for m in meals if m["status"] == "proposed")
    plan["requires_confirmation"] = bool(plan["planned_meals"])
    plan["calendar_events_created"] = 0


def _swap_for_cheaper(user_id, plan, index, timezone_name, session) -> str | None:
    """Replace meal `index` with the best cheaper alternative; a sentence describing it, or None."""
    alternatives = planning.cheaper_alternatives(user_id, plan, index, 5, timezone_name, session=session)
    if not alternatives:
        return None
    best = alternatives[0]
    current = best["current_marginal"]
    if current is not None and best["marginal_cost"] > current - planning.MIN_SAVING:
        return None
    old = plan["meals"][index]
    plan["meals"][index] = best["proposal"]
    note = f"{old['day']}: {old.get('meal_name', 'meal')} → {best['proposal']['meal_name']}"
    if current is not None:
        note += f" (saves about {_money_text(current - best['marginal_cost'])})"
    return note


def _make_cheaper(user_id, plan, timezone_name, session, target, at_least_one=True) -> list[str]:
    """Swap the highest marginal-cost meals until the plan fits `target` (always tries at
    least one swap when asked), stopping when no meal has a better option."""
    swaps: list[str] = []
    tried: set[int] = set()
    for _ in range(len(plan["meals"])):
        proposed = [i for i, m in enumerate(plan["meals"]) if m["status"] == "proposed" and m.get("recipe_id")]
        ids = [plan["meals"][i]["recipe_id"] for i in proposed]
        if target is not None and (swaps or not at_least_one) and session.total(ids) <= target:
            break
        order = sorted(
            (i for i in proposed if i not in tried and not plan["meals"][i].get("fixed")),  # meals you're making stay
            key=lambda i: -(session.drop_saving(plan["meals"][i]["recipe_id"], ids) or 0.0),
        )
        swapped = False
        for i in order:
            tried.add(i)
            note = _swap_for_cheaper(user_id, plan, i, timezone_name, session)
            if note:
                swaps.append(note)
                swapped = True
                break
        if not swapped:
            break
    return swaps


def _status_sentence(plan: dict[str, Any]) -> str:
    b = plan.get("budget") or {}
    if b.get("status") != "ok":
        return ""
    total = _money_text(b["estimated_total"])
    if b.get("budget"):
        if b.get("over_by"):
            return f" The plan is now about {total}, {_money_text(b['over_by'])} over your {_money_text(b['budget'])} budget."
        return f" The plan is now about {total} of {_money_text(b['budget'])}."
    return f" The plan is now about {total}."


def handle(user_id: str, message: str, timezone_name: str, plan: dict[str, Any] | None) -> BudgetEdit | None:
    intent = parse(message)
    if intent is None or not plan:
        return None  # not a budget request, or nothing to edit (a fresh request falls through)
    if intent.kind == "ambiguous":
        return BudgetEdit("Which day should be cheaper? Name one weekday (for example \"swap Tuesday for something cheaper\") or ask me to make the whole plan cheaper. Your plan is unchanged.", plan)

    working = deepcopy(plan)
    if intent.kind == "cap":
        working["budget_cap"] = intent.cap
    session, reason = planning.open_session(user_id)
    planning.for_plan(session, working)
    if session is None:
        planning.attach(working, user_id)
        keep = working  # a copy of the plan (plus the cap, if one was asked for), now carrying the unavailable summary
        why = planning.unavailable(reason or planning.REASON_LOOKUP_FAILED)["message"]
        suffix = " I saved the cap for this plan." if intent.kind == "cap" else ""
        return BudgetEdit(f"{why} I can't compare costs yet, so nothing was swapped.{suffix}", keep)

    cap = planning.plan_cap(working)
    target = cap if cap is not None else session.weekly
    try:
        if intent.kind == "cheaper_day":
            index = _index_for_day(working, intent.day)
            if index is not None and working["meals"][index].get("fixed"):
                return BudgetEdit(f"{intent.day} is a meal you're making, so I left it. Your plan is unchanged.", plan)
            if index is None or working["meals"][index]["status"] != "proposed":
                return BudgetEdit(f"There's no proposed meal on {intent.day} to swap. Your plan is unchanged.", plan)
            note = _swap_for_cheaper(user_id, working, index, timezone_name, session)
            if note is None:
                return BudgetEdit(f"I couldn't find a cheaper dinner for {intent.day} that fits that day's time and your preferences. Your plan is unchanged.", plan)
            swaps = [note]
        else:
            swaps = _make_cheaper(user_id, working, timezone_name, session, target, at_least_one=intent.kind != "cap")
    except ValueError as exc:
        return BudgetEdit(f"{exc} Your plan is unchanged.", plan)

    _recompute(working)
    planning.attach(working, user_id, session=session)
    head = f"Capped this plan at {_money_text(cap)}. " if intent.kind == "cap" else ""
    if not swaps:
        if intent.kind == "cap":
            fits = (working.get("budget") or {}).get("over_by") in (None, 0)
            lead = "The plan already fits." if fits else "I couldn't find cheaper options."
            return BudgetEdit(head + lead + _status_sentence(working) + " Nothing has been scheduled.", working)
        return BudgetEdit("I couldn't find cheaper options that fit your days and preferences. Your plan is unchanged.", plan)
    return BudgetEdit(head + "Swapped: " + "; ".join(swaps) + "." + _status_sentence(working) + " Nothing has been scheduled.", working)
