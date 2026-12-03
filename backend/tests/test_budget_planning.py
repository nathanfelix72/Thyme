"""Budget-aware meal planning. Kroger, Google Calendar and the LLM are all faked."""

from __future__ import annotations

import json
import random
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from test_budget import FakeKroger, USER, ing, kroger_error, match, select_store  # noqa: F401  (kroger fixture is imported below)
from test_budget import _clean_cache, kroger  # noqa: F401  (fixtures)

from app.modules.budget import plan_edits, planning, week
from app.modules.budget.schemas import BudgetSettings
from app.modules.budget.store import get_budget_store
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.shared_library import SHARED_USER_ID
from app.modules.recipes.store import get_recipe_store

_REAL_RANDOM = random.Random  # captured before any test patches random.Random
TZ = "America/Boise"
START = date(2030, 3, 4)  # a Monday, comfortably in the future


# ---- fixtures / helpers -------------------------------------------------------


def set_budget(amount, period="weekly"):
    get_budget_store().put(USER, BudgetSettings(amount=amount, period=period))


def save(recipe_id, title, ingredient_ids, *, owner=USER, minutes=40, tags=("dinner",)):
    recipe = Recipe(
        user_id=owner, recipe_id=recipe_id, source="upload", title=title, servings=4,
        total_time_minutes=minutes, tags=list(tags),
        ingredients=[ing(i, i) for i in ingredient_ids],
    )
    get_recipe_store().put(recipe)
    return recipe


def prices(kroger, **by_term):
    for term, price in by_term.items():
        kroger.by_term[term.replace("_", " ")] = [match(term, regular=price)]
        kroger.by_term[term] = [match(term, regular=price)]


def search_hit(recipe_id, title, score, minutes=40):
    return {"recipe_id": recipe_id, "title": title, "duration_minutes": minutes, "servings": 4,
            "tags": ["dinner"], "source_url": None, "score": score, "ingredient_keywords": [],
            "difficulty": None, "cuisine": None, "origin": "library"}


def day_row(offset, minutes=120):
    d = START + timedelta(days=offset)
    zone = ZoneInfo(TZ)
    start = datetime.combine(d, time(16, 0), tzinfo=zone)
    end = start + timedelta(minutes=minutes)
    return {"date": d.isoformat(), "day": d.strftime("%A"), "longest_available_minutes": minutes,
            "total_available_minutes": minutes, "suggested_slot": None,
            "available_windows": [{"start": start.isoformat(), "end": end.isoformat(), "duration_minutes": minutes}]}


@pytest.fixture()
def calendar(monkeypatch, tmp_data):
    """Fake Google Calendar + recipe search for the planner. Set `cal.hits` and `cal.days`."""
    from app.modules.calendar import agent, agent_tools, meal_planner

    class Cal:
        hits: list[dict] = []
        days = 3

        def availability(self, user_id, request):
            return {"timezone": TZ, "availability": [day_row(i) for i in range(request.days)]}

        def find(self, **kwargs):
            limit = kwargs.get("limit", 10)
            return [h for h in self.hits if h["duration_minutes"] <= (kwargs.get("max_time_minutes") or 1440)][:limit]

    cal = Cal()
    monkeypatch.setattr(meal_planner, "get_cooking_availability", cal.availability)
    monkeypatch.setattr(agent_tools, "get_cooking_availability", cal.availability)
    monkeypatch.setattr(agent, "get_cooking_availability", cal.availability)
    monkeypatch.setattr(meal_planner, "find_meal_recipes", lambda **kw: cal.find(**kw))
    monkeypatch.setattr(agent_tools, "find_meal_recipes", lambda **kw: cal.find(**kw))
    monkeypatch.setattr(agent, "find_meal_recipes", lambda **kw: cal.find(**kw))
    monkeypatch.setattr(meal_planner, "scheduled_meals_by_date", lambda *a, **k: {})
    monkeypatch.setattr(agent, "scheduled_meals_by_date", lambda *a, **k: {})
    return cal


