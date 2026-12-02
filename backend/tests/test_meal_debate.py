"""Choose recipes, step 2: the debate (models faked)."""

from __future__ import annotations

import threading

import pytest

ME, OTHER = {"X-User-Id": "alice"}, {"X-User-Id": "mallory"}


def _recipe(title, ingredients, **extra):
    from app.modules.recipes.schemas import Ingredient, Recipe

    return Recipe(
        user_id="alice", recipe_id=title.lower().replace(" ", "-"), source="upload",
        title=title, ingredients=[Ingredient(name=n) for n in ingredients], **extra,
    )


RECIPES = [
    _recipe("Taco Soup", ["ground beef", "beans"], total_time_minutes=40, servings=4),
    _recipe("Shepherds Pie", ["ground beef", "potato"], total_time_minutes=90, servings=6),
    _recipe("Chicken Picatta", ["chicken breast", "lemon"], total_time_minutes=45),
    _recipe("Pancakes", ["flour", "milk"], total_time_minutes=20, servings=4),
]


def _facts(priorities=("variety", "quick", "pantry"), meals=None, leftovers=1):
    from app.modules.shop import meal_debate, meal_plan
    from app.modules.shop.schemas import MealCandidate, MealPlanRequest, MealShortlist

    req = MealPlanRequest(meals=meals or {"breakfast": 1, "dinner": 3}, servings=2,
                          priorities=list(priorities), leftovers=leftovers)
    short = MealShortlist(slots={m: n for m, n in req.meals.items() if n})
    for r in RECIPES:
        types, _ = meal_plan.meal_types(r)
        for meal in types:
            if meal in short.slots:
                short.candidates.setdefault(meal, []).append(MealCandidate(
                    recipe_id=r.recipe_id, title=r.title, meal_types=types,
                    meal_types_guessed=True, servings=r.servings,
                    total_time_minutes=r.total_time_minutes,
                    ingredients=[i.name for i in r.ingredients],
                ))
    return meal_debate._Facts(req, short, {r.recipe_id: r for r in RECIPES})


def _meal(day, meal, recipe, left=None):
    from app.modules.shop.meal_debate import _Meal

    return _Meal(day=day, meal=meal, recipe=recipe, leftovers_from_day=left, why="because")


def test_facts_give_short_ids_and_slots():
    facts = _facts()
    assert [c.title for sid, c in facts.ids.items() if sid.startswith("d")] == [
        "Taco Soup", "Shepherds Pie", "Chicken Picatta"]
    assert facts.ids["b1"].title == "Pancakes"
    assert facts.slots == [(1, "breakfast"), (1, "dinner"), (2, "dinner"), (3, "dinner")]
    text = facts.text()
    assert "d1 | Taco Soup | 40 min | serves 4 | uses: ground beef, beans" in text
    assert "d3 | Chicken Picatta | 45 min | serves ? | uses:" in text
    assert "Day 1: breakfast, dinner" in text


