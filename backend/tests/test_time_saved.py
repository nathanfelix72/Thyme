"""The time-saved stat: the calculation, the per-user log, and that nothing shows without an approved plan."""

from __future__ import annotations

from datetime import date

import pytest

from app.modules.budget import timesaved
from app.modules.budget.timesaved import (
    ASSUMPTIONS,
    MINUTES_FOR_GROCERY_LIST,
    MINUTES_FOR_PRICE_CHECK,
    MINUTES_PER_MEAL_CHOICE,
    LocalPlanningSessionStore,
    PlanningSession,
)

USER = "local-dev"


def body(**over):
    base = {"client_id": "plan-aaaa-0001", "meals_planned": 5, "seconds_taken": 240, "first_meal_date": "2030-03-05",
            "approved_on": "2030-03-02", "priced": True}
    return {**base, **over}


# ---- the calculation -----------------------------------------------------------------------


def test_the_constants_are_the_documented_ones():
    assert (MINUTES_PER_MEAL_CHOICE, MINUTES_FOR_GROCERY_LIST, MINUTES_FOR_PRICE_CHECK) == (10, 15, 5)
    assert [a["minutes"] for a in ASSUMPTIONS] == [10, 15, 5]


def test_baseline_is_meals_plus_list_plus_price_check_when_priced():
    assert timesaved.baseline_minutes(5, priced=True) == 5 * 10 + 15 + 5
    assert timesaved.baseline_minutes(5, priced=False) == 5 * 10 + 15
    assert timesaved.baseline_minutes(1, priced=False) == 25


def test_minutes_saved_is_baseline_minus_actual_and_never_negative():
    assert timesaved.minutes_saved(5, 240, priced=True) == 70 - 4  # 4 minutes of planning
    assert timesaved.minutes_saved(5, 120, priced=False) == 65 - 2  # two minutes of planning, no price check
    assert timesaved.minutes_saved(1, 60 * 60, priced=False) == 0  # an hour on one dinner: nothing saved, never negative
    assert timesaved.minutes_saved(7, 0, priced=True) == 90


def test_new_session_records_everything_for_the_log():
    s = timesaved.new_session("plan-1", meals_planned=5, seconds_taken=240, priced=True,
                              first_meal_date=date(2030, 3, 6), approved_on=date(2030, 3, 2))
    assert (s.meals_planned, s.seconds_taken, s.priced, s.baseline_minutes, s.minutes_saved) == (5, 240.0, True, 70, 66)
    assert s.minutes_planned == 4.0
    assert s.week_start == "2030-03-04"  # the Monday before Wednesday 6 March 2030
    assert s.approved_on == "2030-03-02"


def test_absurd_durations_are_clamped():
    s = timesaved.new_session("p", meals_planned=3, seconds_taken=10**9, priced=False,
                              first_meal_date=date(2030, 3, 6), approved_on=date(2030, 3, 2))
    assert s.seconds_taken == timesaved.MAX_SECONDS and s.minutes_saved == 0


# ---- logging ------------------------------------------------------------------------------------


def session(sid, **kw):
    base = dict(meals_planned=4, seconds_taken=120, priced=False, first_meal_date=date(2030, 3, 5), approved_on=date(2030, 3, 2))
    return timesaved.new_session(sid, **{**base, **kw})


def test_sessions_are_logged_per_user_and_retries_do_not_double_count(tmp_data):
    store = LocalPlanningSessionStore()
    store.add("alice", session("p1"))
    store.add("alice", session("p1", seconds_taken=300))  # same plan again: replaced, not added
    store.add("alice", session("p2"))
    store.add("bob", session("p3"))
    assert [s.session_id for s in store.list_for_user("alice")] == ["p1", "p2"]
    assert store.list_for_user("alice")[0].seconds_taken == 300
    assert [s.session_id for s in store.list_for_user("bob")] == ["p3"]
    assert store.list_for_user("nobody") == []


def test_the_log_is_capped(tmp_data, monkeypatch):
    monkeypatch.setattr(timesaved, "MAX_SESSIONS_PER_USER", 3)
    store = LocalPlanningSessionStore()
    for i in range(5):
        store.add("u", session(f"p{i}"))
    assert [s.session_id for s in store.list_for_user("u")] == ["p2", "p3", "p4"]


