""""Clear upcoming plans": only Thyme events that haven't started are listed or deleted. Google is faked."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from test_busy_days import USER, cal  # noqa: F401  (fixtures)

from app.modules.calendar import google_client
from app.modules.settings.store import get_store


def event(event_id, hours, kind="cooking"):
    start = datetime.now(timezone.utc) + timedelta(hours=hours)
    return {"event_id": event_id, "title": f"Cook: {event_id}", "meal_name": event_id, "event_type": kind,
            "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat()}


@pytest.fixture()
def calendar(cal, monkeypatch):
    events = [event("now-cooking", -0.5), event("tomorrow", 24), event("prep", 30, "prep"), event("stuck", 48)]
    deleted = []

    def delete(token, event_id):
        if event_id == "stuck":
            raise RuntimeError("Google said no")
        deleted.append(event_id)

    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: [e for e in events if e["event_id"] not in deleted])
    monkeypatch.setattr(google_client, "delete_cooking_event", delete)
    return deleted


def ids(client):
    return [e["event_id"] for e in client.get("/api/plan/upcoming?timezone_name=America/Boise").json()["events"]]


def test_only_events_that_havent_started_are_listed(client, calendar):
    assert ids(client) == ["tomorrow", "prep", "stuck"]


def test_clearing_deletes_what_was_shown_and_names_what_failed(client, calendar):
    body = {"timezone_name": "America/Boise", "event_ids": ["tomorrow", "stuck", "now-cooking", "someone-elses"]}
    result = client.post("/api/plan/upcoming/clear", json=body).json()
    assert result["deleted"] == ["tomorrow"] and calendar == ["tomorrow"]  # never the started one or an unknown id
    assert [f["event_id"] for f in result["failed"]] == ["stuck"]
    assert ids(client) == ["prep", "stuck"]  # what wasn't ticked stays


def test_without_a_calendar_nothing_happens(client, calendar):
    store = get_store()
    settings = store.get(USER)
    settings.google_refresh_token = None
    store.save(settings)
    assert client.get("/api/plan/upcoming").status_code == 400
    assert client.post("/api/plan/upcoming/clear", json={"event_ids": ["tomorrow"]}).status_code == 400
    assert calendar == []
