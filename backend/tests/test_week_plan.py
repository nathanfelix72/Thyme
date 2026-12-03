"""The Plan page's calendar layer: the week's evenings, the AI-model check, and reviewing the shop planner's plan
(budget, fit, calendar events). Google, Kroger and the planner are all faked."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from test_busy_days import MON, USER, cal, hit, save, at  # noqa: F401  (fixtures + helpers)
from test_budget import _clean_cache, kroger, match  # noqa: F401  (fixtures)

from app.modules.calendar import google_client, week_plan
from app.modules.settings.store import get_store

SUN = MON - timedelta(days=1)  # the week starts on Sunday: day 1
TZ = "America/Boise"
SLOW = dict(minutes=360, styles=["slow_cooker"], hands_on=20)


def day_of(offset):
    return SUN + timedelta(days=offset)


def meal(day, recipe_id, meal="dinner", **kw):
    return {"day": day, "meal": meal, "recipe_id": recipe_id, **kw}


def review(client, meals, **kw):
    body = {"start_date": SUN.isoformat(), "timezone_name": TZ, "servings": 4, "meals": meals, **kw}
    res = client.post("/api/plan/review", json=body)
    assert res.status_code == 200, res.text
    return res.json()


def week(client):
    res = client.get(f"/api/plan/week?start={SUN.isoformat()}&timezone_name={TZ}")
    assert res.status_code == 200
    return res.json()


# ---- the week strip ---------------------------------------------------------------------------------------------


def test_each_evening_is_open_some_busy_or_eating_out(client, cal):
    cal.busy[day_of(2)] = [("16:00", "17:20")]  # Tuesday: 16:00-17:20 busy, 25 minutes free before dinner
    cal.busy[day_of(3)] = [("16:00", "17:45")]  # Wednesday: nothing left once the buffer is counted
    cal.busy[day_of(4)] = [("15:00", "21:00")]  # Thursday: an event covers the whole evening
    days = {d["date"]: d for d in week(client)["days"]}
    sunday, monday = days[SUN.isoformat()], days[MON.isoformat()]
    assert (sunday["label"], sunday["free_minutes"]) == ("open", 120)  # 4-6 PM, nothing on
    assert days[day_of(2).isoformat()]["label"] == "some" and days[day_of(2).isoformat()]["free_minutes"] == 25
    assert days[day_of(3).isoformat()]["label"] == "busy" and days[day_of(3).isoformat()]["free_minutes"] == 0
    assert days[day_of(4).isoformat()]["label"] == "eating_out"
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


# ---- the AI-model check -------------------------------------------------------------------------------------------


def test_ai_status_by_provider(client):
    store = get_store()

    def with_(**changes):
        s = store.get(USER)
        for k, v in changes.items():
            setattr(s, k, v)
        store.save(s)
        return week_plan.ai_status(USER)

    assert with_(provider="ollama")["ready"] is True  # runs on this computer
    assert with_(provider="anthropic", anthropic_api_key=None) == {"ready": False, "provider": "anthropic", "message": "Planning needs an AI model. Set one up in AI settings."}
    assert with_(provider="anthropic", anthropic_api_key="sk-x")["ready"] is True
    assert with_(provider="openai", openai_api_key=None)["ready"] is False
    assert with_(provider="openai", openai_api_key="sk-y")["ready"] is True
    s = store.get(USER)
    s.provider, s.task_providers = "anthropic", {"shop_agent": "openai"}  # a per-task override wins
    store.save(s)
    assert week_plan.ai_status(USER)["provider"] == "openai"


def test_the_aws_server_has_no_ollama():
    from types import SimpleNamespace

    settings = SimpleNamespace(provider_for=lambda task: "ollama", anthropic_api_key=None, openai_api_key=None)
    assert week_plan.ai_ready(settings, aws=False) is True
    assert week_plan.ai_ready(settings, aws=True) is False


# ---- reviewing a plan: cost ----------------------------------------------------------------------------------------


@pytest.fixture()
def priced(kroger):
    for term, price in {"chicken breast": 10.0, "cheddar cheese": 5.0, "olive oil": 6.0}.items():
        kroger.by_term[term] = [match(term, regular=price)]
    save("z", "Chicken Bake", ingredients=["chicken_breast", "cheddar_cheese", "olive_oil"], servings=4)
    return kroger


def test_the_budget_estimate_uses_the_plans_servings_as_the_household(client, cal, priced):
    four = review(client, [meal(2, "z")], servings=4)["budget"]
    six = review(client, [meal(2, "z")], servings=6)["budget"]  # 1.5x: bulk ingredients buy two packages
    assert four["status"] == "ok" and four["estimated_total"] == 21.0
    assert six["estimated_total"] == 36.0
    lines = {g["name"]: g["multiplier"] for g in six["grocery"]}
    assert lines == {"chicken_breast": 2, "cheddar_cheese": 2, "olive_oil": 1}


def test_cost_and_the_budget_meter_numbers(client, cal, priced):
    out = review(client, [meal(2, "z")], budget=20)
    assert out["budget"]["budget"] == 20 and out["budget"]["over_by"] == 1.0 and out["budget"]["state"] == "red"
    assert out["meals"][0]["cost"] == 21.0 and out["meals"][0]["recipe_id"] == "z"


def test_a_bigger_batch_is_priced_as_a_double_batch(client, cal, priced):
    assert review(client, [meal(2, "z", batches=2.0)])["budget"]["estimated_total"] == 36.0  # 10x2 + 5x2 + 6
    assert review(client, [meal(2, "z", batches=1.0)])["budget"]["estimated_total"] == 21.0


def test_eating_leftovers_costs_nothing_extra_and_has_no_event(client, cal, priced):
    out = review(client, [meal(2, "z", batches=2.0), meal(3, "z", leftovers_from_day=2)])
    assert out["budget"]["estimated_total"] == 36.0
    assert [m["leftovers"] for m in out["meals"]] == [False, True]
    assert [e["date"] for e in out["events"]] == [day_of(1).isoformat()]  # only the day that is cooked gets an event


def test_cost_degrades_to_unavailable_without_a_store_but_the_rest_still_works(client, cal):
    save("q", "Wraps", minutes=15)
    out = review(client, [meal(2, "q")])
    assert out["budget"]["status"] == "unavailable" and out["budget"]["reason"] in ("no_store", "not_configured")
    assert out["meals"][0]["cost"] is None and len(out["events"]) == 1


# ---- reviewing a plan: fit and events ---------------------------------------------------------------------------------


def test_a_dinner_that_fits_gets_a_cook_event_ending_at_dinner_time(client, cal):
    save("q", "Chicken Wraps", minutes=30)
    out = review(client, [meal(2, "q")])
    [event] = out["events"]
    assert (event["role"], event["event_type"], event["meal_name"], event["recipe_id"]) == ("cook", "cooking", "Chicken Wraps", "q")
    assert event["title"] is None  # the calendar names it "Cook: Chicken Wraps"
    assert datetime.fromisoformat(event["end"]) == at(day_of(1), "18:00") and datetime.fromisoformat(event["end"]) - datetime.fromisoformat(event["start"]) == timedelta(minutes=30)
    assert out["meals"][0]["fits"] is True and out["skipped"] == [] and out["misfits"] == []


def test_a_dinner_that_does_not_fit_is_flagged_and_left_off_the_calendar(client, cal):
    save("q", "Lasagna", minutes=90)
    cal.busy[day_of(1)] = [("16:00", "17:20")]  # 25 minutes free
    out = review(client, [meal(2, "q")])
    assert out["events"] == [] and out["meals"][0]["fits"] is False and out["meals"][0]["free_minutes"] == 25
    assert out["misfits"] == [{"day": 2, "date": day_of(1).isoformat(), "title": "Lasagna", "minutes": 90, "free_minutes": 25}]
    assert "No time to cook it that night (90 min needed, 25 free)" in out["skipped"][0]["reason"]


def test_a_busy_night_gets_a_prep_reminder_for_a_slow_cooker_recipe(client, cal):
    save("sc", "Slow Cooker Chili", **SLOW)
    cal.busy[day_of(1)] = [("13:00", "20:00")]
    out = review(client, [meal(2, "sc")])
    [prep] = out["events"]
    assert (prep["role"], prep["event_type"], prep["title"]) == ("prep", "prep", "Prep Slow Cooker Chili (20 min)")
    assert prep["serves_date"] == day_of(1).isoformat() and datetime.fromisoformat(prep["end"]) <= at(day_of(1), "12:45")
    assert out["meals"][0]["prep_reminder"] is True and out["misfits"] == []


def test_make_ahead_preps_the_day_before(client, cal):
    save("ma", "Chicken Casserole", minutes=90, styles=["make_ahead"], hands_on=20)  # too long for the hour free that night
    cal.busy[day_of(1)] = [("06:00", "16:45")]  # free again from 17:00: a reheat window on the day
    out = review(client, [meal(2, "ma")])
    assert [(e["role"], e["event_type"]) for e in out["events"]] == [("prep", "prep"), ("finish", "cooking")]
    assert out["events"][0]["date"] == SUN.isoformat()  # prepped the day before


def test_events_for_the_week_do_not_overlap_each_other(client, cal):
    save("sc", "Slow Cooker Chili", **SLOW)
    save("q", "Wraps", minutes=30)
    cal.busy[day_of(1)] = [("13:00", "20:00")]
    out = review(client, [meal(1, "q"), meal(2, "sc"), meal(3, "q")])
    spans = sorted((e["start"], e["end"]) for e in out["events"])
    assert len(spans) == 3 and all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_a_day_that_already_has_a_thyme_meal_is_skipped(client, cal, monkeypatch):
    save("q", "Wraps", minutes=30)
    existing = [{"meal_name": "Tacos", "start": at(day_of(1), "17:00").isoformat(), "end": at(day_of(1), "17:40").isoformat(), "event_type": "cooking"}]
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: existing)
    out = review(client, [meal(2, "q"), meal(3, "q")])
    assert [e["date"] for e in out["events"]] == [day_of(2).isoformat()]
    assert out["skipped"][0]["date"] == day_of(1).isoformat() and "already has a Thyme meal" in out["skipped"][0]["reason"]


def test_lunches_and_breakfasts_are_reviewed_but_never_get_events(client, cal):
    save("q", "Wraps", minutes=30)
    out = review(client, [meal(2, "q", "breakfast"), meal(2, "q", "lunch"), meal(2, "q", "dinner")])
    assert [m["meal"] for m in out["meals"]] == ["breakfast", "lunch", "dinner"] and len(out["events"]) == 1


def test_without_a_calendar_there_are_no_events_but_cost_still_works(client, cal, priced):
    store = get_store()
    s = store.get(USER)
    s.google_refresh_token = None
    store.save(s)
    out = review(client, [meal(2, "z")])
    assert out["calendar_connected"] is False and out["events"] == [] and out["meals"][0]["fits"] is None
    assert out["budget"]["status"] == "ok"


def test_a_recipe_with_no_time_assumes_forty_five_minutes(client, cal):
    save("n", "Mystery Stew", minutes=None)
    out = review(client, [meal(2, "n")])
    [event] = out["events"]
    assert datetime.fromisoformat(event["end"]) - datetime.fromisoformat(event["start"]) == timedelta(minutes=week_plan.DEFAULT_COOK_MINUTES)


def test_a_recipe_that_isnt_in_your_library_is_reviewed_without_failing(client, cal):
    out = review(client, [meal(2, "ghost", title="Gone")])
    assert out["meals"][0]["title"] == "Gone" and out["events"] == []


def test_review_validation(client):
    base = {"start_date": SUN.isoformat(), "timezone_name": TZ}
    assert client.post("/api/plan/review", json={**base, "meals": []}).status_code == 422
    assert client.post("/api/plan/review", json={**base, "meals": [{"day": 0, "meal": "dinner", "recipe_id": "x"}]}).status_code == 422
    assert client.post("/api/plan/review", json={**base, "meals": [{"day": 1, "meal": "brunch", "recipe_id": "x"}]}).status_code == 422
    assert client.post("/api/plan/review", json={**base, "timezone_name": "Mars/Base", "meals": [{"day": 1, "meal": "dinner", "recipe_id": "x"}]}).status_code == 400