def draft(days=3, **kwargs):
    from app.modules.calendar.meal_planner import generate_meal_plan
    from app.modules.calendar.schemas import AvailabilityRequest

    request = AvailabilityRequest(start_date=START, timezone_name=TZ, days=days, cooking_start=time(16, 0),
                                  meal_time=time(18, 0), buffer_minutes=15)
    return generate_meal_plan(USER, request, **kwargs)


def history_with(plan):
    from app.modules.calendar.agent import ChatMessage, _PLAN_MARKER

    return [ChatMessage(role="assistant", content="Here is your plan." + _PLAN_MARKER + json.dumps(plan))]


def chat(message, plan):
    from app.modules.calendar.agent import run_agent

    return run_agent(USER, message, TZ, history_with(plan))


def plan_from(recipe_ids, *, days=None):
    """A hand-built draft plan like the planner produces."""
    meals = []
    for i, rid in enumerate(recipe_ids):
        row = day_row(i)
        window = row["available_windows"][0]
        meals.append({"date": row["date"], "day": row["day"], "status": "proposed", "recipe_id": rid,
                      "meal_name": rid.title(), "duration_minutes": 40, "start": window["start"],
                      "end": (datetime.fromisoformat(window["start"]) + timedelta(minutes=40)).isoformat(),
                      "servings": 4, "source_url": None, "score": 0.5})
    return {"timezone": TZ, "start_date": START.isoformat(), "requested_days": len(meals), "buffer_minutes": 15,
            "planned_meals": len(meals), "already_scheduled_days": 0, "unavailable_days": 0, "unmatched_days": 0,
            "total_cooking_minutes": 40 * len(meals), "requires_confirmation": True, "calendar_events_created": 0,
            "meals": meals, "planning_preferences": {"query": "dinner", "include_ingredients": [], "exclude_ingredients": [],
                                                      "max_time_minutes": None, "cooking_start": "16:00:00", "meal_time": "18:00:00"}}


@pytest.fixture()
def shop(kroger):
    """Recipes + prices: pricey (A,B,C), cheap (X,Y,Z); A and B share butter."""
    prices(kroger, butter=4.0, garlic=1.0, onion=1.0, tomato=1.0, lemon=1.0, basil=2.0, eggs=3.0,
           carrots=1.5, chicken_breast=10.0, all_purpose_flour=2.0, cheddar_cheese=5.0)
    save("a", "Alpha", ["butter", "garlic"])
    save("b", "Bravo", ["butter", "onion"])
    save("c", "Charlie", ["tomato", "lemon"])
    save("x", "Xray", ["chicken_breast", "cheddar_cheese"])
    return kroger


# ---- money helpers -------------------------------------------------------------


def test_weekly_budget_is_monthly_over_4_33():
    assert planning.weekly_budget(BudgetSettings(amount=433, period="monthly")) == 100.0
    assert planning.weekly_budget(BudgetSettings(amount=120, period="weekly")) == 120.0
    assert planning.weekly_budget(BudgetSettings(amount=None)) is None
    assert planning.weekly_budget(BudgetSettings(amount=0)) is None


# ---- marginal cost ---------------------------------------------------------------


def test_marginal_cost_favors_shared_ingredients(shop):
    session, _ = planning.open_session(USER)
    # plan already buys butter + garlic (A): adding B only costs onion, C costs tomato + lemon
    assert session.marginal("b", ["a"]) == 1.0
    assert session.marginal("c", ["a"]) == 2.0
    assert session.marginal("b", []) == 5.0
    assert session.share_of_cost_bought("b", ["a"]) > session.share_of_cost_bought("c", ["a"])


