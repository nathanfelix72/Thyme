"""Meals Thyme keeps that aren't calendar events: lunches, and no-cook or leftover dinners. Stored with the
user's settings (no new table), shown on the week view and counted in the week's groceries."""

from __future__ import annotations

from datetime import date
from typing import Any

from app.modules.settings.store import get_store

KEEP = 120  # the most recent ones; older weeks drop off


def all_for(user_id: str) -> list[dict[str, Any]]:
    return list(get_store().get(user_id).plan_extras or [])


def between(user_id: str, first: date, last: date) -> list[dict[str, Any]]:
    return [e for e in all_for(user_id) if first.isoformat() <= e["date"] <= last.isoformat()]


def save(user_id: str, items: list[dict[str, Any]]) -> None:
    """Replace whatever those days already had in the same slot."""
    store = get_store()
    settings = store.get(user_id)
    taken = {(i["date"], i["slot"]) for i in items}
    kept = [e for e in settings.plan_extras or [] if (e["date"], e["slot"]) not in taken]
    settings.plan_extras = sorted(kept + items, key=lambda e: (e["date"], e["slot"]))[-KEEP:]
    store.save(settings)


def clear_from(user_id: str, first: date) -> int:
    store = get_store()
    settings = store.get(user_id)
    kept = [e for e in settings.plan_extras or [] if e["date"] < first.isoformat()]
    removed = len(settings.plan_extras or []) - len(kept)
    if removed:
        settings.plan_extras = kept
        store.save(settings)
    return removed