def test_check_enforces_the_rules():
    from app.modules.shop.meal_debate import _check

    facts = _facts()
    good = [_meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1"),
            _meal(2, "dinner", "d2"), _meal(3, "dinner", "d1", left=1)]
    meals, problems = _check(good, facts)
    assert problems == []
    assert meals[-1].leftovers_from_day == 1 and meals[-1].title == "Taco Soup"

    bad = [
        _meal(1, "breakfast", "d1"),          # not a breakfast
        _meal(1, "dinner", "x9"),             # unknown id
        _meal(2, "dinner", "d2"),
        _meal(3, "dinner", "d2"),             # cooked twice
        _meal(4, "dinner", "d3"),             # no such slot
    ]
    meals, problems = _check(bad, facts)
    text = " ".join(problems)
    assert "isn't a breakfast candidate" in text
    assert "'x9' isn't a candidate id" in text
    assert "already cooked" in text
    assert "Day 4 dinner isn't a slot" in text
    assert "Not filled: Day 1 breakfast, Day 1 dinner, Day 3 dinner." in text

    # Leftovers need allowing, and an earlier day's cooking.
    _, problems = _check([_meal(2, "dinner", "d1", left=1)], _facts(leftovers=0))
    assert "leftovers aren't allowed in this plan" in " ".join(problems)
    _, problems = _check([_meal(2, "dinner", "d1", left=1)], facts)
    assert "must come from a recipe cooked on an earlier day" in " ".join(problems)
    # And they keep 3 days.
    week = _facts(meals={"dinner": 5}, leftovers=3)
    _, problems = _check([_meal(1, "dinner", "d1"), _meal(5, "dinner", "d1", left=1)],
                         week)
    assert "leftovers keep 3 days at most" in " ".join(problems)
    _, problems = _check([_meal(1, "dinner", "d1"), _meal(4, "dinner", "d1", left=1)],
                         week)
    assert not any("keep" in p for p in problems)
    # And no more often than allowed.
    once = _facts(meals={"dinner": 3}, leftovers=1)
    _, problems = _check([_meal(1, "dinner", "d1"), _meal(2, "dinner", "d1", left=1),
                          _meal(3, "dinner", "d1", left=1)], once)
    assert "Day 3 dinner: Taco Soup is already eaten again 1 time, the most allowed." in problems
    twice = _facts(meals={"dinner": 3}, leftovers=2)
    _, problems = _check([_meal(1, "dinner", "d1"), _meal(2, "dinner", "d1", left=1),
                          _meal(3, "dinner", "d1", left=1)], twice)
    assert problems == []


def test_batches_cover_leftovers():
    from app.modules.shop.meal_debate import _check, batches

    facts = _facts()  # 2 servings per meal
    meals, _ = _check([
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1"),
        _meal(2, "dinner", "d1", left=1), _meal(3, "dinner", "d3"),
    ], facts)
    out = {(p.day, p.meal): p.batches for p in batches(meals, facts)}
    assert out[(1, "dinner")] == 1.0  # 4 eaters, serves 4
    assert out[(1, "breakfast")] == 0.5  # 2 eaters, serves 4
    assert out[(3, "dinner")] == 1.0  # serves unknown
    assert any("don't say how many they serve" in n for n in facts.notes)


class FakeModel:
    """The planner drafts, then gives `finals` in turn; checkers suggest a swap."""

    def __init__(self, finals, draft=None):
        self.finals = list(finals)
        self.draft = draft or [
            _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1"),
            _meal(2, "dinner", "d2"), _meal(3, "dinner", "d3"),
        ]
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, user_id, prefix, task, schema, *, planner):
        from app.modules.shop.meal_debate import _Check, _PlannerAnswer, _Swap

        with self.lock:
            self.calls.append((planner, prefix, task))
        if schema is _PlannerAnswer and "Your draft:" not in task:
            assert planner
            return _PlannerAnswer(meals=self.draft, reasoning="Balanced."), 0.03
        if schema is _Check:
            assert not planner
            return _Check(verdict="Could be better.", swaps=[
                _Swap(day=3, meal="dinner", recipe="d1", leftovers_from_day=1,
                      reason="One less recipe to cook."),
                _Swap(day=9, meal="dinner", recipe="d1", reason="Not a slot."),
            ]), 0.001
        assert schema is _PlannerAnswer and planner
        with self.lock:
            meals = self.finals.pop(0)
        return _PlannerAnswer(meals=meals, decisions=["Took the leftovers swap."],
                              reasoning="A good week.", trade_offs=["Less variety."]), 0.004


@pytest.fixture()
def app(client, monkeypatch):
    from app.modules.recipes.store import get_recipe_store
    from app.modules.shop import meal_debate

    for r in RECIPES:
        get_recipe_store().put(r)
    monkeypatch.setattr(meal_debate, "_spawn", lambda target: target())
    monkeypatch.setattr(meal_debate, "_jobs", {})
    return client