def test_picker_weights_shared_recipes_higher(shop):
    session, _ = planning.open_session(USER)
    session.weekly = 100.0
    session.plan_ids = ["a"]

    class Rng:
        def choices(self, population, weights, k):
            self.weights = list(weights)
            return [population[self.weights.index(max(self.weights))]]

    rng = Rng()
    # same rank position would give equal weight; B shares butter with A, C doesn't
    pick = session.picker(2, rng)
    chosen = pick([{"recipe_id": "c", "status": "proposed"}, {"recipe_id": "b", "status": "proposed"}])
    assert chosen["recipe_id"] == "b"  # C ranks first but B's shared butter outweighs it


# ---- plan cost -----------------------------------------------------------------


def test_plan_cost_prices_each_ingredient_once_and_reports_marginals(shop):
    set_budget(100)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a", "date": "d1"}, {"recipe_id": "b", "date": "d2"}])
    assert out["status"] == "ok"
    assert out["estimated_total"] == 6.0  # butter 4 once + garlic 1 + onion 1
    by_id = {m["recipe_id"]: m for m in out["meals"]}
    assert by_id["a"]["cost"] == 5.0 and by_id["b"]["cost"] == 5.0
    assert by_id["a"]["marginal_cost"] == 1.0  # only garlic would go if A were dropped
    assert by_id["b"]["marginal_cost"] == 1.0
    assert out["budget"] == 100.0 and out["remaining"] == 94.0 and out["over_by"] is None and out["state"] == "green"
    assert sum(1 for c in shop.calls if c[0] == "butter") == 1  # one lookup for the shared ingredient


def test_plan_cost_excludes_pantry_and_flags_sales_and_unpriced(shop):
    from app.modules import pantry

    set_budget(100)
    pantry.add_item(USER, "Garlic")
    shop.by_term["onion"] = [match("Onion", regular=3.0, promo=1.0)]
    shop.by_term["tomato"] = []
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}, {"recipe_id": "b"}, {"recipe_id": "c"}])
    assert out["estimated_total"] == 6.0 - 1.0 + 1.0 - 1.0 + 1.0  # butter 4 + onion(sale) 1 + lemon 1 ; garlic in pantry
    assert out["sale_items"] == ["onion"]
    assert [m["on_sale"] for m in out["meals"]] == [False, True, False]
    assert {"name": "tomato", "reason": "No Kroger matches found", "meal": "Charlie"} in out["unpriced"]
    assert [p["name"] for p in out["in_pantry"]] == ["garlic"]


def test_plan_cost_states_amber_and_red(shop):
    set_budget(10)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}, {"recipe_id": "b"}])  # 6 of 10 = green
    assert out["state"] == "green"
    set_budget(7)  # 6 of 7 = 86% -> amber
    assert planning.estimate_plan_cost(USER, [{"recipe_id": "a"}, {"recipe_id": "b"}])["state"] == "amber"
    set_budget(4)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}, {"recipe_id": "b"}])
    assert out["state"] == "red" and out["over_by"] == 2.0 and out["remaining"] == -2.0


def test_cap_overrides_the_saved_budget(shop):
    set_budget(100)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}], cap=3.0)
    assert out["budget"] == 3.0 and out["budget_source"] == "cap" and out["over_by"] == 2.0


# ---- unavailable states --------------------------------------------------------


def test_unavailable_when_kroger_not_configured(client, monkeypatch):
    from app.modules.shop import kroger_client

    monkeypatch.setattr(kroger_client, "configured", lambda: False)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}])
    assert out["status"] == "unavailable" and out["reason"] == "not_configured"


def test_unavailable_when_no_store(client, monkeypatch):
    from app.modules.shop import kroger_client

    monkeypatch.setattr(kroger_client, "configured", lambda: True)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}])
    assert out["status"] == "unavailable" and out["reason"] == "no_store"
    assert "choose a Kroger store" in out["message"]


