"""The user's usual dinner time as the planner's default meal time.

AgentDecision.meal_time defaults to 6:00 PM. When the user hasn't said when dinner should
be (in this message or earlier in the chat), the saved "Usual dinner time" replaces that
default. A time they state ("dinner at 7", "ready by 6:30 pm", "between 3 and 6 pm") always
wins, and so does a non-default time the AI already extracted.
"""

from __future__ import annotations

import re
from datetime import time
from typing import Any

from app.modules.settings.store import get_store, normalize_dinner_time

PLANNER_DEFAULT = time(18, 0)  # AgentDecision.meal_time's own default
MIN_COOKING_HOURS = 2  # when dinner is early, cooking may start this long before it

# Any clock-ish time in a message: 7pm, 6:30, "at 7", "by 6", "before 8", "around 7".
_STATED_TIME = re.compile(
    r"\b\d{1,2}:\d{2}\b|\b\d{1,2}\s*(?:a\.?m\.?|p\.?m\.?)\b|\b(?:at|by|before|around|until|till)\s+\d{1,2}\b",
    re.I,
)


def usual_dinner_time(user_id: str) -> time:
    hour, minute = normalize_dinner_time(get_store().get(user_id).dinner_time).split(":")
    return time(int(hour), int(minute))


def states_a_time(text: str) -> bool:
    return bool(_STATED_TIME.search(text or ""))


def apply_usual_dinner_time(decision: Any, user_id: str, message: str, history: list | None = None) -> Any:
    """Swap the planner's default meal time for the user's usual one, unless a time was stated."""
    if getattr(decision, "meal_time", None) != PLANNER_DEFAULT:
        return decision  # the user (or a deterministic rule) already chose a time
    spoken = [message, *[h.content for h in (history or []) if getattr(h, "role", "") == "user"]]
    if any(states_a_time(text) for text in spoken):
        return decision
    usual = usual_dinner_time(user_id)
    if usual == PLANNER_DEFAULT:
        return decision
    decision.meal_time = usual
    if decision.cooking_start >= usual:  # an early dinner: keep a sensible cooking window before it
        decision.cooking_start = time(max(usual.hour - MIN_COOKING_HOURS, 0), usual.minute)
    return decision