def test_a_corrupt_log_reads_as_empty(tmp_data):
    store = LocalPlanningSessionStore()
    store._path("u").write_text("{not json", encoding="utf-8")
    assert store.list_for_user("u") == []


def test_store_selection(tmp_data, monkeypatch):
    from app.modules.shared import config

    assert isinstance(timesaved.get_planning_session_store(), LocalPlanningSessionStore)
    monkeypatch.setattr(config, "MONGO_URI", "mongodb://example")
    monkeypatch.setattr(timesaved, "_mongo_collection", lambda: object())
    assert isinstance(timesaved.get_planning_session_store(), timesaved.MongoPlanningSessionStore)


# ---- the API ----------------------------------------------------------------------------------------


def test_posting_a_session_logs_it_and_returns_the_numbers(client):
    res = client.post("/api/budget/planning-sessions", json=body())
    assert res.status_code == 201
    data = res.json()
    assert data["minutes_planned"] == 4.0 and data["baseline_minutes"] == 70 and data["minutes_saved"] == 66
    assert [a["minutes"] for a in data["assumptions"]] == [10, 15, 5]
    assert len(timesaved.get_planning_session_store().list_for_user(USER)) == 1
    client.post("/api/budget/planning-sessions", json=body())  # a retry
    assert len(timesaved.get_planning_session_store().list_for_user(USER)) == 1


@pytest.mark.parametrize("bad", [
    {"meals_planned": 0}, {"meals_planned": 40}, {"seconds_taken": -1}, {"seconds_taken": 10**7},
    {"client_id": "x"}, {"client_id": "has spaces in it!"}, {"approved_on": "tomorrow"},
])
def test_bad_sessions_are_rejected(client, bad):
    assert client.post("/api/budget/planning-sessions", json=body(**bad)).status_code == 422
    assert timesaved.get_planning_session_store().list_for_user(USER) == []


def test_month_totals(client):
    client.post("/api/budget/planning-sessions", json=body(client_id="plan-0000001", meals_planned=5, seconds_taken=240))
    client.post("/api/budget/planning-sessions", json=body(client_id="plan-0000002", meals_planned=3, seconds_taken=120, priced=False, approved_on="2030-03-20"))
    client.post("/api/budget/planning-sessions", json=body(client_id="plan-0000003", approved_on="2030-04-01"))  # a different month
    march = client.get("/api/budget/time-saved?month=2030-03").json()
    assert march["month"] == "2030-03" and march["sessions"] == 2 and march["meals_planned"] == 8
    assert march["minutes_planned"] == 6.0
    assert march["minutes_saved"] == 66 + (45 - 2)
    assert client.get("/api/budget/time-saved?month=2030-04").json()["sessions"] == 1
    assert client.get("/api/budget/time-saved?month=2029-01").json()["sessions"] == 0


def test_month_totals_are_per_user(client):
    timesaved.get_planning_session_store().add("someone-else", session("p9"))
    assert client.get("/api/budget/time-saved?month=2030-03").json()["sessions"] == 0


def test_a_bad_month_is_rejected(client):
    assert client.get("/api/budget/time-saved?month=March").status_code == 400


def test_nothing_is_reported_without_an_approved_plan(client):
    """No logged session -> no totals, and the week view has no time_saved at all."""
    assert client.get("/api/budget/time-saved?month=2030-03").json()["minutes_saved"] == 0
    week = client.get("/api/budget/week?start=2030-03-03").json()
    assert week["time_saved"] is None


def test_the_week_view_reports_the_plan_approved_for_that_week(client):
    client.post("/api/budget/planning-sessions", json=body())  # first meal Tue 5 Mar -> week of Mon 4 Mar
    week = client.get("/api/budget/week?start=2030-03-04").json()
    assert week["time_saved"]["sessions"] == 1 and week["time_saved"]["minutes_planned"] == 4.0
    assert week["time_saved"]["minutes_saved"] == 66
    other = client.get("/api/budget/week?start=2030-03-11").json()
    assert other["time_saved"] is None


def test_a_record_saved_under_the_old_sunday_week_still_counts(client):
    old = session("old-plan").model_copy(update={"week_start": "2030-03-03"})
    store = timesaved.get_planning_session_store()
    store.add("u", old)
    assert timesaved.week_summary("u", "2030-03-04", store)["sessions"] == 1
    assert timesaved.week_summary("u", "2030-03-11", store) is None