def test_unavailable_when_every_lookup_fails_but_partial_failures_are_unpriced(shop):
    shop.by_term["butter"] = kroger_error()
    shop.by_term["garlic"] = kroger_error()
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}])
    assert out["status"] == "unavailable" and out["reason"] == "lookup_failed"
    planning_cache_reset = __import__("app.modules.budget.pricing", fromlist=["x"]).clear_cache
    planning_cache_reset()
    shop.by_term["garlic"] = [match("Garlic", regular=1.0)]
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}])
    assert out["status"] == "ok" and out["estimated_total"] == 1.0
    assert out["unpriced"][0]["name"] == "butter" and "Kroger lookup failed" in out["unpriced"][0]["reason"]


def test_lookup_cap_marks_the_rest_unpriced(shop, monkeypatch):
    monkeypatch.setattr(planning, "MAX_LOOKUPS_PER_RUN", 1)
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a"}])
    assert len(out["grocery"]) == 1
    assert "limit" in out["unpriced"][0]["reason"]


def test_missing_recipe_is_unpriced_not_an_error(shop):
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "ghost", "meal_name": "Ghost soup"}])
    assert out["status"] == "ok" and out["estimated_total"] == 0
    assert out["unpriced"][0]["name"] == "Ghost soup"


# ---- drafting ------------------------------------------------------------------


def _seed_pricey_and_cheap(kroger):
    for n in range(3):
        save(f"hi{n}", f"Pricey {n}", [f"hi_{n}"])
        kroger.by_term[f"hi {n}"] = [match("fancy", regular=40.0)]
    for n in range(3):
        save(f"lo{n}", f"Cheap {n}", [f"lo_{n}"])
        kroger.by_term[f"lo {n}"] = [match("simple", regular=5.0)]


def _hits(cal):
    cal.hits = [search_hit("hi0", "Pricey 0", .9), search_hit("hi1", "Pricey 1", .8), search_hit("lo0", "Cheap 0", .7),
                search_hit("lo1", "Cheap 1", .6), search_hit("lo2", "Cheap 2", .5), search_hit("hi2", "Pricey 2", .4)]


def _seeded(monkeypatch, seed):
    from app.modules.calendar import meal_planner

    monkeypatch.setattr(meal_planner.random, "Random", lambda: _REAL_RANDOM(seed))


@pytest.fixture()
def fake_ingredients(monkeypatch):
    """Ingredient ids like hi_0 aren't in the catalog; give the budget code a stand-in entry."""
    from types import SimpleNamespace

    from app.modules.ingredients import service

    real = service.get_ingredient
    monkeypatch.setattr(service, "get_ingredient", lambda i: real(i) or SimpleNamespace(id=i, aliases=[i.replace("_", " ")]))


def test_drafting_stays_under_budget_when_possible(kroger, calendar, monkeypatch, fake_ingredients):
    _seed_pricey_and_cheap(kroger)
    _hits(calendar)
    set_budget(30)  # three cheap meals cost 15; one pricey meal alone would blow it
    for seed in range(25):
        _seeded(monkeypatch, seed)
        plan = draft()
        assert plan["planned_meals"] == 3
        assert plan["budget"]["status"] == "ok"
        assert plan["budget"]["estimated_total"] <= 30, [m["meal_name"] for m in plan["meals"]]


def test_without_a_budget_drafting_is_unchanged(kroger, calendar, monkeypatch, fake_ingredients):
    """No saved budget -> the normal rank-weighted pick (which does choose pricey meals sometimes)."""
    _seed_pricey_and_cheap(kroger)
    _hits(calendar)
    totals = []
    for seed in range(25):
        _seeded(monkeypatch, seed)
        totals.append(draft()["budget"]["estimated_total"])
    assert max(totals) > 30  # the same data that the budget-aware draft keeps under 30


