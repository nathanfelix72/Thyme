"""Which evenings are a meal out: an event that says so ("Dinner at Mom's"), or the person's own mark.
Any other event around dinner time only makes the evening busy; dinner is planned before or after it.
An eating-out night can still be planned; it just isn't picked by default."""

from __future__ import annotations

import re
from datetime import date

from app.modules.settings.store import get_store

KEEP = 120  # the most recent marks; older weeks drop off

_MEAL_OUT = re.compile(
    r"\b(?:dinner|supper|restaurant|potluck|pot[- ]luck|party|date[- ]night|banquet|bbq|barbecue|cookout|reservation|"
    r"reception|eating out|eat out)\b", re.I)
_COOKING_IT = re.compile(r"\b(?:cook|make|prep|plan|shop for)\b[^.]*\b(?:dinner|supper)\b|\b(?:dinner|supper) prep\b", re.I)


def is_meal_out(title: str) -> bool:
    return bool(_MEAL_OUT.search(title or "")) and not _COOKING_IT.search(title or "")


def marks(user_id: str) -> dict[str, bool]:
    """date -> True (eating out) or False (not, whatever the calendar says)."""
    return dict(get_store().get(user_id).eating_out or {})


def mark(user_id: str, on: date, eating_out: bool) -> None:
    store = get_store()
    settings = store.get(user_id)
    found = {**(settings.eating_out or {}), on.isoformat(): eating_out}
    settings.eating_out = dict(sorted(found.items())[-KEEP:])
    store.save(settings)
