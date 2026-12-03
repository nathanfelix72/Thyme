"""The Plan page's week strip: each evening's free time and the page's defaults. Google is faked."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from test_busy_days import MON, USER, cal  # noqa: F401  (fixtures + helpers)

from app.modules.calendar import eating_out, google_client, week_plan
from app.modules.settings.store import get_store

SUN = MON - timedelta(days=1)  # the week starts on Sunday: day 1
TZ = "America/Boise"


def day_of(offset):
    return SUN + timedelta(days=offset)


def week(client):
    res = client.get(f"/api/plan/week?start={SUN.isoformat()}&timezone_name={TZ}")
    assert res.status_code == 200
    return res.json()


# ---- the week strip ---------------------------------------------------------------------------------------------


def test_each_evening_is_open_some_busy_and_an_event_alone_is_not_eating_out(client, cal):
    cal.busy[day_of(2)] = [("16:00", "17:20")]  # Tuesday: 16:00-17:20 busy, 25 minutes free before dinner
    cal.busy[day_of(3)] = [("16:00", "17:45")]  # Wednesday: nothing left once the buffer is counted
    cal.busy[day_of(4)] = [("15:00", "21:00")]  # Thursday: an event covers the whole evening
    days = {d["date"]: d for d in week(client)["days"]}
    sunday, monday = days[SUN.isoformat()], days[MON.isoformat()]
    assert (sunday["label"], sunday["free_minutes"]) == ("open", 120)  # 4-6 PM, nothing on
    assert days[day_of(2).isoformat()]["label"] == "some" and days[day_of(2).isoformat()]["free_minutes"] == 25
    assert days[day_of(3).isoformat()]["label"] == "busy" and days[day_of(3).isoformat()]["free_minutes"] == 0
    assert days[day_of(4).isoformat()]["label"] == "busy" and days[day_of(4).isoformat()]["eating_out"] is None
    assert [(t["start"][11:16], t["end"][11:16]) for t in days[day_of(4).isoformat()]["busy_times"]] == [("15:00", "21:00")]
    assert sunday["busy_times"] == []
    assert monday["label"] == "open" and len(days) == 7


def test_the_evening_ends_at_the_users_usual_dinner_time(client, cal):
    assert client.put("/api/settings", json={"dinner_time": "19:30"}).status_code == 200
    body = week(client)
    assert body["dinner_time"] == "19:30" and body["days"][1]["free_minutes"] == 210


def test_without_a_calendar_the_strip_has_no_busy_info(client, cal):
    store = get_store()
    s = store.get(USER)
    s.google_refresh_token = None
    store.save(s)
    body = week(client)
    assert body["calendar_connected"] is False
    assert {d["label"] for d in body["days"]} == {"unknown"} and all(d["free_minutes"] is None for d in body["days"])


def test_past_days_are_marked_past(client, cal):
    body = client.get(f"/api/plan/week?start=2020-01-05&timezone_name={TZ}").json()
    assert {d["label"] for d in body["days"]} == {"past"}


def test_the_prompt_boxes_defaults_come_from_saved_settings(client, cal):
    from app.modules.budget.schemas import BudgetSettings
    from app.modules.budget.store import get_budget_store

    client.put("/api/settings", json={"default_servings": 6, "shopping_preference": "best_deal", "allergies": ["peanut"]})
    get_budget_store().put(USER, BudgetSettings(amount=433, period="monthly"))
    d = week(client)["defaults"]
    assert d == {"household": 6, "weekly_budget": 100.0, "shopping_preference": "best_deal", "allergies": ["peanut"]}


def test_a_bad_time_zone_is_refused(client):
    assert client.get(f"/api/plan/week?start={SUN.isoformat()}&timezone_name=Mars/Base").status_code == 400


def test_dinners_already_on_the_calendar_are_listed_by_the_night_they_serve(client, cal, monkeypatch):
    def events(token, *, start, end, include_prep=False):
        return [{"meal_name": "Tacos", "start": f"{day_of(2).isoformat()}T17:30:00-07:00", "serves_date": None},
                {"meal_name": "Chili", "start": f"{day_of(3).isoformat()}T12:00:00-07:00", "serves_date": day_of(4).isoformat()}]

    monkeypatch.setattr(google_client, "list_thyme_cooking_events", events)
    days = {d["date"]: d["dinner"] for d in week(client)["days"]}
    assert days[day_of(2).isoformat()] == "Tacos" and days[day_of(4).isoformat()] == "Chili" and days[day_of(3).isoformat()] is None


def test_thyme_events_do_not_make_an_evening_busy(monkeypatch):
    def item(start, end, **more):
        return {"start": {"dateTime": f"2030-03-04T{start}:00-07:00"}, "end": {"dateTime": f"2030-03-04T{end}:00-07:00"}, **more}

    items = [item("17:30", "17:45", extendedProperties={"private": {"source": "thyme", "event_type": "cooking"}}),
             item("16:00", "16:30", extendedProperties={"private": {"source": "thyme", "event_type": "prep"}}),
             item("18:00", "23:00"), item("16:00", "18:00", transparency="transparent")]
    asked = []

    class Response:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class Client:
        def __init__(self, **_):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def get(self, url, **_):
            return Response({"timeZone": "America/Boise", "items": items})

        def post(self, url, **kw):
            asked.extend(c["id"] for c in kw["json"]["items"])
            return Response({"calendars": {c["id"]: {"busy": []} for c in kw["json"]["items"]}})

    monkeypatch.setattr(google_client.httpx, "Client", Client)
    monkeypatch.setattr(google_client, "refresh_access_token", lambda t: "at")
    monkeypatch.setattr(google_client, "fetch_user_email", lambda t: "me@x.test")
    monkeypatch.setattr(google_client, "_list_calendars", lambda *a: [{"id": "me@x.test"}, {"id": "work"}])
    start = datetime.fromisoformat("2030-03-04T15:45:00-07:00")
    busy = google_client.list_busy_windows("rt", start=start, end=start + timedelta(hours=3), include_primary=True, ignore_thyme=True)
    assert [(w.start.hour, w.end.hour) for w in busy] == [(18, 23)]  # only the real, busy event
    assert asked == ["work"]  # the primary calendar isn't asked for free/busy


def test_meals_that_cannot_be_read_are_not_reported_as_none(client, cal, monkeypatch):
    assert week(client)["events_loaded"] is True

    def down(*_, **__):
        raise RuntimeError("Google is down")

    monkeypatch.setattr(google_client, "list_thyme_cooking_events", down)
    assert week(client)["events_loaded"] is False


@pytest.mark.parametrize("title, out", [
    ("Dinner at Mom's", True), ("Sunday Dinner", True), ("DATE NIGHT!!!!!!!", True), ("Ward potluck", True),
    ("Birthday party", True), ("ETHAN CLASS", False), ("Cook dinner for the neighbors", False), ("Dinner prep", False),
])
def test_only_a_clear_meal_out_title_means_eating_out(title, out):
    assert eating_out.is_meal_out(title) is out


def test_marking_and_undoing_eating_out(client, cal):
    on = day_of(2).isoformat()
    day = lambda: week(client)["days"][2]  # noqa: E731
    assert day()["label"] == "open"
    assert client.post("/api/plan/eating-out", json={"date": on, "eating_out": True}).status_code == 200
    assert day()["label"] == "eating_out" and day()["eating_out"] == {"by": "you", "title": None}
    client.post("/api/plan/eating-out", json={"date": on, "eating_out": False})
    assert day()["label"] == "open" and day()["eating_out"] is None


def test_undo_also_overrides_what_the_calendar_suggests(client, cal):
    cal.busy[day_of(2)] = [("17:00", "19:00")]
    cal.titles[day_of(2)] = [("Birthday party", "17:00", "19:00")]
    assert week(client)["days"][2]["label"] == "eating_out"
    client.post("/api/plan/eating-out", json={"date": day_of(2).isoformat(), "eating_out": False})
    assert week(client)["days"][2]["label"] != "eating_out"


def test_an_event_over_dinner_time_reads_busy_even_with_time_to_cook_first(client, cal):
    cal.busy[day_of(2)] = [("18:00", "19:00")]
    day = week(client)["days"][2]
    assert (day["label"], day["free_minutes"] >= 60, day["room_near_dinner"], len(day["busy_times"])) == ("busy", True, True, 1)