def test_no_budget_picks_exactly_what_the_old_code_picked(kroger, calendar, monkeypatch, fake_ingredients):
    from app.modules.shop import kroger_client

    _seed_pricey_and_cheap(kroger)
    _hits(calendar)
    seen = []
    for configured in (False, True):  # Kroger off entirely vs on with no budget saved
        monkeypatch.setattr(kroger_client, "configured", lambda c=configured: c)
        _seeded(monkeypatch, 7)
        seen.append([(m["date"], m.get("recipe_id")) for m in draft()["meals"]])
    assert seen[0] == seen[1]


def test_prefers_shared_ingredients_when_drafting(kroger, calendar, monkeypatch):
    """Two days; first pick is forced to A; the second should usually be B (shares butter) not C."""
    prices(kroger, butter=4.0, garlic=1.0, onion=1.0, tomato=1.0, lemon=1.0)
    save("a", "Alpha", ["butter", "garlic"])
    save("b", "Bravo", ["butter", "onion"])
    save("c", "Charlie", ["tomato", "lemon"])
    calendar.hits = [search_hit("a", "Alpha", .9), search_hit("c", "Charlie", .8), search_hit("b", "Bravo", .7)]
    set_budget(100)
    second = []
    for seed in range(40):
        _seeded(monkeypatch, seed)
        plan = draft(days=2)
        recipes = {m["recipe_id"] for m in plan["meals"]}
        if "a" in recipes:
            second.append(("b" in recipes, "c" in recipes))
    assert sum(b for b, _ in second) > sum(c for _, c in second)


def test_a_failing_pick_falls_back_to_normal_drafting(kroger, calendar, monkeypatch, fake_ingredients):
    _seed_pricey_and_cheap(kroger)
    _hits(calendar)
    set_budget(30)
    monkeypatch.setattr(planning.Session, "picker", lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    plan = draft()
    assert plan["planned_meals"] == 3


def test_plan_has_an_unavailable_summary_without_a_store(client, calendar, monkeypatch):
    from app.modules.shop import kroger_client

    monkeypatch.setattr(kroger_client, "configured", lambda: True)
    save("a", "Alpha", ["butter"])
    calendar.hits = [search_hit("a", "Alpha", .9)]
    plan = draft(days=1)
    assert plan["planned_meals"] == 1
    assert plan["budget"]["status"] == "unavailable" and plan["budget"]["reason"] == "no_store"


# ---- intent phrases ------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "make it cheaper", "Make this plan cheaper", "cheaper", "less expensive", "Can you make it less expensive?",
    "save money", "Save me some money", "lower the cost", "Lower the total", "cut the cost", "cut costs",
    "fit my budget", "make it fit my budget", "under budget", "get it under budget", "stay within my budget",
])
def test_whole_plan_cheaper_phrases(text):
    intent = plan_edits.parse(text)
    assert intent is not None and intent.kind == "cheaper", text


@pytest.mark.parametrize("text,cap", [
    ("keep it under $120", 120), ("Keep it under $85.50", 85.5), ("stay under $90", 90), ("budget of $100", 100),
    ("a budget of 75 dollars", 75), ("keep the plan below $60", 60), ("$110 budget", 110), ("come in under 95 bucks", 95),
])
def test_cap_phrases(text, cap):
    intent = plan_edits.parse(text)
    assert intent is not None and intent.kind == "cap" and intent.cap == cap, text


@pytest.mark.parametrize("text,day", [
    ("swap Tuesday for something cheaper", "Tuesday"), ("something cheaper for Friday", "Friday"),
    ("replace Wednesday with something cheaper", "Wednesday"), ("make Thursday cheaper", "Thursday"),
    ("Can we get something cheaper on monday?", "Monday"),
])
def test_cheaper_day_phrases(text, day):
    intent = plan_edits.parse(text)
    assert intent is not None and intent.kind == "cheaper_day" and intent.day == day, text


