"""The Plan page's hard settings on /api/calendar/chat, per-day wishes, and "swap for something different".
Google, search and the model are faked; the planner is the real one."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from test_busy_days import MON, TUE, TZ, USER, WED, cal, hhmm, hit, meal, save  # noqa: F401  (fixtures + helpers)

from app.modules.calendar import agent, plan_settings
from app.modules.calendar.agent import AgentDecision, ChatMessage, _PLAN_MARKER, run_agent
from app.modules.calendar.schemas import PlanSettings

FRI = MON + timedelta(days=4)


def library(cal, count=8):
    for i in range(count):
        save(f"r{i}", f"Dinner {i}")
        cal.hits.append(hit(f"r{i}", f"Dinner {i}", score=0.9 - i / 100))


def settings(*offsets, **kw):
    return PlanSettings(dates=[MON + timedelta(days=i) for i in offsets], **kw)


def history(plan):
    return [ChatMessage(role="assistant", content=_PLAN_MARKER + json.dumps({k: v for k, v in plan.items() if k != "budget"}))]


def model_says(monkeypatch, **decision):
    monkeypatch.setattr(agent, "get_agent_model", lambda user: object())
    monkeypatch.setattr(agent, "interpret_request", lambda **kw: AgentDecision(**decision))


@pytest.mark.parametrize("text, expected", [
    ("Dinners Monday to Friday for 4, something light Tuesday", {"Tuesday": "light"}),
    ("Tuesday should be quick", {"Tuesday": "quick"}),
    ("a vegetarian dinner on Thursday", {"Thursday": "vegetarian"}),
    ("something with chicken on Friday", {"Friday": "chicken"}),
    ("Dinners Monday to Friday", {}),
])
def test_a_wish_for_one_day_is_read_from_the_prompt(text, expected):
    assert plan_settings.day_requests(text) == expected


def test_the_models_dates_are_replaced_by_the_pages_days(cal, monkeypatch):
    library(cal)
    # the model guessed the wrong start and length, as small local models do
    model_says(monkeypatch, action="generate_plan", start_date=FRI, days=5, query="light dinner main course")
    result = run_agent(USER, "Dinners Monday to Wednesday for 6, something light Tuesday", TZ, [], settings(0, 1, 2, servings=6))
    plan = result["data"]
    assert [m["date"] for m in plan["meals"]] == [(MON + timedelta(days=i)).isoformat() for i in range(3)]
    assert plan["servings"] == 6
    assert plan["day_preferences"] == {TUE.isoformat(): {"query": "light dinner main course"}}
    assert plan["planning_preferences"]["query"] == "dinner main course"  # "light" is Tuesday's alone


def test_days_can_have_gaps_and_the_budget_travels_with_the_draft(cal, monkeypatch):
    library(cal)
    result = run_agent(USER, "Plan my dinners", TZ, [], settings(0, 2, budget=75))  # needs no model
    plan = result["data"]
    assert [m["date"] for m in plan["meals"]] == [MON.isoformat(), (MON + timedelta(days=2)).isoformat()]
    assert plan["budget_cap"] == 75


def test_past_days_are_refused(cal):
    result = run_agent(USER, "Plan my dinners", TZ, [], PlanSettings(dates=["2020-01-06"]))
    assert result["action"] == "respond" and "passed" in result["message"]


def test_swap_for_something_different_never_returns_the_same_meal(cal):
    library(cal)
    plan = run_agent(USER, "Plan my dinners", TZ, [], settings(0, 1, 2))["data"]
    seen = {meal(plan, TUE)["recipe_id"]}
    others = [m["recipe_id"] for m in plan["meals"] if m["date"] != TUE.isoformat()]
    for _ in range(2):
        result = run_agent(USER, "Swap Tuesday's dinner for something different", TZ, history(plan))
        assert result["decision"]["action"] == "edit_plan"
        plan = result["data"]
        new = meal(plan, TUE)["recipe_id"]
        assert new not in seen and new not in others
        seen.add(new)


def test_the_chat_endpoint_sends_the_plan_page_to_the_planner_agent(client, monkeypatch):
    from app.modules.calendar import agent_plan

    seen = []

    def handle(user_id, message, tz, current, settings):
        seen.append((user_id, message, tz, current, settings.servings))
        return {"message": "Done.", "action": "generate_plan", "decision": {"action": "generate_plan"},
                "data": {"meals": [], "servings": settings.servings}}

    monkeypatch.setattr(agent_plan, "handle", handle)
    body = {"message": "Plan my dinners", "timezone_name": TZ, "history": [],
            "settings": {"dates": [MON.isoformat()], "servings": 2}}
    res = client.post("/api/calendar/chat", json=body)
    assert res.status_code == 200, res.text
    assert res.json()["data"]["servings"] == 2
    assert seen == [(USER, "Plan my dinners", TZ, None, 2)]

    def fails(*args):
        raise agent_plan.PlanFailed("The planner is taking too long. Try again in a minute.")

    monkeypatch.setattr(agent_plan, "handle", fails)
    res = client.post("/api/calendar/chat", json=body)
    assert res.status_code == 200 and res.json()["action"] == "respond"
    assert res.json()["message"] == "The planner is taking too long. Try again in a minute."


def test_opening_the_page_warms_the_planner_up(client, monkeypatch):
    from app.modules.calendar import warmup

    seen = []
    monkeypatch.setattr(warmup, "warm", seen.append)
    assert client.post("/api/plan/warmup").status_code == 202
    assert seen == [USER]


def test_a_model_cannot_change_the_pantry_unless_the_words_do(cal, monkeypatch):
    from app.modules import pantry as pantry_store

    library(cal)
    applied = []
    monkeypatch.setattr(pantry_store, "apply_chat_changes", lambda user, changes: applied.append(changes) or [])
    model_says(monkeypatch, action="generate_plan", include_ingredients=["spinach"], pantry_changes=[{"operation": "remove", "name": "spinach"}])
    plan = run_agent(USER, "Dinners please. Use up the spinach.", TZ, [], settings(0, 1))["data"]
    assert applied == [[]] and plan["planning_preferences"]["include_ingredients"] == []
    run_agent(USER, "Dinners please, we ran out of spinach", TZ, [], settings(0, 1))
    assert applied[-1] == [{"operation": "remove", "name": "spinach"}]


# ---- Customize ------------------------------------------------------------------------------------------------

def test_a_meal_youre_making_stays_put_even_on_a_full_evening(cal):
    library(cal)
    save("mine", "My Lasagna", minutes=90)
    cal.busy[TUE] = [("15:00", "21:00")]
    plan = run_agent(USER, "Plan my dinners", TZ, [], settings(0, 1, 2, fixed=[{"date": TUE, "recipe_id": "mine"}]))["data"]
    tue = meal(plan, TUE)
    assert tue["status"] == "proposed" and tue["recipe_id"] == "mine" and tue["fixed"] and tue["end"].startswith(f"{TUE}T18:00")
    assert [m["recipe_id"] for m in plan["meals"]].count("mine") == 1


def test_the_cook_time_limit_holds_for_the_draft_and_its_swaps(cal):
    for i, minutes in enumerate([60, 25, 70, 20, 15, 90]):
        save(f"r{i}", f"Dinner {i}", minutes=minutes)
        cal.hits.append(hit(f"r{i}", f"Dinner {i}", minutes=minutes, score=0.9 - i / 100))
    plan = run_agent(USER, "Plan my dinners", TZ, [], settings(0, 1, max_minutes=30))["data"]
    assert all(m["duration_minutes"] <= 30 for m in plan["meals"])
    assert plan["planning_preferences"]["max_time_minutes"] == 30
    swapped = run_agent(USER, "Swap Monday's dinner for something different", TZ, history(plan))["data"]
    assert meal(swapped, MON)["duration_minutes"] <= 30


def test_fit_my_calendar_off_ignores_busy_evenings(cal):
    library(cal)
    cal.busy[TUE] = [("15:00", "21:00")]
    assert meal(run_agent(USER, "Plan my dinners", TZ, [], settings(1, aims=["budget"]))["data"], TUE)["status"] == "proposed"
    assert meal(run_agent(USER, "Plan my dinners", TZ, [], settings(1, aims=["calendar"]))["data"], TUE)["status"] != "proposed"


def test_no_leftovers_means_no_leftovers_choice(cal):
    save("a", "Dinner A", minutes=40)
    cal.hits.append(hit("a", "Dinner A"))
    cal.busy[TUE] = [("15:00", "21:00")]
    kinds = lambda plan: {o["kind"] for o in meal(plan, TUE).get("busy_options", [])}
    assert "leftovers" in kinds(run_agent(USER, "Plan my dinners", TZ, [], settings(0, 1))["data"])
    plan = run_agent(USER, "Plan my dinners", TZ, [], settings(0, 1, leftovers=False))["data"]
    assert "leftovers" not in kinds(plan) and plan["no_leftovers"] is True


def test_quick_favorites_and_variety_narrow_what_fits(cal):
    from app.modules.calendar import preferences
    from app.modules.recipes import marks

    save("c1", "Chicken Skillet", minutes=20), save("c2", "Chicken Bake", minutes=20), save("b1", "Beef Tacos", minutes=50)
    options = [{"recipe_id": r, "meal_name": n, "duration_minutes": d} for r, n, d in
               [("c1", "Chicken Skillet", 20), ("c2", "Chicken Bake", 20), ("b1", "Beef Tacos", 50)]]
    pick = lambda aims, used=(): [p["recipe_id"] for p in preferences.narrower(USER, set(aims))(options, set(used))]
    assert pick(["quick"]) == ["c1", "c2"]
    assert pick(["variety"], ["c1"]) == ["b1"]
    assert pick(["favorites"]) == ["c1", "c2", "b1"]  # nothing rated yet: nothing is dropped
    marks.set_rating(USER, "me", "b1", 5)
    assert pick(["favorites"]) == ["b1"]
    assert preferences.narrower(USER, {"calendar", "budget"}) is None


def test_make_it_cheaper_leaves_the_meals_youre_making(cal, monkeypatch):
    from app.modules.budget import plan_edits

    plan = {"meals": [{"date": MON.isoformat(), "status": "proposed", "recipe_id": "a", "fixed": True}]}
    tried = []
    monkeypatch.setattr(plan_edits, "_swap_for_cheaper", lambda *a: tried.append(a) or None)

    class Session:
        def total(self, ids):
            return 100

        def drop_saving(self, recipe_id, ids):
            return 1.0

    assert plan_edits._make_cheaper(USER, plan, TZ, Session(), 10) == [] and tried == []


def test_a_busy_night_button_picks_the_recipe_it_names(cal):
    save("s1", "Slow Cooker Chili", minutes=360, styles=["slow_cooker"], hands_on=20)
    save("s2", "Slow Cooker Stew", minutes=360, styles=["slow_cooker"], hands_on=20)
    cal.busy[TUE] = [("13:00", "20:00")]
    plan = run_agent(USER, "Plan my dinners", TZ, [], settings(1))["data"]
    names = [o["meal_name"] for o in meal(plan, TUE)["busy_options"] if o["kind"] == "slow_cooker"]
    assert len(names) == 2
    for name in (names[1], names[0]):
        plan = run_agent(USER, f"skip Tuesday", TZ, history(plan))["data"]
        plan = run_agent(USER, f"slow cooker for Tuesday ({name})", TZ, history(plan))["data"]
        assert meal(plan, TUE)["meal_name"] == name


def test_a_busy_night_can_go_to_skip_and_back_to_leftovers(cal):
    save("a", "Dinner A", minutes=40)
    cal.hits.append(hit("a", "Dinner A"))
    cal.busy[TUE] = [("06:00", "22:00")]  # booked all day: nothing before or after
    plan = run_agent(USER, "Plan my dinners", TZ, [], settings(0, 1))["data"]
    assert meal(plan, TUE)["plan_mode"] == "leftovers" and meal(plan, MON)["batch"] == "double"
    plan = run_agent(USER, "skip Tuesday", TZ, history(plan))["data"]
    assert meal(plan, TUE)["plan_mode"] == "skip" and "batch" not in meal(plan, MON)
    assert "leftovers" in {o["kind"] for o in meal(plan, TUE)["busy_options"]}
    plan = run_agent(USER, "make Tuesday leftovers", TZ, history(plan))["data"]
    assert meal(plan, TUE)["plan_mode"] == "leftovers" and meal(plan, MON)["batch"] == "double"


def test_warm_up_runs_once_and_never_while_a_plan_is_being_made(monkeypatch):
    from app.modules.calendar import warmup

    loads = []
    monkeypatch.setattr(warmup, "_load", loads.append)
    monkeypatch.setattr(warmup, "_last_warmed", None)
    with warmup.planning():
        warmup.warm(USER)
    assert loads == []
    warmup.warm(USER)
    warmup.warm(USER)  # still warm
    assert loads == [USER]
    monkeypatch.setattr(warmup, "_last_warmed", warmup._last_warmed - warmup.WARM_FOR_SECONDS - 1)
    warmup.warm(USER)
    assert loads == [USER, USER]


def test_the_local_model_stays_loaded_and_its_answers_are_capped(client):
    model = agent.get_agent_model(USER)
    assert model.keep_alive == agent.KEEP_ALIVE and model.num_predict == agent.MAX_ANSWER_TOKENS


# ---- Add to calendar ------------------------------------------------------------------------------------------

def test_adding_an_event_thats_already_there_succeeds(client, cal, monkeypatch):
    from datetime import datetime

    from app.modules.calendar import google_client

    stored = []

    def create(token, **kw):
        stored.append({"event_id": kw["event_id"], "meal_name": kw["meal_name"], "title": f"Cook: {kw['meal_name']}",
                       "start": kw["start"].isoformat(), "end": kw["end"].isoformat()})
        cal.busy[MON] = [("17:00", "18:00")]  # the event itself now makes that hour busy
        return {"id": kw["event_id"]}

    monkeypatch.setattr(google_client, "create_cooking_event", create)
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: stored)
    monkeypatch.setattr("app.modules.calendar.router._require_google_configured", lambda: None)
    body = {"meal_name": "Tacos", "start": f"{MON}T17:00:00-07:00", "end": f"{MON}T18:00:00-07:00", "confirmed": True}
    for _ in range(2):
        res = client.post(f"/api/calendar/cooking-events?timezone_name={TZ}", json=body)
        assert res.status_code == 201, res.text
    assert len(stored) == 1


def test_a_deleted_events_id_is_brought_back(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app.modules.calendar import google_client

    calls = []

    class Resp:
        def __init__(self, status, body):
            self.status_code, self.body = status, body

        def json(self):
            return self.body

    class Client:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **kw):
            return Resp(409, {})

        def get(self, url, **kw):
            return Resp(200, {"status": "cancelled"})

        def put(self, url, headers, json):
            calls.append((url, json["status"]))
            return Resp(200, {"id": json["id"]})

    monkeypatch.setattr(google_client, "refresh_access_token", lambda token: "access")
    monkeypatch.setattr(google_client.httpx, "Client", Client)
    start = datetime.now(timezone.utc) + timedelta(days=1)
    made = google_client.create_cooking_event("rt", meal_name="Tacos", start=start, end=start + timedelta(hours=1), event_id="abc123")
    assert made == {"id": "abc123"} and calls[0][0].endswith("/abc123") and calls[0][1] == "confirmed"


# ---- dinner time is a target, not a block ------------------------------------------------------------------------


@pytest.mark.parametrize("busy, start, end", [
    (("17:30", "19:00"), "16:35", "17:15"),  # before: 45 minutes early beats 1 hour 55 late
    (("16:00", "18:15"), "18:30", "19:10"),  # after: the event ends just past dinner time
])
def test_an_event_over_dinner_gets_a_slot_before_or_after_it(cal, busy, start, end):
    save("a", "Dinner A", minutes=40)
    cal.hits.append(hit("a", "Dinner A"))
    cal.busy[TUE] = [busy]
    found = meal(run_agent(USER, "Plan my dinners", TZ, [], settings(1))["data"], TUE)
    assert found["status"] == "proposed" and (hhmm(found["start"]), hhmm(found["end"])) == (start, end)


def test_a_free_evening_still_ends_at_the_usual_dinner_time_and_long_recipes_do_not_stretch_it(cal):
    save("a", "Dinner A", minutes=40)
    cal.hits.append(hit("a", "Dinner A"))
    assert hhmm(meal(run_agent(USER, "Plan my dinners", TZ, [], settings(1))["data"], TUE)["end"]) == "18:00"
    save("slow", "Slow roast", minutes=200)
    cal.hits[:] = [hit("slow", "Slow roast", minutes=200)]
    assert meal(run_agent(USER, "Plan my dinners", TZ, [], settings(2))["data"], WED)["status"] != "proposed"


def test_a_fully_booked_evening_gets_a_busy_night_option(cal):
    save("a", "Dinner A", minutes=40)
    cal.hits.append(hit("a", "Dinner A"))
    cal.busy[TUE] = [("14:00", "22:00")]
    found = meal(run_agent(USER, "Plan my dinners", TZ, [], settings(1))["data"], TUE)
    assert found["status"] == "busy_day" and found["busy_options"] and found["plan_mode"] != "skip"


def test_an_eating_out_night_can_still_be_planned_when_asked(cal, client):
    save("a", "Dinner A", minutes=40)
    cal.hits.append(hit("a", "Dinner A"))
    cal.busy[TUE] = [("17:30", "20:00")]
    cal.titles[TUE] = [("Dinner at Mom's", "17:30", "20:00")]
    days = client.get(f"/api/plan/week?start={MON.isoformat()}&timezone_name={TZ}").json()["days"]
    assert days[1]["label"] == "eating_out" and days[1]["eating_out"] == {"by": "calendar", "title": "Dinner at Mom's"}
    found = meal(run_agent(USER, "Plan my dinners", TZ, [], settings(1))["data"], TUE)
    assert found["status"] == "proposed" and hhmm(found["end"]) == "17:15"
