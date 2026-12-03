"""No-time nights are never dead ends, typed words win, and lunches are chosen by code. Google, search, Kroger and
the model are faked."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from test_busy_days import MON, TUE, TZ, USER, cal, hit, meal, save  # noqa: F401  (fixtures + helpers)

from app.modules.calendar import extras, plan_settings
from app.modules.calendar.agent import run_agent
from app.modules.calendar.schemas import PlanSettings


def week(*offsets, **kw):
    return PlanSettings(dates=[MON + timedelta(days=i) for i in offsets], **kw)


def library(cal, count=6):
    for i in range(count):
        save(f"r{i}", f"Dinner {i}")
        cal.hits.append(hit(f"r{i}", f"Dinner {i}", score=0.9 - i / 100))


def test_a_night_with_no_time_anywhere_still_gets_a_no_cook_dinner(cal):
    save("s", "Caprese Salad", minutes=10)
    for day in (MON, TUE):
        cal.busy[day] = [("05:00", "23:30")]
    plan = run_agent(USER, "Plan my dinners", TZ, [], week(1))["data"]
    tue = meal(plan, TUE)
    assert tue["status"] == "busy_day" and tue["plan_mode"] == "no_cook" and tue["meal_name"] == "Caprese Salad" and tue["events"] == []
    assert {o["kind"] for o in tue["busy_options"]} >= {"no_cook", "skip"}


def test_with_no_no_cook_recipe_there_is_still_something(cal):
    cal.busy[TUE] = [("05:00", "23:30")]
    tue = meal(run_agent(USER, "Plan my dinners", TZ, [], week(1))["data"], TUE)
    assert tue["plan_mode"] == "no_cook" and tue["meal_name"].startswith("No-cook night") and tue.get("recipe_id") is None


def test_make_ahead_can_be_prepped_the_evening_before(cal):
    save("m", "Make Ahead Bake", minutes=60, styles=["make_ahead"], hands_on=20)
    cal.busy[MON] = [("05:00", "18:00")]  # only Monday evening is free
    cal.busy[TUE] = [("05:00", "17:00")]
    tue = meal(run_agent(USER, "Plan my dinners", TZ, [], week(1))["data"], TUE)
    prep = next(e for e in tue["events"] if e["event_type"] == "prep")
    assert tue["plan_mode"] == "make_ahead" and prep["start"].startswith(MON.isoformat()) and prep["start"][11:16] >= "19:00"


def test_no_time_to_cook_makes_every_night_a_busy_night(cal):
    library(cal)
    save("s", "Caprese Salad", minutes=10)
    plan = run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, no_time=True))["data"]
    assert [m["status"] for m in plan["meals"]] == ["busy_day", "busy_day"]
    assert all(m["plan_mode"] != "quick" and m["plan_mode"] != "skip" for m in plan["meals"])


def test_typed_words_beat_the_pages_defaults():
    sent = week(0, 1, budget=120, servings=4)
    typed = plan_settings.override_from_text(sent, "for the remaining days this week, I have no time to cook. help me plan meals for lunch and dinner for under $30.", TZ)
    today = datetime.now(ZoneInfo(TZ)).date()
    assert typed.dates[0] == today and typed.dates[-1].weekday() == 6 and len(typed.dates) <= 7
    assert (typed.budget, typed.strict_budget, typed.lunches, typed.no_time, typed.servings) == (30, True, True, True, 4)
    assert plan_settings.override_from_text(sent, "Dinners for 2", TZ).servings == 2
    same = plan_settings.override_from_text(sent, "something light, ready in under 30 minutes", TZ)
    assert (same.budget, same.servings, same.no_time, same.dates) == (120, 4, False, sent.dates)


def test_lunches_are_leftovers_first_and_never_calendar_events(cal):
    library(cal)
    save("s", "Caprese Salad", minutes=10)
    plan = run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, lunches=True))["data"]
    first, second = plan["lunches"]
    assert first["meal_name"] == "Caprese Salad" and not first.get("leftovers_of")  # nothing the night before
    mon = meal(plan, MON)
    assert second["leftovers_of"] == mon["recipe_id"] and mon["batch"] == "double" and mon["events"][0]["batch"] == "double"
    swapped = run_agent(USER, "Swap Monday's dinner for something different", TZ,
                        [__import__("app.modules.calendar.agent", fromlist=["ChatMessage"]).ChatMessage(role="assistant", content="\nCurrent editable plan: " + __import__("json").dumps({k: v for k, v in plan.items() if k != "budget"}))])["data"]
    assert not swapped["lunches"][1].get("leftovers_of")  # the leftovers went with the old dinner


def test_kept_meals_show_on_the_week_and_can_be_cleared(client, cal):
    sunday = MON - timedelta(days=1)
    body = {"items": [{"date": MON.isoformat(), "slot": "lunch", "title": "Salad"}, {"date": TUE.isoformat(), "slot": "dinner", "title": "Wraps", "recipe_id": "w"}]}
    assert client.post("/api/plan/extras", json=body).status_code == 200
    days = {d["date"]: d for d in client.get(f"/api/plan/week?start={sunday.isoformat()}&timezone_name={TZ}").json()["days"]}
    assert days[MON.isoformat()]["lunch"]["meal_name"] == "Salad"
    assert days[TUE.isoformat()]["kept_dinner"]["title"] == "Wraps" and days[TUE.isoformat()]["dinner"] == "Wraps"
    library(cal)
    assert meal(run_agent(USER, "Plan my dinners", TZ, [], week(1))["data"], TUE)["status"] == "already_scheduled"  # never overwritten
    assert client.post("/api/plan/extras/clear", json={"timezone_name": TZ}).json()["removed"] == 2
    assert extras.all_for(USER) == []


def test_a_how_to_or_a_sauce_is_never_a_no_cook_meal():
    from app.modules.calendar import busy_days

    assert busy_days._is_no_cook("Caprese Salad", 10) and busy_days._is_no_cook("Turkey Wraps", 15)
    for title in ["How to Toast Nuts in the Microwave", "Salad Dressing", "Avocado Salsa Verde", "Cinnamon Toast", "Slow Roast Salad"][:4]:
        assert not busy_days._is_no_cook(title, 10), title