@pytest.mark.parametrize("text", [
    "I only have 30 minutes on Tuesday", "keep it under 30 minutes", "Swap Tuesday and Wednesday", "Remove Friday's dinner",
    "plan cheaper dinners for next week", "what is cheaper?", "Replace Monday's meal with tacos", "hello",
])
def test_non_budget_messages_are_ignored(text):
    assert plan_edits.parse(text) is None, text


def test_two_days_asks_which(shop):
    plan = plan_from(["a", "b"])
    result = plan_edits.handle(USER, "swap Monday and Tuesday for something cheaper", TZ, plan)
    assert "Which day" in result.message and result.plan is plan


def test_budget_intents_need_a_draft(shop):
    assert plan_edits.handle(USER, "make it cheaper", TZ, None) is None


# ---- refining ------------------------------------------------------------------


def _cheaper_world(shop, calendar):
    save("lo", "Cheap one", ["tomato", "lemon"])
    save("lo2", "Cheap two", ["onion"])
    calendar.hits = [search_hit("lo", "Cheap one", .5), search_hit("lo2", "Cheap two", .4)]


def test_make_it_cheaper_reduces_the_cost_until_under_budget(shop, calendar):
    _cheaper_world(shop, calendar)
    set_budget(8)
    plan = plan_from(["x", "a", "b"])  # chicken+cheddar 15, A 5, B (butter shared) 1 -> 21
    before = planning.estimate_plan_cost(USER, plan["meals"])["estimated_total"]
    result = chat("make it cheaper", plan)
    after = result["data"]
    assert before == 21.0
    assert after["budget"]["estimated_total"] < before
    assert after["budget"]["estimated_total"] <= 8
    assert "Swapped" in result["message"] and "Monday: X →" in result["message"]  # the priciest meal went first
    assert result["calendar_events_created"] == 0 and result["requires_confirmation"]


def test_make_it_cheaper_stops_when_there_are_no_better_options(shop, calendar):
    calendar.hits = []  # nothing to swap in
    plan = plan_from(["x", "a"])
    set_budget(1)
    result = chat("make it cheaper", plan)
    assert "couldn't find cheaper" in result["message"]
    assert [m["recipe_id"] for m in result["data"]["meals"]] == ["x", "a"]


def test_swap_a_day_for_something_cheaper(shop, calendar):
    _cheaper_world(shop, calendar)
    plan = plan_from(["x", "a"])
    result = chat("swap Monday for something cheaper", plan)
    meals = result["data"]["meals"]
    assert meals[0]["recipe_id"] in ("lo", "lo2") and meals[1]["recipe_id"] == "a"
    assert result["data"]["budget"]["estimated_total"] < 20.0


def test_keep_it_under_n_sets_a_plan_cap_and_trims(shop, calendar):
    _cheaper_world(shop, calendar)
    set_budget(500)  # plenty — the cap is what binds
    plan = plan_from(["x", "a"])
    result = chat("keep it under $12", plan)
    data = result["data"]
    assert data["budget_cap"] == 12.0
    assert data["budget"]["budget_source"] == "cap" and data["budget"]["budget"] == 12.0
    assert data["budget"]["estimated_total"] <= 12.0
    # the cap survives the next edit and the summary keeps using it
    again = chat("Remove Tuesday's dinner", data)
    assert again["data"]["budget_cap"] == 12.0 and again["data"]["budget"]["budget"] == 12.0


def test_keep_it_under_when_already_under_changes_nothing(shop, calendar):
    _cheaper_world(shop, calendar)
    plan = plan_from(["a"])
    result = chat("stay under $50", plan)
    assert [m["recipe_id"] for m in result["data"]["meals"]] == ["a"]
    assert "already fits" in result["message"]


def test_plan_edits_recompute_the_budget_summary(shop, calendar):
    set_budget(100)
    plan = plan_from(["x", "a", "b"])
    plan["budget"] = planning.estimate_plan_cost(USER, plan["meals"])
    total = plan["budget"]["estimated_total"]
    result = chat("Remove Monday's dinner", plan)
    assert result["data"]["planned_meals"] == 2
    assert result["data"]["budget"]["estimated_total"] == total - 15.0
    assert len(result["data"]["budget"]["meals"]) == 2


