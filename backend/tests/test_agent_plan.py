"""The Plan page's planner: settings -> the agent's request, the agent's plan -> the page's plan."""

from __future__ import annotations

from datetime import date, time

from app.modules.calendar import agent_plan
from app.modules.calendar.schemas import FixedMeal, PlanSettings
from app.modules.shop.schemas import MealDebate, PlannedMeal


def test_settings_become_the_agents_request():
    s = PlanSettings(dates=[date(2030, 3, 6), date(2030, 3, 4), date(2030, 3, 5)], servings=3,
                     budget=80, strict_budget=True, max_minutes=45, leftovers=False,
                     busy_style="quick", aims=["budget", "variety", "calendar"],
                     fixed=[FixedMeal(date=date(2030, 3, 5), recipe_id="lasagna")])
    req = agent_plan.request_for("alice", s, "Something light", "America/Boise")
    assert req.start_date == date(2030, 3, 4)
    assert [(x.day, x.meal) for x in req.slots] == [(1, "dinner"), (2, "dinner"), (3, "dinner")]
    assert req.priorities == ["cost_per_serving", "fridge", "use_up", "sale"]
    assert (req.servings, req.budget, req.strict_budget, req.max_minutes) == (3, 80, True, 45)
    assert [(f.day, f.recipe_id) for f in req.fixed] == [(2, "lasagna")]
    assert req.request == ("Something light On busy nights, I'd like quick recipes. "
                           "No leftovers this week. Lots of variety.")


def test_the_agents_plan_on_the_page(monkeypatch):
    from app.modules.budget import planning
    from app.modules.calendar import busy_days, dinner_time, preferences

    monkeypatch.setattr(dinner_time, "usual_dinner_time", lambda user_id: time(18, 0))
    monkeypatch.setattr(agent_plan, "_evenings", lambda u, first, dates, t, tz: {
        d: {"date": d.isoformat(), "day": d.strftime("%A")} for d in dates})
    monkeypatch.setattr(preferences, "fixed_meal", lambda u, day, rid, t, tz: {
        "date": day["date"], "day": day["day"], "status": "proposed", "recipe_id": rid,
        "meal_name": rid.title(), "duration_minutes": 30, "fixed": True,
        "start": f"{day['date']}T17:30:00-07:00", "end": f"{day['date']}T18:00:00-07:00"})
    monkeypatch.setattr(busy_days, "annotate_natural_leftovers", lambda plan, u: None)
    monkeypatch.setattr(busy_days, "annotate_leftover_offers", lambda plan, u: None)
    monkeypatch.setattr(planning, "attach", lambda plan, u: plan)

    s = PlanSettings(dates=[date(2030, 3, d) for d in (4, 5, 6, 7)], servings=2)
    req = agent_plan.request_for("alice", s, "", "America/Boise")
    debate = MealDebate(debate_id="d1", status="done", summary="Done.", plan=[
        PlannedMeal(day=1, meal="dinner", recipe_id="chili", title="Chili"),
        PlannedMeal(day=2, meal="dinner", recipe_id="tacos", title="Tacos"),
        PlannedMeal(day=3, meal="dinner", recipe_id="chili", title="Chili", leftovers_from_day=1),
    ], skipped=[{"day": 4, "meal": "dinner", "reason": "eating out"}])
    plan = agent_plan.page_plan("alice", debate, req, s, "America/Boise")
    chili, tacos, again, out = plan["meals"]
    assert (chili["status"], chili["batch"], chili["leftovers_for"]) == ("proposed", "double", "2030-03-06")
    assert "fixed" not in chili and tacos["status"] == "proposed"
    # Leftovers two days later survive finalize (the old planner's were only ever the day before).
    assert (again["status"], again["plan_mode"], again["leftovers_from"]) == ("busy_day", "leftovers", "2030-03-04")
    assert (out["plan_mode"], out["busy_note"]) == ("skip", "Not planned: eating out.")
    assert (plan["planned_meals"], plan["debate_id"], plan["planner"]) == (2, "d1", "agent")
    assert plan["requires_confirmation"]