BODY = {"meals": {"breakfast": 1, "dinner": 3}, "servings": 2,
        "priorities": ["variety", "quick", "pantry"], "leftovers": 1}


def _shortlist_id(app, body=BODY):
    res = app.post("/api/shop/plan/shortlist", json=body, headers=ME)
    assert res.status_code == 200, res.text
    return res.json()["shortlist_id"]


def _run(app, fake, monkeypatch):
    from app.modules.shop import meal_debate

    monkeypatch.setattr(meal_debate, "_ask", fake)
    started = app.post("/api/shop/plan/debate",
                       json={"shortlist_id": _shortlist_id(app)}, headers=ME)
    assert started.status_code == 200, started.text
    return app.get(f"/api/shop/plan/debate/{started.json()['debate_id']}", headers=ME).json()


def test_planner_drafts_checkers_suggest_planner_decides(app, monkeypatch):
    fake = FakeModel([[
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d2"),
        _meal(2, "dinner", "d1"), _meal(3, "dinner", "d2", left=1),
    ]])
    debate = _run(app, fake, monkeypatch)

    assert debate["status"] == "done", debate
    draft, *checks = debate["turns"]
    assert draft["role"] == "planner" and draft["argument"] == "Balanced."
    assert [m["title"] for m in draft["meals"]] == [
        "Pancakes", "Chicken Picatta", "Shepherds Pie", "Taco Soup"]
    assert [(c["role"], c["rank"], c["priority"]) for c in checks] == [
        ("checker", 1, "Variety (no repeated protein or cuisine)"),
        ("checker", 2, "Quick to make"),
        ("checker", 3, "Use ingredients I already have"),
    ]
    # The swap is described against the draft; the bad slot is dropped.
    assert checks[0]["swaps"] == [
        "Day 3 dinner: Taco Soup → Chicken Picatta (leftovers from day 1). "
        "One less recipe to cook."]

    plan = {(p["day"], p["meal"]): p for p in debate["plan"]}
    assert plan[(1, "dinner")]["title"] == "Shepherds Pie"
    assert plan[(1, "dinner")]["batches"] == 1.0  # 4 eaters of a 6-serving recipe
    assert plan[(3, "dinner")]["leftovers_from_day"] == 1
    assert debate["decisions"] == ["Took the leftovers swap."]
    assert debate["summary"] == "A good week."
    assert debate["cost"] == pytest.approx(0.03 + 3 * 0.001 + 0.004)

    # Every call starts with the same priorities and facts (cacheable).
    prefixes = {prefix for _, prefix, _ in fake.calls}
    assert len(prefixes) == 1
    prefix = prefixes.pop()
    assert "1. Variety (no repeated protein or cuisine):" in prefix
    assert "3. Use ingredients I already have:" in prefix
    assert "eaten again once" in prefix
    assert "d1 | Chicken Picatta" in prefix
    # Checkers see the draft with ids (the shortlist sorts by title here);
    # the planner sees every checker.
    check_tasks = [t for planner, _, t in fake.calls if not planner]
    assert all("Day 1 dinner: d1 Chicken Picatta" in t for t in check_tasks)
    final_task = [t for planner, _, t in fake.calls if planner][-1]
    assert 'Checker for "Use ingredients I already have" (their number 3)' in final_task

    # Someone else can't read it.
    other = app.get(f"/api/shop/plan/debate/{debate['debate_id']}", headers=OTHER)
    assert other.status_code == 404