def test_budget_edits_when_prices_are_unavailable_leave_the_plan_alone(client, calendar, monkeypatch):
    from app.modules.shop import kroger_client

    monkeypatch.setattr(kroger_client, "configured", lambda: False)
    plan = plan_from(["x", "a"])
    result = chat("make it cheaper", plan)
    assert [m["recipe_id"] for m in result["data"]["meals"]] == ["x", "a"]
    assert "can't compare costs" in result["message"]
    assert result["data"]["budget"]["status"] == "unavailable"


def test_agent_tool_wrappers(shop, calendar):
    from app.modules.calendar import agent_tools

    _cheaper_world(shop, calendar)
    assert agent_tools.estimate_plan_cost(USER, [{"recipe_id": "a"}])["estimated_total"] == 5.0
    swaps = agent_tools.find_cheaper_swap(USER, plan_from(["x", "a"]), "Monday", TZ)
    assert swaps and swaps[0]["marginal_cost"] <= swaps[-1]["marginal_cost"]


# ---- over-budget summary (the confirm guard in the UI reads these fields) --------


def test_over_budget_summary_carries_the_numbers_for_the_confirm_guard(shop, calendar):
    set_budget(10)
    plan = plan_from(["x", "a"])
    planning.attach(plan, USER)
    b = plan["budget"]
    assert b["state"] == "red" and b["over_by"] == 10.0 and b["budget"] == 10.0 and b["estimated_total"] == 20.0


# ---- recipe id on events -----------------------------------------------------------


def test_new_events_store_the_recipe_id(tmp_data, monkeypatch):
    from app.modules.calendar import google_client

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
    start = datetime.now(ZoneInfo(TZ)) + timedelta(days=2)
    google_client.create_cooking_event("rt", meal_name="Alpha", start=start, end=start + timedelta(hours=1),
                                       event_id="e1", recipe_id="thyme-123")
    assert sent["extendedProperties"]["private"] == {"source": "thyme", "event_type": "cooking", "thyme_meal_name": "Alpha", "thyme_recipe_id": "thyme-123"}
    sent.clear()
    google_client.create_cooking_event("rt", meal_name="Alpha", start=start, end=start + timedelta(hours=1), event_id="e2")
    assert "thyme_recipe_id" not in sent["extendedProperties"]["private"]


