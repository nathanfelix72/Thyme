"""Clearing upcoming plans: the Thyme meal and prep events that haven't started yet. Only events Thyme itself
tagged are ever listed or deleted; everything else on the calendar is left alone."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.calendar import google_client
from app.modules.settings.store import get_store

log = logging.getLogger("thyme.upcoming")

LOOK_AHEAD_DAYS = 92


class CalendarNotConnected(Exception):
    pass


def _token(user_id: str) -> str:
    token = get_store().get(user_id).google_refresh_token
    if not token:
        raise CalendarNotConnected
    return token


def upcoming(user_id: str, timezone_name: str) -> list[dict[str, Any]]:
    """Soonest first."""
    now = datetime.now(timezone.utc)
    zone = ZoneInfo(timezone_name)
    events = google_client.list_thyme_cooking_events(
        _token(user_id), start=now, end=now + timedelta(days=LOOK_AHEAD_DAYS), include_prep=True)
    return [
        {"event_id": e["event_id"], "title": e["title"], "start": e["start"], "event_type": e.get("event_type") or "cooking",
         "date": datetime.fromisoformat(e["start"]).astimezone(zone).date().isoformat()}
        for e in events
        if e.get("event_id") and datetime.fromisoformat(e["start"]) > now
    ]


def clear(user_id: str, timezone_name: str, event_ids: list[str]) -> dict[str, Any]:
    """Delete the events the person was shown. Anything that isn't an upcoming Thyme event is ignored."""
    token = _token(user_id)
    wanted = set(event_ids)
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for event in upcoming(user_id, timezone_name):
        if event["event_id"] not in wanted:
            continue
        try:
            google_client.delete_cooking_event(token, event["event_id"])
        except Exception:  # noqa: BLE001 - report it and carry on with the rest
            log.warning("could not delete a Thyme event", exc_info=True)
            failed.append({"event_id": event["event_id"], "title": event["title"], "date": event["date"]})
        else:
            deleted.append(event["event_id"])
    return {"deleted": deleted, "failed": failed}
