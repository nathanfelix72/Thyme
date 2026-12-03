"""The Plan page's hard settings on /api/calendar/chat, per-day wishes, and "swap for something different".
Google, search and the model are faked; the planner is the real one."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from test_busy_days import MON, TUE, TZ, USER, cal, hit, meal, save  # noqa: F401  (fixtures + helpers)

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


def test_the_chat_endpoint_accepts_settings(client, cal):
    library(cal)
    res = client.post("/api/calendar/chat", json={"message": "Plan my dinners", "timezone_name": TZ, "history": [],
                                                  "settings": {"dates": [MON.isoformat()], "servings": 2}})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["servings"] == 2 and len(res.json()["data"]["meals"]) == 1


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