def test_confirm_endpoint_passes_the_recipe_id(client, monkeypatch):
    from app.modules.calendar import google_client
    from app.modules.settings.store import get_store
    from app.modules.shared import config

    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "id")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "secret")
    store = get_store()
    settings = store.get(USER)
    settings.google_refresh_token = "rt"
    store.save(settings)
    captured = {}
    monkeypatch.setattr(google_client, "list_busy_windows", lambda *a, **k: [])
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: [])

    def create(token, **kwargs):
        captured.update(kwargs)
        return {"id": "evt", "summary": "Cook: Alpha"}

    monkeypatch.setattr(google_client, "create_cooking_event", create)
    start = datetime.now(ZoneInfo(TZ)) + timedelta(days=2)
    body = {"meal_name": "Alpha", "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(), "confirmed": True}
    assert client.post("/api/calendar/cooking-events", json={**body, "recipe_id": "thyme-9"}).status_code == 201
    assert captured["recipe_id"] == "thyme-9"
    captured.clear()
    assert client.post("/api/calendar/cooking-events", json={**body, "start": (start + timedelta(days=1)).isoformat(),
                                                             "end": (start + timedelta(days=1, hours=1)).isoformat()}).status_code == 201
    assert "recipe_id" not in captured  # older callers unchanged
    assert client.post("/api/calendar/cooking-events", json={**body, "recipe_id": "bad id!"}).status_code == 422


# ---- matching old events to recipes ----------------------------------------------------


def test_title_matching_exact_then_normalized_and_prefers_my_copy(client):
    save("mine", "Lemon Chicken", ["lemon"])
    save("thyme-1", "Lemon Chicken", ["lemon"], owner=SHARED_USER_ID)
    save("thyme-2", "Garlic Butter Noodles", ["garlic"], owner=SHARED_USER_ID)
    save("mine2", "Mom's Chili!", ["onion"])
    assert week.match_recipe_by_title(USER, "Lemon Chicken") == "mine"  # exact, own copy first
    assert week.match_recipe_by_title(USER, "Garlic Butter Noodles") == "thyme-2"
    assert week.match_recipe_by_title(USER, "garlic  butter noodles") == "thyme-2"  # normalized
    assert week.match_recipe_by_title(USER, "Cook: Moms Chili") == "mine2"
    assert week.match_recipe_by_title(USER, "Something Else") is None
    assert week.match_recipe_by_title(USER, "") is None


# ---- the Budget page's week ------------------------------------------------------------


@pytest.fixture()
def connected(client, monkeypatch):
    from app.modules.calendar import google_client
    from app.modules.settings.store import get_store

    store = get_store()
    settings = store.get(USER)
    settings.google_refresh_token = "rt"
    store.save(settings)
    events = []
    monkeypatch.setattr(google_client, "list_thyme_cooking_events", lambda *a, **k: list(events))
    return events


def _event(name, day, recipe_id=None):
    start = datetime.combine(START + timedelta(days=day), time(17, 0), tzinfo=ZoneInfo(TZ))
    return {"meal_name": name, "start": start.isoformat(), "end": (start + timedelta(hours=1)).isoformat(),
            "event_id": f"e{day}", "recipe_id": recipe_id}


def test_week_endpoint_prices_confirmed_meals_with_stored_and_matched_recipes(client, shop, connected):
    set_budget(50)
    connected += [_event("Alpha", 0, "a"), _event("Bravo", 1), _event("Mystery meal", 2)]  # B matched by title
    body = client.get(f"/api/budget/week?start={START.isoformat()}&timezone_name={TZ}").json()
    assert body["calendar_connected"] is True
    by_name = {e["meal_name"]: e for e in body["events"]}
    assert by_name["Alpha"]["matched_by"] == "event" and by_name["Bravo"]["matched_by"] == "title"
    assert by_name["Mystery meal"]["recipe_id"] is None and by_name["Mystery meal"]["cost"] is None
    budget = body["budget"]
    assert budget["estimated_total"] == 6.0 and budget["budget"] == 50.0 and budget["remaining"] == 44.0
    assert {g["name"] for g in budget["grocery"]} == {"butter", "garlic", "onion"}
    assert any(u["name"] == "Mystery meal" for u in budget["unpriced"])
    assert body["week_start"] == "2030-03-03"  # weeks start on Sunday, as on the Plan page


def test_week_endpoint_states_without_calendar_or_prices(client, monkeypatch):
    from app.modules.shop import kroger_client

    body = client.get("/api/budget/week").json()
    assert body["calendar_connected"] is False and "Google Calendar" in body["budget"]["message"]


def test_week_endpoint_without_a_store_says_prices_unavailable(client, connected, monkeypatch):
    from app.modules.shop import kroger_client

    monkeypatch.setattr(kroger_client, "configured", lambda: True)
    connected.append(_event("Alpha", 0, "a"))
    body = client.get(f"/api/budget/week?start={START.isoformat()}").json()
    assert body["budget"]["status"] == "unavailable" and body["budget"]["reason"] == "no_store"
    assert len(body["events"]) == 1


def test_week_endpoint_rejects_a_bad_time_zone(client):
    assert client.get("/api/budget/week?timezone_name=Mars/Base").status_code == 400
