"""Busy days: options for days with no (or little) cooking time. Google, Kroger and the LLM are faked;
the availability maths and recipe store are the real ones."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from test_budget import _clean_cache, kroger, match, select_store, ing  # noqa: F401  (fixtures + helpers)

from app.modules.budget import planning
from app.modules.budget.schemas import BudgetSettings
from app.modules.budget.store import get_budget_store
from app.modules.calendar import busy_days, google_client, meal_planner
from app.modules.calendar.schemas import AvailabilityRequest
from app.modules.recipes import marks
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.shared_library import SHARED_USER_ID
from app.modules.recipes.store import get_recipe_store

USER = "local-dev"
TZ = "America/Boise"
ZONE = ZoneInfo(TZ)
MON = date(2030, 3, 4)
TUE, WED = MON + timedelta(days=1), MON + timedelta(days=2)


def at(day: date, hhmm: str) -> datetime:
    h, m = hhmm.split(":")
    return datetime.combine(day, time(int(h), int(m)), tzinfo=ZONE)


def hhmm(value: str) -> str:
    return datetime.fromisoformat(value).astimezone(ZONE).strftime("%H:%M")


# ---- fake Google + search ---------------------------------------------------------------------------------


@pytest.fixture()
def cal(client, monkeypatch):
    """A connected calendar. cal.busy[date] = [("13:00", "20:00"), ...]; cal.hits = what recipe search returns."""
    from app.modules.calendar import agent, agent_tools
    from app.modules.calendar.availability import TimeWindow
    from app.modules.settings.store import get_store

    store = get_store()
    settings = store.get(USER)
    settings.google_refresh_token = "rt"
    store.save(settings)

    class Cal:
        busy: dict[date, list[tuple[str, str]]] = {}
        hits: list[dict] = []
        created: list[dict] = []
        titles: dict[date, list[tuple[str, str, str]]] = {}

    c = Cal()
    c.busy, c.hits, c.created, c.titles = {}, [], [], {}

    def busy_windows(token, *, start, end, inactive_calendar_ids=None, include_primary=False, ignore_thyme=False):
        return [TimeWindow(at(d, a), at(d, b)) for d, spans in c.busy.items() for a, b in spans]

    monkeypatch.setattr(google_client, "list_busy_windows", busy_windows)
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: [])
    monkeypatch.setattr(google_client, "list_event_titles", lambda *a, **k: [
        (title, TimeWindow(at(d, a), at(d, b))) for d, found in c.titles.items() for title, a, b in found])

    def find(**kw):
        return [h for h in c.hits if h["duration_minutes"] <= (kw.get("max_time_minutes") or 1440)][: kw.get("limit", 10)]

    for mod in (meal_planner, agent_tools, agent):
        monkeypatch.setattr(mod, "find_meal_recipes", lambda **kw: find(**kw))
    return c


def hit(rid, title, minutes=40, score=0.9):
    return {"recipe_id": rid, "title": title, "duration_minutes": minutes, "servings": 4, "tags": ["dinner"], "source_url": None,
            "score": score, "ingredient_keywords": [], "difficulty": None, "cuisine": None, "origin": "library"}


def save(rid, title, *, minutes=40, styles=None, hands_on=None, ingredients=(), owner=USER, tags=("dinner",), servings=4, **kw):
    recipe = Recipe(user_id=owner, recipe_id=rid, source="upload", title=title, servings=servings, total_time_minutes=minutes, tags=list(tags),
                    prep_styles=styles, hands_on_minutes=hands_on, ingredients=[ing(i, i) for i in ingredients], **kw)
    get_recipe_store().put(recipe)
    return recipe


def draft(start=MON, days=3, dinner="18:00", **kw):
    request = AvailabilityRequest(start_date=start, timezone_name=TZ, days=days, cooking_start=time(16, 0),
                                  meal_time=time.fromisoformat(dinner), buffer_minutes=15)
    return meal_planner.generate_meal_plan(USER, request, **kw)


def meal(plan, day):
    return next(m for m in plan["meals"] if m["date"] == day.isoformat())


def ids(meal_):
    return [o["id"] for o in meal_["busy_options"]]


SLOW = dict(minutes=360, styles=["slow_cooker"], hands_on=20)

# ---- slow / pressure cooker ------------------------------------------------------------------------------------


def test_a_slow_cooker_meal_is_preped_in_the_morning_and_done_by_dinner(cal):
    save("sc", "Slow Cooker Chili", **SLOW)
    cal.busy[TUE] = [("13:00", "20:00")]
    plan = draft(TUE, days=1)
    tue = meal(plan, TUE)
    assert tue["status"] == "busy_day" and tue["plan_mode"] == "slow_cooker" and tue["meal_name"] == "Slow Cooker Chili"
    [prep] = tue["events"]
    assert (prep["role"], prep["event_type"], prep["title"]) == ("prep", "prep", "Prep Slow Cooker Chili (20 min)")
    assert prep["serves_date"] == TUE.isoformat() and prep["recipe_id"] == "sc"
    start, end = datetime.fromisoformat(prep["start"]), datetime.fromisoformat(prep["end"])
    assert end - start == timedelta(minutes=20) and start.astimezone(ZONE) >= at(TUE, "06:00")
    assert end + timedelta(minutes=360 - 20) <= at(TUE, "18:00")  # the unattended cooking still finishes by dinner
    assert end <= at(TUE, "12:45")  # and the prep sits in a free gap before the afternoon meeting


def test_the_prep_must_leave_time_for_the_recipe_to_finish_by_the_users_dinner_time(cal):
    save("sc", "Slow Cooker Chili", minutes=600, styles=["slow_cooker"], hands_on=20)  # 10 hours: prep must end by 8:20 AM
    cal.busy[TUE] = [("06:30", "20:00")]  # only 06:00-06:15 is free (15 min): too short for 20 minutes of prep
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")
    cal.busy[TUE] = [("10:00", "20:00")]
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["status"] == "busy_day" and datetime.fromisoformat(tue["events"][0]["end"]) <= at(TUE, "08:20")


def test_a_later_dinner_time_gives_more_room(cal):
    save("sc", "Slow Cooker Chili", minutes=600, styles=["slow_cooker"], hands_on=20)  # prep must end 580 minutes before dinner
    cal.busy[TUE] = [("06:00", "09:00"), ("10:30", "23:00")]  # the only gap is about 09:15-10:15
    assert meal(draft(TUE, days=1, dinner="18:00"), TUE)["status"] in ("unavailable", "no_matching_recipe")  # prep would have to end by 8:20
    tue = meal(draft(TUE, days=1, dinner="20:00"), TUE)  # ...but by 10:20 for an 8 PM dinner
    assert tue["status"] == "busy_day" and datetime.fromisoformat(tue["events"][0]["end"]) <= at(TUE, "10:20")


def test_pressure_cooker_uses_the_same_rule(cal):
    save("ip", "Instant Pot Chicken", minutes=45, styles=["pressure_cooker"], hands_on=25)
    cal.busy[TUE] = [("16:00", "21:00")]
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["plan_mode"] == "pressure_cooker" and tue["events"][0]["title"] == "Prep Instant Pot Chicken (25 min)"
    assert datetime.fromisoformat(tue["events"][0]["end"]) + timedelta(minutes=20) <= at(TUE, "18:00")


def test_no_option_when_nothing_fits_and_the_day_is_left_as_it_was(cal):
    save("sc", "Slow Cooker Chili", **SLOW)
    cal.busy[TUE] = [("06:00", "23:00")]
    plan = draft(TUE, days=1)
    assert meal(plan, TUE)["status"] in ("unavailable", "no_matching_recipe") and "busy_days" not in plan and plan["unavailable_days"] == 1


# ---- leftovers -------------------------------------------------------------------------------------------------


def test_leftovers_double_the_previous_days_meal(cal):
    save("n1", "Lemon Chicken", minutes=40)
    cal.hits = [hit("n1", "Lemon Chicken")]
    cal.busy[TUE] = [("06:00", "23:00")]
    plan = draft(MON, days=2)
    mon, tue = meal(plan, MON), meal(plan, TUE)
    assert tue["status"] == "busy_day" and tue["plan_mode"] == "leftovers" and tue["leftovers_of"] == "n1" and tue["events"] == []
    assert mon["status"] == "proposed" and mon["batch"] == "double" and mon["duration_minutes"] == 50  # 40 x 1.25
    [cook] = mon["events"]
    assert cook["title"] == "Cook Lemon Chicken (double batch)" and cook["batch"] == "double" and cook["event_type"] == "cooking"
    assert plan["busy_days"] == 1 and plan["requires_confirmation"] is True


def test_leftovers_only_when_the_earlier_day_has_a_window_for_the_bigger_batch(cal):
    save("n1", "Lemon Chicken", minutes=40)
    cal.hits = [hit("n1", "Lemon Chicken")]
    cal.busy[MON] = [("17:00", "21:00")]  # 16:00-16:45 free: a 40 minute meal fits, a 50 minute double batch doesn't
    cal.busy[TUE] = [("06:00", "23:00")]
    plan = draft(MON, days=2)
    assert meal(plan, MON)["status"] == "proposed" and "batch" not in meal(plan, MON)
    assert meal(plan, TUE)["status"] in ("unavailable", "no_matching_recipe")


def test_a_day_cannot_be_leftovers_of_a_day_that_is_not_a_meal(cal):
    cal.busy[MON] = [("06:00", "23:00")]
    cal.busy[TUE] = [("06:00", "23:00")]
    plan = draft(MON, days=2)
    assert {m["status"] for m in plan["meals"]} == {"unavailable"}


# ---- make ahead --------------------------------------------------------------------------------------------------


def test_make_ahead_preps_the_day_before_and_reheats_on_the_day(cal):
    save("ma", "Chicken Casserole", minutes=60, styles=["make_ahead"], hands_on=20)
    cal.busy[TUE] = [("06:00", "16:45")]  # free again from 17:00
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["plan_mode"] == "make_ahead"
    prep, finish = tue["events"]
    assert (prep["event_type"], prep["role"], prep["title"]) == ("prep", "prep", "Prep Chicken Casserole (20 min)")
    assert prep["date"] == MON.isoformat() and prep["serves_date"] == TUE.isoformat()  # the day before
    assert (finish["event_type"], finish["role"], finish["title"]) == ("cooking", "finish", "Reheat or bake Chicken Casserole (40 min)")
    assert finish["date"] == TUE.isoformat() and datetime.fromisoformat(finish["end"]) <= at(TUE, "18:00")


def test_make_ahead_needs_the_reheat_window_when_the_recipe_needs_cooking(cal):
    save("ma", "Chicken Casserole", minutes=60, styles=["make_ahead"], hands_on=20)
    cal.busy[TUE] = [("06:00", "17:15")]  # free from 17:30 only: 30 minutes, the bake needs 40
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")


def test_make_ahead_skips_the_reheat_step_for_a_dish_that_needs_none(cal):
    save("ma", "Overnight Oats Bowl", minutes=25, styles=["make_ahead"], hands_on=20)  # 5 min unattended: serve cold
    cal.busy[TUE] = [("06:00", "23:00")]
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["plan_mode"] == "make_ahead" and [e["role"] for e in tue["events"]] == ["prep"]


def test_make_ahead_needs_a_prep_window_the_day_before(cal):
    save("ma", "Chicken Casserole", minutes=60, styles=["make_ahead"], hands_on=20)
    cal.busy[MON] = [("06:00", "23:00")]
    cal.busy[TUE] = [("06:00", "16:45")]
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")


# ---- quick ------------------------------------------------------------------------------------------------------------


def test_a_quick_meal_needs_a_15_minute_gap_near_dinner(cal):
    save("q", "Chicken Wraps", minutes=15, styles=["quick"], hands_on=15)
    cal.busy[TUE] = [("06:00", "17:20")]  # free from 17:35: 25 minutes
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["plan_mode"] == "quick" and tue["events"][0]["title"] == "Cook Chicken Wraps"
    start = datetime.fromisoformat(tue["events"][0]["start"])
    assert start >= at(TUE, "17:00") and datetime.fromisoformat(tue["events"][0]["end"]) <= at(TUE, "18:00")
    cal.busy[TUE] = [("06:00", "17:40")]  # free from 17:55: 5 minutes
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")


# ---- choosing and listing -----------------------------------------------------------------------------------------------


def test_all_fitting_options_are_returned_with_skip_last(cal):
    save("n1", "Lemon Chicken", minutes=40)
    save("sc", "Slow Cooker Chili", **SLOW)
    save("sc2", "Crock Pot Pork", **SLOW)
    save("q", "Chicken Wraps", minutes=15, styles=["quick"], hands_on=15)
    cal.hits = [hit("n1", "Lemon Chicken")]
    cal.busy[TUE] = [("13:00", "17:20")]  # the morning is free (slow cooker), and so is 17:35-18:00 (quick)
    tue = meal(draft(MON, days=2), TUE)
    kinds = [o["kind"] for o in tue["busy_options"]]
    assert kinds[-1] == "skip" and set(kinds) >= {"slow_cooker", "leftovers", "quick", "skip"}
    assert kinds.count("slow_cooker") == 2  # both slow cooker recipes are offered
    assert tue["busy_selected"] == tue["busy_options"][0]["id"] and tue["busy_selected"] != "skip"
    sample = next(o for o in tue["busy_options"] if o["kind"] == "slow_cooker")
    assert set(sample) >= {"id", "kind", "recipe_id", "meal_name", "minutes", "start"} and sample["minutes"] == 20


def test_ratings_steer_the_preselection(cal):
    save("n1", "Lemon Chicken", minutes=40)
    save("sc", "Slow Cooker Chili", **SLOW)
    cal.hits = [hit("n1", "Lemon Chicken")]
    cal.busy[TUE] = [("13:00", "17:20")]
    assert meal(draft(MON, days=2), TUE)["plan_mode"] == "slow_cooker"  # the default preference
    marks.set_rating(USER, "me", "n1", 5)  # a loved meal is worth doubling
    assert meal(draft(MON, days=2), TUE)["plan_mode"] == "leftovers"
    marks.set_rating(USER, "me", "n1", 5)
    marks.set_rating(USER, "me", "sc", 5)
    assert meal(draft(MON, days=2), TUE)["plan_mode"] == "slow_cooker"


def test_a_not_for_me_recipe_is_never_offered(cal):
    save("sc", "Slow Cooker Chili", **SLOW)
    marks.set_rating(USER, "me", "sc", 0)
    cal.busy[TUE] = [("13:00", "20:00")]
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")


def test_allergens_and_excludes_are_respected(cal):
    from app.modules.settings.store import get_store

    save("sc", "Slow Cooker Peanut Stew", allergens=["peanut"], **SLOW)
    store = get_store()
    settings = store.get(USER)
    settings.allergies = ["peanut"]
    store.save(settings)
    cal.busy[TUE] = [("13:00", "20:00")]
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")
    assert meal(draft(TUE, days=1, exclude_ingredients=["chili"]), TUE)["status"] in ("unavailable", "no_matching_recipe")


def test_the_thyme_library_is_a_source_too_and_my_copy_wins(cal):
    save("thyme-sc", "Library Slow Cooker Stew", owner=SHARED_USER_ID, **SLOW)
    cal.busy[TUE] = [("13:00", "20:00")]
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["status"] == "busy_day" and tue["recipe_id"] == "thyme-sc"


def test_two_busy_days_do_not_reuse_a_recipe_or_overlap(cal):
    save("a", "Slow Cooker Chili", **SLOW)
    save("b", "Crock Pot Pork", **SLOW)
    cal.busy[TUE] = [("13:00", "20:00")]
    cal.busy[WED] = [("13:00", "20:00")]
    plan = draft(TUE, days=2)
    assert {meal(plan, TUE)["recipe_id"], meal(plan, WED)["recipe_id"]} == {"a", "b"}
    assert meal(plan, TUE)["plan_mode"] == meal(plan, WED)["plan_mode"] == "slow_cooker"


def test_budget_cost_breaks_ties_between_recipes(cal, kroger):
    for term, price in {"chicken_breast": 10.0, "tomato": 1.0}.items():
        kroger.by_term[term.replace("_", " ")] = [match(term, regular=price)]
        kroger.by_term[term] = [match(term, regular=price)]
    save("pricey", "Slow Cooker Chicken", ingredients=["chicken_breast"], **SLOW)
    save("cheap", "Slow Cooker Tomato Soup", ingredients=["tomato"], **SLOW)
    get_budget_store().put(USER, BudgetSettings(amount=20, period="weekly"))
    cal.busy[TUE] = [("13:00", "20:00")]
    assert meal(draft(TUE, days=1), TUE)["recipe_id"] == "cheap"
    get_budget_store().put(USER, BudgetSettings(amount=None, period="weekly"))  # no budget: cost is ignored, titles break the tie
    assert meal(draft(TUE, days=1), TUE)["status"] == "busy_day"


def test_normal_days_are_untouched(cal):
    save("n1", "Lemon Chicken", minutes=40)
    save("n2", "Beef Tacos", minutes=30)
    save("sc", "Slow Cooker Chili", **SLOW)
    cal.hits = [hit("n1", "Lemon Chicken"), hit("n2", "Beef Tacos", 30, 0.8)]
    plan = draft(MON, days=2)
    assert [m["status"] for m in plan["meals"]] == ["proposed", "proposed"]
    assert "busy_days" not in plan and not any("busy_options" in m or "events" in m or "batch" in m for m in plan["meals"])
    assert plan["planned_meals"] == 2 and plan["requires_confirmation"] is True


def test_a_failure_leaves_the_plan_as_drafted(cal, monkeypatch):
    save("sc", "Slow Cooker Chili", **SLOW)
    cal.busy[TUE] = [("13:00", "20:00")]
    monkeypatch.setattr(busy_days, "options_for", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert meal(draft(TUE, days=1), TUE)["status"] in ("unavailable", "no_matching_recipe")


# ---- chat intents ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text,kind,day", [
    ("make Tuesday leftovers", "leftovers", "Tuesday"), ("Make tuesday's dinner leftovers", "leftovers", "Tuesday"),
    ("leftovers for Wednesday", "leftovers", "Wednesday"), ("Thursday should be leftovers", "leftovers", "Thursday"),
    ("slow cooker for Friday", "slow_cooker", "Friday"), ("use the slow cooker on Monday", "slow_cooker", "Monday"),
    ("crock pot meal for Tuesday", "slow_cooker", "Tuesday"), ("Instant Pot for Wednesday", "pressure_cooker", "Wednesday"),
    ("make-ahead for Thursday", "make_ahead", "Thursday"), ("make ahead meal on Friday", "make_ahead", "Friday"),
    ("make Saturday's dinner ahead", "make_ahead", "Saturday"), ("quick meal for Monday", "quick", "Monday"),
    ("something quick on Tuesday", "quick", "Tuesday"), ("skip Wednesday", "skip", "Wednesday"),
    ("skip Wednesday's dinner.", "skip", "Wednesday"), ("eating out on Friday", "skip", "Friday"), ("no dinner for Sunday", "skip", "Sunday"),
])
def test_chat_intent_phrases(text, kind, day):
    assert busy_days.parse(text) == (kind, day)


@pytest.mark.parametrize("text", ["make it cheaper", "give me something quicker on Tuesday", "plan my week", "leftovers sound good", "swap Monday and Tuesday"])
def test_other_messages_are_not_busy_day_intents(text):
    assert busy_days.parse(text) is None


def world(cal):
    """Monday normal; Tuesday busy but with slow cooker (two recipes), leftovers, and quick options."""
    save("n1", "Lemon Chicken", minutes=40)
    save("sc", "Slow Cooker Chili", **SLOW)
    save("sc2", "Crock Pot Pork", **SLOW)
    save("q", "Chicken Wraps", minutes=15, styles=["quick"], hands_on=15)
    cal.hits = [hit("n1", "Lemon Chicken")]
    cal.busy[TUE] = [("13:00", "17:20")]
    return draft(MON, days=2)


def edit(plan, message):
    return busy_days.handle(USER, message, TZ, plan)


def test_switching_between_options_and_back(cal):
    plan = world(cal)
    assert meal(plan, TUE)["plan_mode"] == "slow_cooker"
    plan = edit(plan, "make Tuesday leftovers").plan
    assert meal(plan, TUE)["plan_mode"] == "leftovers" and meal(plan, MON)["batch"] == "double" and meal(plan, MON)["duration_minutes"] == 50
    plan = edit(plan, "quick meal for Tuesday").plan  # leaving leftovers puts Monday back to a single batch
    assert meal(plan, TUE)["plan_mode"] == "quick" and "batch" not in meal(plan, MON) and meal(plan, MON)["duration_minutes"] == 40
    assert "events" not in meal(plan, MON)
    plan = edit(plan, "skip Tuesday").plan
    assert meal(plan, TUE)["plan_mode"] == "skip" and meal(plan, TUE)["events"] == [] and "recipe_id" not in meal(plan, TUE)
    assert len(meal(plan, TUE)["busy_options"]) >= 4  # all the options are still there to switch back to


def test_asking_for_the_same_style_again_shows_the_next_recipe(cal):
    plan = world(cal)
    first = meal(plan, TUE)["recipe_id"]
    second = meal(edit(plan, "slow cooker for Tuesday").plan, TUE)["recipe_id"]
    assert first != second and {first, second} == {"sc", "sc2"}


def test_a_normal_day_can_become_a_busy_day_choice(cal):
    save("n1", "Lemon Chicken", minutes=40)
    save("q", "Chicken Wraps", minutes=15, styles=["quick"], hands_on=15)
    cal.hits = [hit("n1", "Lemon Chicken")]
    plan = draft(MON, days=2)
    result = edit(plan, "quick meal for Tuesday")
    assert meal(result.plan, TUE)["plan_mode"] == "quick" and "Chicken Wraps" in result.message
    assert edit(plan, "skip Monday") is None  # on a normal day "skip" is the existing remove-a-meal edit


def test_unfittable_requests_leave_the_plan_alone(cal):
    plan = world(cal)
    result = edit(plan, "make-ahead for Tuesday")  # no make-ahead recipe
    assert "couldn't find" in result.message and result.plan == plan
    assert edit(plan, "slow cooker for Saturday").plan == plan  # a day that isn't in the plan


def test_leftovers_are_dropped_when_the_meal_they_double_changes(cal):
    save("n1", "Lemon Chicken", minutes=40)
    cal.hits = [hit("n1", "Lemon Chicken")]
    cal.busy[TUE] = [("06:00", "23:00")]
    plan = draft(MON, days=2)
    assert meal(plan, TUE)["plan_mode"] == "leftovers"
    plan["meals"][0] = {"date": MON.isoformat(), "day": "Monday", "status": "proposed", "recipe_id": "other", "meal_name": "Tacos",
                        "duration_minutes": 30, "start": at(MON, "17:00").isoformat(), "end": at(MON, "17:30").isoformat()}
    busy_days.finalize(plan)
    tue = meal(plan, TUE)
    assert tue["plan_mode"] == "skip" and tue["events"] == [] and "Leftovers were removed" in tue["busy_note"]


def test_busy_day_intents_run_through_the_chat_agent_with_the_budget_attached(cal, kroger):
    from app.modules.calendar.agent import ChatMessage, _PLAN_MARKER, run_agent

    plan = world(cal)
    history = [ChatMessage(role="assistant", content="Plan." + _PLAN_MARKER + json.dumps(plan))]
    result = run_agent(USER, "make Tuesday leftovers", TZ, history)
    assert result["action"] == "generate_plan" and meal(result["data"], TUE)["plan_mode"] == "leftovers"
    assert "double batch" in result["message"] and result["calendar_events_created"] == 0
    assert "budget" in result["data"] and result["requires_confirmation"] is True


def test_the_plan_stays_small_enough_to_send_back_with_every_chat_message(cal):
    save("n1", "Lemon Chicken", minutes=40)
    for i in range(3):
        save(f"sc{i}", f"Slow Cooker Recipe Number {i}", **SLOW)
    save("q", "Chicken Wraps", minutes=15, styles=["quick"], hands_on=15)
    save("ma", "Chicken Casserole", minutes=60, styles=["make_ahead"], hands_on=20)
    cal.hits = [hit("n1", "Lemon Chicken")]
    for d in (TUE, WED, MON + timedelta(days=4)):
        cal.busy[d] = [("13:00", "17:20")]
    plan = draft(MON, days=7)
    assert sum(m["status"] == "busy_day" for m in plan["meals"]) >= 2
    plan.pop("budget", None)  # the browser doesn't send the derived budget summary back
    assert len(json.dumps(plan)) < 9000  # the chat history limit is 12,000 characters per message


# ---- budget: double batches -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name,category,staple,doubled", [
    ("chicken breasts", "poultry", False, True), ("ground beef", "beef", False, True), ("shrimp", "seafood", False, True),
    ("carrots", "vegetables", False, True), ("apples", "fruit", False, True), ("spinach", None, False, True),
    ("cheddar cheese", "cheese", False, True), ("milk", "dairy", False, True), ("eggs", "egg", False, True),
    ("canned tomatoes", "canned_vegetables", False, True), ("black beans", None, False, True),
    ("spaghetti", "pasta", False, True), ("white rice", "grain", False, True), ("french baguette", "bread", False, True),
    ("corn tortillas", "grain", False, True), ("hot dog buns", "buns", False, True),
    ("ground cumin", "spice", False, False), ("taco seasoning", "seasoning", False, False), ("dried oregano", "herb", False, False),
    ("olive oil", "oil", False, False), ("white vinegar", "condiment", False, False), ("balsamic vinegar", None, False, False),
    ("ketchup", "condiment", False, False), ("soy sauce", "condiment", False, False), ("bbq sauce", "sauce", False, False),
    ("all-purpose flour", "baking", False, False), ("granulated sugar", "sweetener", False, False), ("baking powder", None, False, False),
    ("baking soda", None, False, False), ("salt", "seasoning", False, False), ("kosher salt", None, False, False),
    ("cornstarch", "starch", False, False), ("vanilla extract", None, False, False), ("honey", "sweetener", False, False),
    ("something odd", None, True, False),  # flagged as a pantry staple in the ingredient catalog
])
def test_which_ingredients_a_double_batch_doubles(name, category, staple, doubled):
    assert planning.doubles_in_double_batch(name, category, staple) is doubled


def test_the_non_doubled_categories_are_a_named_constant():
    assert {"spice", "seasoning", "herb", "oil", "condiment", "sauce", "baking", "sweetener", "dressing", "spread"} <= planning.NON_DOUBLED_CATEGORIES
    assert not planning.NON_DOUBLED_CATEGORIES & {"meat", "poultry", "produce", "dairy", "cheese", "pasta", "grain", "bread", "canned_vegetables", "egg"}


@pytest.fixture()
def priced(kroger):
    # Kroger is searched by each ingredient's first alias ("chicken breast", "flour", "black pepper", ...)
    for term, price in {"chicken breast": 10.0, "cheddar cheese": 5.0, "olive oil": 6.0, "flour": 2.0, "black pepper": 3.0, "tomato": 1.0}.items():
        kroger.by_term[term] = [match(term, regular=price)]
    save("z", "Chicken Bake", ingredients=["chicken_breast", "cheddar_cheese", "olive_oil", "all_purpose_flour", "black_pepper"])
    save("t", "Tomato Salad", ingredients=["tomato", "cheddar_cheese"])
    return kroger


def test_a_double_batch_buys_a_second_package_of_bulk_ingredients_only(priced):
    single = planning.estimate_plan_cost(USER, [{"recipe_id": "z", "date": "d1", "meal_name": "Chicken Bake"}])
    double = planning.estimate_plan_cost(USER, [{"recipe_id": "z", "date": "d1", "meal_name": "Chicken Bake", "batch": "double"}])
    assert single["estimated_total"] == 26.0
    assert double["estimated_total"] == 10 * 2 + 5 * 2 + 6 + 2 + 3 == 41.0  # chicken and cheese doubled; oil, flour, pepper not
    lines = {g["name"]: g for g in double["grocery"]}
    assert lines["chicken_breast"]["multiplier"] == 2 and lines["chicken_breast"]["price"] == 20.0
    assert lines["cheddar_cheese"]["multiplier"] == 2
    assert all(lines[n]["multiplier"] == 1 for n in ("olive_oil", "all_purpose_flour", "black_pepper"))
    assert double["meals"][0]["cost"] == 41.0 and double["meals"][0]["batch"] == "double"


def test_leftovers_add_no_cost_of_their_own_but_the_double_batch_counts(priced):
    plan = {"meals": [
        {"date": "2030-03-04", "status": "proposed", "recipe_id": "z", "meal_name": "Chicken Bake", "batch": "double", "start": "x", "end": "y"},
        {"date": "2030-03-05", "status": "busy_day", "plan_mode": "leftovers", "recipe_id": "z", "meal_name": "Chicken Bake", "leftovers_of": "z", "events": []},
    ]}
    planning.attach(plan, USER)
    b = plan["budget"]
    assert b["status"] == "ok" and b["estimated_total"] == 41.0
    assert [(m["date"], m["cost"]) for m in b["meals"]] == [("2030-03-04", 41.0), ("2030-03-05", 0.0)]
    assert b["meals"][1]["leftovers"] is True


def test_a_shared_ingredient_is_still_priced_once_with_the_rest_of_the_plan(priced):
    out = planning.estimate_plan_cost(USER, [
        {"recipe_id": "z", "date": "d1", "batch": "double"}, {"recipe_id": "t", "date": "d2"},
    ])  # cheddar is in both meals: two packages (the double batch's), not three
    lines = {g["name"]: g for g in out["grocery"]}
    assert lines["cheddar_cheese"]["multiplier"] == 2 and out["estimated_total"] == 41.0 + 1.0


def test_busy_day_meals_are_priced_like_any_other(priced, cal):
    save("sc", "Slow Cooker Tomato Chili", ingredients=["tomato"], **SLOW)
    get_budget_store().put(USER, BudgetSettings(amount=100, period="weekly"))
    cal.busy[TUE] = [("13:00", "20:00")]
    plan = draft(TUE, days=1)
    assert meal(plan, TUE)["plan_mode"] == "slow_cooker" and plan["budget"]["estimated_total"] == 1.0 and plan["budget"]["meals"][0]["cost"] == 1.0


# ---- events -------------------------------------------------------------------------------------------------------------------------


@pytest.fixture()
def creator(cal, monkeypatch):
    """Capture every event the confirm endpoint creates."""
    calls: list[dict] = []

    def create(token, **kwargs):
        calls.append(kwargs)
        return {"id": f"evt{len(calls)}"}

    monkeypatch.setattr(google_client, "create_cooking_event", create)
    from app.modules.shared import config

    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "secret")
    return calls


def post_events(client, events):
    codes = []
    for ev in events:
        body = {"meal_name": ev["meal_name"], "start": ev["start"], "end": ev["end"], "confirmed": True, "recipe_id": ev["recipe_id"],
                "title": ev["title"], "event_type": ev["event_type"], "serves_date": ev["serves_date"], **({"batch": ev["batch"]} if ev.get("batch") else {})}
        codes.append(client.post(f"/api/calendar/cooking-events?timezone_name={TZ}", json=body).status_code)
    return codes


def test_events_for_each_option_are_what_the_confirm_endpoint_creates(client, creator, cal):
    plan = world(cal)
    results = {}
    for kind, message in [("slow_cooker", "slow cooker for Tuesday"), ("quick", "quick meal for Tuesday"), ("leftovers", "make Tuesday leftovers"), ("skip", "skip Tuesday")]:
        plan = edit(plan, message).plan
        creator.clear()
        events = [e for m in plan["meals"] for e in (m.get("events") or [])]
        assert post_events(client, events) == [201] * len(events)
        results[kind] = [(c.get("title"), c.get("event_type", "cooking"), c.get("batch")) for c in creator]
    assert results["slow_cooker"][0][1] == "prep" and results["slow_cooker"][0][0].startswith("Prep ") and results["slow_cooker"][0][0].endswith("(20 min)")
    assert results["quick"] == [("Cook Chicken Wraps", "cooking", None)]
    assert results["leftovers"] == [("Cook Lemon Chicken (double batch)", "cooking", "double")]
    assert results["skip"] == []  # nothing for skip; Monday's own meal has no custom events either


def test_a_prep_step_never_blocks_or_counts_as_the_days_meal(client, creator, cal, monkeypatch):
    start = datetime.now(ZONE) + timedelta(days=3)
    day = start.date()
    existing = [{"meal_name": "Lemon Chicken", "start": start.isoformat(), "end": (start + timedelta(minutes=40)).isoformat()}]
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: existing)
    prep = {"meal_name": "Chili", "start": (start - timedelta(hours=5)).isoformat(), "end": (start - timedelta(hours=5) - timedelta(minutes=-20)).isoformat(),
            "confirmed": True, "event_type": "prep", "title": "Prep Chili (20 min)", "serves_date": (day + timedelta(days=1)).isoformat()}
    assert client.post(f"/api/calendar/cooking-events?timezone_name={TZ}", json=prep).status_code == 201
    meal_body = {"meal_name": "Tacos", "start": (start + timedelta(hours=1)).isoformat(), "end": (start + timedelta(hours=2)).isoformat(), "confirmed": True}
    assert client.post(f"/api/calendar/cooking-events?timezone_name={TZ}", json=meal_body).status_code == 409  # a second meal that day is still refused
    assert creator[0]["event_type"] == "prep" and creator[0]["title"] == "Prep Chili (20 min)"


def test_the_google_event_carries_the_title_type_and_serves_date(tmp_data, monkeypatch):
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"id": "e1"}

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def post(self, url, headers=None, json=None):
            sent.update(json)
            return Resp()

    monkeypatch.setattr(google_client, "refresh_access_token", lambda t: "tok")
    monkeypatch.setattr(google_client.httpx, "Client", Client)
    start = datetime.now(ZONE) + timedelta(days=2)
    google_client.create_cooking_event("rt", meal_name="Chili", start=start, end=start + timedelta(minutes=20), event_id="e1", recipe_id="sc",
                                       title="Prep Chili (20 min)", event_type="prep", serves_date="2030-03-05")
    assert sent["summary"] == "Prep Chili (20 min)"
    assert sent["extendedProperties"]["private"] == {"source": "thyme", "event_type": "prep", "thyme_meal_name": "Chili", "thyme_recipe_id": "sc", "thyme_serves_date": "2030-03-05"}
    sent.clear()
    google_client.create_cooking_event("rt", meal_name="Chili", start=start, end=start + timedelta(minutes=20), event_id="e2")
    assert sent["summary"] == "Cook: Chili" and sent["extendedProperties"]["private"]["event_type"] == "cooking"  # unchanged for normal meals


def test_listing_events_leaves_out_prep_steps_unless_asked(tmp_data, monkeypatch):
    items = [
        {"id": "a", "summary": "Cook: Tacos", "status": "confirmed", "start": {"dateTime": "2030-03-05T17:00:00-07:00"}, "end": {"dateTime": "2030-03-05T17:40:00-07:00"},
         "extendedProperties": {"private": {"source": "thyme", "event_type": "cooking", "thyme_recipe_id": "r1"}}},
        {"id": "b", "summary": "Prep Chili (20 min)", "status": "confirmed", "start": {"dateTime": "2030-03-05T09:00:00-07:00"}, "end": {"dateTime": "2030-03-05T09:20:00-07:00"},
         "extendedProperties": {"private": {"source": "thyme", "event_type": "prep", "thyme_meal_name": "Chili", "thyme_serves_date": "2030-03-06"}}},
        {"id": "c", "summary": "Lunch", "status": "confirmed", "start": {"dateTime": "2030-03-05T12:00:00-07:00"}, "end": {"dateTime": "2030-03-05T13:00:00-07:00"}, "extendedProperties": {"private": {}}},
    ]

    class Resp:
        status_code = 200

        def json(self):
            return {"items": items}

    class Client:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, headers=None, params=None):
            self.params = params
            return Resp()

    monkeypatch.setattr(google_client, "refresh_access_token", lambda t: "tok")
    monkeypatch.setattr(google_client.httpx, "Client", Client)
    window = dict(start=at(MON, "00:00"), end=at(MON + timedelta(days=7), "00:00"))
    plain = google_client.list_thyme_cooking_events("rt", **window)
    assert [e["meal_name"] for e in plain] == ["Tacos"]
    both = google_client.list_thyme_cooking_events("rt", include_prep=True, **window)
    assert [e["event_type"] for e in both] == ["prep", "cooking"]
    prep = both[0]
    assert prep["meal_name"] == "Chili" and prep["serves_date"] == "2030-03-06" and prep["title"] == "Prep Chili (20 min)"


def test_a_prep_step_counts_toward_the_dinner_it_serves_when_planning(cal, monkeypatch):
    request = AvailabilityRequest(start_date=MON, timezone_name=TZ, days=3, cooking_start=time(16, 0), meal_time=time(18, 0))
    events = [{"meal_name": "Chili", "start": at(MON, "09:00").isoformat(), "end": at(MON, "09:20").isoformat(), "event_type": "prep", "serves_date": TUE.isoformat()}]
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: events)
    scheduled = meal_planner.scheduled_meals_by_date(USER, request)
    assert list(scheduled) == [TUE.isoformat()]  # Tuesday has its dinner arranged; Monday does not


def test_the_budget_week_counts_a_busy_day_dinner_once(client, kroger, cal, monkeypatch):
    from test_budget_planning import connected  # noqa: F401 - not used; keeps the import list honest
    for term, price in {"chicken_breast": 10.0, "cheddar_cheese": 5.0}.items():
        kroger.by_term[term] = [match(term, regular=price)]
        kroger.by_term[term.replace("_", " ")] = [match(term, regular=price)]
    save("z", "Chicken Bake", ingredients=["chicken_breast", "cheddar_cheese"])
    events = [
        {"meal_name": "Chicken Bake", "start": at(MON, "09:00").isoformat(), "end": at(MON, "09:20").isoformat(), "event_id": "p", "recipe_id": "z", "event_type": "prep", "serves_date": TUE.isoformat(), "batch": None},
        {"meal_name": "Chicken Bake", "start": at(TUE, "17:00").isoformat(), "end": at(TUE, "17:40").isoformat(), "event_id": "f", "recipe_id": "z", "event_type": "cooking", "serves_date": TUE.isoformat(), "batch": None},
        {"meal_name": "Chicken Bake", "start": at(WED, "17:00").isoformat(), "end": at(WED, "17:40").isoformat(), "event_id": "d", "recipe_id": "z", "event_type": "cooking", "serves_date": None, "batch": "double"},
    ]
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: list(events))
    body = client.get(f"/api/budget/week?start={MON.isoformat()}&timezone_name={TZ}").json()
    assert [e["date"] for e in body["events"]] == [TUE.isoformat(), WED.isoformat()]  # the prep + reheat are one dinner
    assert body["events"][1]["batch"] == "double"
    assert body["budget"]["estimated_total"] == 15.0 * 2  # the double batch buys a second package of each
