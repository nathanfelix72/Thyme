"""Usual dinner time: saved in settings, used as the planner's default meal time, overridden by chat."""

from __future__ import annotations

from datetime import time

import pytest

from app.modules.calendar import agent
from app.modules.calendar.agent import AgentDecision, ChatMessage
from app.modules.calendar.dinner_time import apply_usual_dinner_time, states_a_time

USER = "local-dev"
TZ = "America/Boise"


def set_dinner(client, value):
    return client.put("/api/settings", json={"dinner_time": value})


@pytest.fixture()
def planner(monkeypatch):
    """Capture the request the planner is asked to build; no calendar, no model."""
    seen = {}

    def fake_generate(user_id, request, **kwargs):
        seen["request"] = request
        return {"timezone": TZ, "start_date": request.start_date.isoformat(), "requested_days": request.days,
                "buffer_minutes": request.buffer_minutes, "planned_meals": 0, "meals": [], "total_cooking_minutes": 0}

    monkeypatch.setattr(agent, "generate_meal_plan", fake_generate)
    return seen


def ask(message, history=None):
    return agent.run_agent(USER, message, TZ, history or [])


# ---- the setting ---------------------------------------------------------------


def test_default_is_six_pm(client):
    assert client.get("/api/settings").json()["dinner_time"] == "18:00"


def test_the_setting_is_saved_and_survives_other_updates(client):
    assert set_dinner(client, "19:15").json()["dinner_time"] == "19:15"
    assert client.get("/api/settings").json()["dinner_time"] == "19:15"
    client.put("/api/settings", json={"display_name": "Sam"})  # another save must not reset it
    assert client.get("/api/settings").json()["dinner_time"] == "19:15"


@pytest.mark.parametrize("bad", ["19:10", "7pm", "24:00", "18:5", ""])
def test_only_15_minute_steps_are_accepted(client, bad):
    assert set_dinner(client, bad).status_code == 422


def test_a_stored_garbage_value_falls_back_to_six_pm(tmp_data):
    from app.modules.settings.store import UserSettings, normalize_dinner_time

    assert UserSettings.from_payload("u", {"dinner_time": "99:99"}).dinner_time == "18:00"
    assert normalize_dinner_time(None) == "18:00" and normalize_dinner_time("07:45") == "07:45"


# ---- the planner uses it ---------------------------------------------------------


def test_the_planner_uses_the_saved_time(client, planner):
    set_dinner(client, "19:00")
    ask("Plan my dinners for next week")
    assert planner["request"].meal_time == time(19, 0)
    assert planner["request"].cooking_start == time(16, 0)  # window grows: 4 PM to 7 PM


def test_without_a_saved_time_the_planner_still_uses_six_pm(client, planner):
    ask("Plan my dinners for next week")
    assert planner["request"].meal_time == time(18, 0)


def test_an_early_usual_time_keeps_a_cooking_window_before_it(client, planner):
    set_dinner(client, "15:30")
    ask("Plan my dinners for next week")
    request = planner["request"]
    assert request.meal_time == time(15, 30) and request.cooking_start == time(13, 30)


# ---- chat wins ------------------------------------------------------------------------


def test_a_time_stated_in_chat_wins(client, planner):
    set_dinner(client, "19:00")
    ask("Plan my dinners for next week. Dinner ready at 8 PM")
    assert planner["request"].meal_time == time(20, 0)


def test_stating_the_default_itself_still_wins(client, planner):
    set_dinner(client, "19:00")
    ask("Plan my dinners for next week. Dinner ready by 6 PM")
    assert planner["request"].meal_time == time(18, 0)


@pytest.mark.parametrize("text", ["dinner at 7", "ready by 6:30", "eat at 6pm", "around 6", "between 3 and 6 pm"])
def test_any_stated_time_blocks_the_default(text):
    assert states_a_time(text)
    decision = AgentDecision(action="generate_plan")
    # (a bare "at 7" is something the AI interprets; we just must not overwrite it)
    assert apply_usual_dinner_time(decision, USER, text).meal_time == time(18, 0)


def test_messages_without_a_time_are_not_treated_as_stating_one():
    for text in ["Plan my dinners for next week", "Find chicken dinners under 30 minutes", "easy dinners without mushrooms"]:
        assert not states_a_time(text), text


def test_a_time_stated_earlier_in_the_chat_still_counts(client):
    set_dinner(client, "19:00")
    history = [ChatMessage(role="user", content="I like to eat at 6 on weeknights"), ChatMessage(role="assistant", content="Noted.")]
    decision = apply_usual_dinner_time(AgentDecision(action="generate_plan"), USER, "plan next week", history)
    assert decision.meal_time == time(18, 0)


def test_a_time_the_ai_already_chose_is_left_alone(client):
    set_dinner(client, "19:00")
    decision = AgentDecision(action="generate_plan", meal_time=time(20, 30))
    assert apply_usual_dinner_time(decision, USER, "plan next week").meal_time == time(20, 30)


def test_a_specific_homemade_meal_defaults_to_the_usual_time_too(client):
    set_dinner(client, "19:30")
    decision = AgentDecision(action="plan_specific_meal", meal_name="Tacos", days=1)
    assert apply_usual_dinner_time(decision, USER, "tacos on Friday, 40 minutes").meal_time == time(19, 30)