def test_planner_gets_one_retry_then_gaps_are_filled(app, monkeypatch):
    half = [_meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1")]
    fake = FakeModel([half, half])
    debate = _run(app, fake, monkeypatch)
    assert debate["status"] == "done"
    retry = [t for planner, _, t in fake.calls if planner][-1]
    assert "Your last plan had problems" in retry and "Not filled" in retry
    titles = [p["title"] for p in debate["plan"]]
    assert len(titles) == 4 and len(set(titles[1:])) == 3
    assert "Filled in by the app" in debate["plan"][2]["why"]


def test_failures_are_reported(app, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("boom")

    debate = _run(app, broken, monkeypatch)
    assert debate["status"] == "failed"
    assert debate["error"] == "Planning stopped unexpectedly."


def test_cost_counts_cached_tokens_at_the_cache_price():
    from app.modules.shop.meal_debate import _cost

    usage = {"input_tokens": 1_000, "output_tokens": 1_000,
             "cache_read_input_tokens": 24_000, "cache_creation_input_tokens": 0}
    # 1k fresh at $2/M + 24k cached at $0.10/M + 1k out at $10/M
    assert _cost("claude-sonnet-5-5", usage) == pytest.approx(0.002 + 0.0024 + 0.01)
    written = {"input_tokens": 1_000, "output_tokens": 0,
               "cache_creation_input_tokens": 24_000}
    assert _cost("claude-sonnet-5-5", written) == pytest.approx(0.002 + 0.06)


def test_plans_from_the_shortlist_that_was_shown(app, monkeypatch):
    from app.modules.recipes.store import get_recipe_store
    from app.modules.shop import meal_debate

    fake = FakeModel([[
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1"),
        _meal(2, "dinner", "d2"), _meal(3, "dinner", "d3"),
    ]])
    monkeypatch.setattr(meal_debate, "_ask", fake)
    shown = _shortlist_id(app)
    # A recipe added after the shortlist was shown isn't planned with.
    get_recipe_store().put(_recipe("Beef Stew", ["beef"], total_time_minutes=60, servings=4))
    started = app.post("/api/shop/plan/debate", json={"shortlist_id": shown}, headers=ME)
    assert started.status_code == 200, started.text
    prefix = fake.calls[0][1]
    assert "Shepherds Pie" in prefix and "Beef Stew" not in prefix


def test_unknown_or_others_shortlist_is_refused(app):
    shown = _shortlist_id(app)
    for headers, body in [
        (OTHER, {"shortlist_id": shown}),
        (ME, {"shortlist_id": "0" * 32}),
    ]:
        res = app.post("/api/shop/plan/debate", json=body, headers=headers)
        assert res.status_code == 404
        assert "Find recipes again" in res.json()["detail"]
    assert app.post("/api/shop/plan/debate", json=BODY, headers=ME).status_code == 422


def test_one_plan_at_a_time_per_person(app, monkeypatch):
    from app.modules.recipes.store import get_recipe_store
    from app.modules.shop import meal_debate

    held = []
    monkeypatch.setattr(meal_debate, "_spawn", held.append)  # still running
    shown = _shortlist_id(app)
    first = app.post("/api/shop/plan/debate", json={"shortlist_id": shown}, headers=ME)
    assert first.status_code == 200
    again = app.post("/api/shop/plan/debate", json={"shortlist_id": shown}, headers=ME)
    assert again.status_code == 409
    assert "already being made" in again.json()["detail"]
    assert len(held) == 1  # no second paid run was started

    # Someone else isn't blocked.
    for r in RECIPES:
        get_recipe_store().put(r.model_copy(update={"user_id": "mallory"}))
    theirs = app.post("/api/shop/plan/shortlist", json=BODY, headers=OTHER).json()
    res = app.post("/api/shop/plan/debate",
                   json={"shortlist_id": theirs["shortlist_id"]}, headers=OTHER)
    assert res.status_code == 200

    # Once the first plan finishes, a new one can start.
    monkeypatch.setattr(meal_debate, "_ask", FakeModel([[]]))
    held[0]()
    assert app.post("/api/shop/plan/debate", json={"shortlist_id": shown},
                    headers=ME).status_code == 200


def test_cost_is_kept_when_planning_fails(app, monkeypatch):
    from app.modules.shop.meal_debate import _Check, _PlannerAnswer

    draft = [_meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1"),
             _meal(2, "dinner", "d2"), _meal(3, "dinner", "d3")]

    def flaky(_uid, _prefix, task, schema, *, planner):
        if schema is _PlannerAnswer:
            return _PlannerAnswer(meals=draft, reasoning="Draft."), 0.03
        assert schema is _Check
        if "Quick to make" in task:
            err = RuntimeError("model down")
            err.spent = 0.002  # a failed attempt that was still billed
            raise err
        return _Check(verdict="Fine.", swaps=[]), 0.001

    debate = _run(app, flaky, monkeypatch)
    assert debate["status"] == "failed"
    # Draft + the two checkers that answered + the failed attempt.
    assert debate["cost"] == pytest.approx(0.03 + 2 * 0.001 + 0.002)


# --- the planner agent's tools (no model) ---


def _bench(priorities=("quick", "variety", "pantry"), **kw):
    from app.modules.shop.meal_debate import _Bench

    return _Bench(_facts(priorities, **kw))


def _plan_args(*meals):
    return {"meals": [m.model_dump() for m in meals]}


def test_set_plan_checks_the_rules_and_scores():
    bench = _bench()
    out = bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d1"), _meal(2, "dinner", "d2")))
    assert out["problems"] == ["Not filled: Day 3 dinner."]
    assert [p["priority"] for p in out["score"]["priorities"]] == [
        "Quick to make", "Variety (no repeated protein or cuisine)",
        "Use ingredients I already have"]
    assert bench.run("finish", {"summary": "Done."}) == {
        "finished": False, "problems": ["Not filled: Day 3 dinner."]}
    assert bench.draft is not None  # the first plan is kept as the draft


def test_swap_meal_changes_one_meal_or_explains_why_not():
    bench = _bench()
    bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d2"),
        _meal(2, "dinner", "d3"), _meal(3, "dinner", "d1")))
    assert bench.problems == []
    out = bench.run("swap_meal", {"day": 3, "meal": "dinner", "recipe": "d2", "why": "x"})
    assert out["changed"] is False and "already cooked" in out["problems"][0]
    out = bench.run("swap_meal", {"day": 1, "meal": "dinner", "recipe": "d1",
                                  "why": "Quicker."})
    assert out["changed"] is False  # Taco Soup is cooked on day 3 already
    out = bench.run("swap_meal", {"day": 3, "meal": "dinner", "recipe": "d3",
                                  "leftovers_from_day": 2, "why": "Less cooking."})
    assert out["changed"] is True and out["problems"] == []
    assert out["total_change"] is not None
    assert [p.title for p in bench.plan] == [
        "Pancakes", "Shepherds Pie", "Chicken Picatta", "Chicken Picatta"]


def test_find_swaps_by_number_with_exact_gains():
    bench = _bench()
    bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d2"), _meal(2, "dinner", "d3")))
    assert "error" in bench.run("find_swaps", {"priority": "1"})  # plan has a gap
    bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "b1"), _meal(1, "dinner", "d2"),
        _meal(2, "dinner", "d3"), _meal(3, "dinner", "d3", left=2)))
    out = bench.run("find_swaps", {"priority": "1"})
    assert out["priority"] == "Quick to make"
    # Taco Soup (40 min) for Shepherds Pie (90 min), named by its id.
    assert out["swaps"][0]["recipe"] == "d1" and out["swaps"][0]["replaces"] == "Shepherds Pie"
    assert out["swaps"][0]["gain"] > 0
    assert bench.run("find_swaps", {"priority": "7"})["error"].startswith("Give a priority")


def test_recipe_details_and_unknown_tools():
    bench = _bench()
    out = bench.run("recipe_details", {"recipe": "d1"})
    assert out["facts"].startswith("Taco Soup | 40 min") and "beans" in out["ingredients"]
    assert "isn't a candidate id" in bench.run("recipe_details", {"recipe": "z9"})["error"]
    assert "no tool" in bench.run("buy_groceries", {})["error"]
