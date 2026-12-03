"""Choose recipes, step 2: the planner agent (model faked)."""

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


def _facts(priorities=("variety", "quick", "pantry"), meals=None):
    from app.modules.shop import meal_debate, meal_plan
    from app.modules.shop.schemas import MealCandidate, MealPlanRequest, MealShortlist

    req = MealPlanRequest(meals=meals or {"breakfast": 1, "dinner": 3}, servings=2,
                          priorities=list(priorities))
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
    # One id per recipe, breakfast's first.
    assert [c.title for c in facts.ids.values()] == [
        "Pancakes", "Taco Soup", "Shepherds Pie", "Chicken Picatta"]
    assert facts.slots == [(1, "breakfast"), (1, "dinner"), (2, "dinner"), (3, "dinner")]
    text = facts.text()
    assert "r2 | Taco Soup | 40 min | serves 4 | looks like lunch/dinner | uses: ground beef, beans" in text
    assert "r4 | Chicken Picatta | 45 min | serves ? | looks like dinner | uses:" in text
    assert "Suggested for DINNER (tagged for it):" in text
    assert "Day 1: breakfast, dinner" in text


def test_check_enforces_the_rules():
    from app.modules.shop.meal_debate import _check

    facts = _facts()
    good = [_meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"),
            _meal(2, "dinner", "r3"), _meal(3, "dinner", "r2", left=1)]
    meals, problems = _check(good, facts)
    assert problems == []
    assert meals[-1].leftovers_from_day == 1 and meals[-1].title == "Taco Soup"

    bad = [
        _meal(1, "breakfast", "r2"),          # tagged dinner: the planner's call
        _meal(1, "dinner", "x9"),             # unknown id
        _meal(2, "dinner", "r3"),
        _meal(3, "dinner", "r3"),             # cooked twice
        _meal(4, "dinner", "r4"),             # no such slot
    ]
    meals, problems = _check(bad, facts)
    text = " ".join(problems)
    assert "Day 1 breakfast" not in text  # meal tags are hints, not a rule
    assert "'x9' isn't a candidate id" in text
    assert "already cooked" in text
    assert "Day 4 dinner isn't a slot" in text
    assert "Not filled: Day 1 dinner, Day 3 dinner." in text

    # Leftovers need an earlier day's cooking.
    _, problems = _check([_meal(2, "dinner", "r2", left=1)], facts)
    assert "must come from a recipe cooked on an earlier day" in " ".join(problems)
    # And they keep 3 days.
    # Dinner only: no breakfast list, so Taco Soup is r1 here.
    week = _facts(meals={"dinner": 5})
    _, problems = _check([_meal(1, "dinner", "r1"), _meal(5, "dinner", "r1", left=1)],
                         week)
    assert "leftovers keep 3 days at most" in " ".join(problems)
    _, problems = _check([_meal(1, "dinner", "r1"), _meal(4, "dinner", "r1", left=1)],
                         week)
    assert not any("keep" in p for p in problems)
    # How often a dish is eaten again is the planner's call: no setting limits it.
    _, problems = _check([_meal(1, "dinner", "r1"), _meal(2, "dinner", "r1", left=1),
                          _meal(3, "dinner", "r1", left=1)], _facts(meals={"dinner": 3}))
    assert problems == []


def test_batches_cover_leftovers():
    from app.modules.shop.meal_debate import _check, batches

    facts = _facts()  # 2 servings per meal
    meals, _ = _check([
        _meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"),
        _meal(2, "dinner", "r2", left=1), _meal(3, "dinner", "r4"),
    ], facts)
    out = {(p.day, p.meal): p.batches for p in batches(meals, facts)}
    assert out[(1, "dinner")] == 1.0  # 4 eaters, serves 4
    assert out[(1, "breakfast")] == 0.5  # 2 eaters, serves 4
    assert out[(3, "dinner")] == 1.0  # serves unknown
    assert any("don't say how many they serve" in n for n in facts.notes)


class FakeAgent:
    """Replies from a script, one entry per turn: a list of (tool, args)
    calls, plain text, or an exception. Past the end it tries to finish."""

    def __init__(self, script):
        self.script = list(script)
        self.seen = []

    def bind_tools(self, tools, **_kwargs):
        # create_agent binds the planner's tools before each call.
        self.tools = [t.name for t in tools]
        return self

    def invoke(self, messages, *_args, **_kwargs):
        from langchain_core.messages import AIMessage

        self.seen.append(list(messages))
        step = self.script.pop(0) if self.script else [("finish", {"summary": "Done."})]
        if isinstance(step, Exception):
            raise step
        usage = {"input_tokens": 1000, "output_tokens": 100}
        if isinstance(step, str):
            return AIMessage(content=step, response_metadata={"usage": usage})
        calls = [{"name": n, "args": a, "id": f"call{len(self.seen)}-{i}", "type": "tool_call"}
                 for i, (n, a) in enumerate(step)]
        return AIMessage(content="Let me see.", tool_calls=calls,
                         response_metadata={"usage": usage})


def _plan(*meals):
    return ("set_plan", {"meals": [m.model_dump() for m in meals]})


# The shortlist sorts by title: r1 Pancakes, then dinners r2 Chicken Picatta,
# r3 Shepherds Pie, r4 Taco Soup.
FULL = _plan(_meal(1, "breakfast", "r1"), _meal(1, "dinner", "r3"),
             _meal(2, "dinner", "r2"), _meal(3, "dinner", "r4"))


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
        "priorities": ["variety", "quick", "pantry"]}


def _shortlist_id(app, body=BODY):
    res = app.post("/api/shop/plan/shortlist", json=body, headers=ME)
    assert res.status_code == 200, res.text
    return res.json()["shortlist_id"]


def _run(app, fake, monkeypatch, name=None):
    from app.modules.shop import meal_debate

    monkeypatch.setattr(meal_debate, "_planner_model", lambda _uid: (fake, name))
    started = app.post("/api/shop/plan/debate",
                       json={"shortlist_id": _shortlist_id(app)}, headers=ME)
    assert started.status_code == 200, started.text
    return app.get(f"/api/shop/plan/debate/{started.json()['debate_id']}", headers=ME).json()


def test_the_agent_plans_with_its_tools(app, monkeypatch):
    # Dinner leftovers: day 3 eats what's cooked on day 1.
    link = {"day": 3, "meal": "dinner", "from_day": 1, "from_meal": "dinner"}
    fake = FakeAgent([
        [("plan_with", {})],
        [("recipe_details", {"recipe": "r2"})],
        [("plan_with", {"leftovers": [link], "avoid": ["r4"],
                        "why": "Cook once for two dinners, and skip the soup."})],
        [("finish", {"summary": "A good week.", "trade_offs": ["Less variety."]})],
    ])
    debate = _run(app, fake, monkeypatch)
    assert debate["status"] == "done", debate
    assert [s["tool"] for s in debate["steps"]] == [
        "plan_with", "recipe_details", "plan_with", "finish"]
    assert debate["steps"][0]["text"] == "Planned the week with the app's best picks."
    assert debate["steps"][0]["thought"] == "Let me see."
    assert debate["steps"][1]["text"] == "Looked at Chicken Picatta"
    assert debate["steps"][2]["text"].startswith(
        "Planned the week with leftovers for day 3 dinner from day 1 dinner (")
    assert debate["steps"][2]["text"].endswith("; avoiding Taco Soup.")
    # Its stated reason is shown as its thinking.
    assert debate["steps"][2]["thought"] == "Cook once for two dinners, and skip the soup."
    assert "score" not in " ".join(s["text"] for s in debate["steps"])
    assert debate["steps"][3]["text"] == "Finished: A good week."
    plan = {(p["day"], p["meal"]): p for p in debate["plan"]}
    assert plan[(3, "dinner")]["leftovers_from_day"] == 1
    assert plan[(3, "dinner")]["title"] == plan[(1, "dinner")]["title"]
    assert "Taco Soup" not in {p["title"] for p in debate["plan"]}
    assert debate["summary"] == "A good week." and debate["trade_offs"] == ["Less variety."]
    # Code still scores the plans (the agent uses the scores; the page doesn't).
    assert debate["draft_score"]["total"] is not None
    assert [p["weight"] for p in debate["score"]["priorities"]] == [3, 3, 2]

    # The facts and the task open every turn; every tool call got a reply.
    first = fake.seen[0][0].content
    assert "- pantry: Use ingredients I already have" in first[0]["text"]
    assert "- variety:" not in first[0]["text"]  # judgment: the agent handles it with prefer/avoid
    assert "The focus starts as: variety, quick, pantry" in first[0]["text"]
    assert "r2 | Chicken Picatta" in first[0]["text"]
    # The agent goes first: no plan yet, just the job.
    assert "Plan the meals on the calendar" in first[1]["text"]
    assert "call plan_with with empty instructions" in first[1]["text"]
    assert "cache_control" not in first[0]  # not Claude: nothing to cache
    # plan_with answered with the plan it made.
    reply = fake.seen[1][-1].content
    assert '"plan": "- Day 1 breakfast: r1 Pancakes' in reply
    last = fake.seen[-1]
    assert [m.type for m in last[-2:]] == ["ai", "tool"]

    other = app.get(f"/api/shop/plan/debate/{debate['debate_id']}", headers=OTHER)
    assert other.status_code == 404


def test_finish_waits_for_a_valid_plan_and_steps_run_out(app, monkeypatch):
    from app.modules.shop import meal_debate

    monkeypatch.setattr(meal_debate, "MAX_TURNS", 4)
    half = _plan(_meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"))
    fake = FakeAgent([[half], [("finish", {"summary": "Done."})], "I think it's fine.",
                      [("finish", {"summary": "Done."})]])
    debate = _run(app, fake, monkeypatch)
    assert debate["status"] == "done"
    assert [s["text"] for s in debate["steps"]][2] == (
        "Tried to finish, but the plan has problems.")
    # Text alone gets a nudge to use the tools.
    assert fake.seen[3][-1].content == meal_debate._NUDGE
    titles = [p["title"] for p in debate["plan"]]
    assert len(titles) == 4 and len(set(titles[1:])) == 3
    assert "Filled in by the app" in debate["plan"][2]["why"]
    assert any("ran out of steps" in n for n in debate["notes"])


def test_bad_tool_arguments_are_sent_back(app, monkeypatch):
    fake = FakeAgent([[("set_plan", {"meals": "soon"})], [FULL],
                      [("finish", {"summary": "Done."})]])
    debate = _run(app, fake, monkeypatch)
    assert debate["status"] == "done"
    assert "don't fit the tool" in debate["steps"][0]["text"]
    assert "don't fit the tool" in fake.seen[1][-1].content


def test_no_request_gets_the_apps_best_week(app, monkeypatch):
    fake = FakeAgent([[("plan_with", {})],
                      [("finish", {"summary": "The app's plan works as a week."})]])
    debate = _run(app, fake, monkeypatch)
    assert debate["status"] == "done"
    assert [s["tool"] for s in debate["steps"]] == ["plan_with", "finish"]
    assert len(debate["plan"]) == 4 and debate["summary"].startswith("The app's plan")


def test_a_planner_that_never_plans_still_gives_a_week(app, monkeypatch):
    from app.modules.shop import meal_debate

    monkeypatch.setattr(meal_debate, "MAX_TURNS", 2)
    fake = FakeAgent([[("finish", {"summary": "Done."})], "Hmm."])
    debate = _run(app, fake, monkeypatch)
    assert debate["status"] == "done"
    assert len(debate["plan"]) == 4  # the app's own best plan
    assert any("ran out of steps" in n for n in debate["notes"])


def test_failures_are_reported(app, monkeypatch):
    debate = _run(app, FakeAgent([RuntimeError("boom"), RuntimeError("boom")]), monkeypatch)
    assert debate["status"] == "failed"
    assert debate["error"] == "Planning stopped unexpectedly."


def test_cost_adds_up_every_reply_and_the_facts_are_cached(app, monkeypatch):
    fake = FakeAgent([[FULL], [("finish", {"summary": "Done."})]])
    debate = _run(app, fake, monkeypatch, name="claude-sonnet-5-5")
    # Two replies, each 1k in at $2/M and 100 out at $10/M.
    assert debate["cost"] == pytest.approx(2 * (0.002 + 0.001))
    assert fake.seen[0][0].content[0]["cache_control"] == {"type": "ephemeral"}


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

    fake = FakeAgent([[FULL], [("finish", {"summary": "Done."})]])
    monkeypatch.setattr(meal_debate, "_planner_model", lambda _uid: (fake, None))
    shown = _shortlist_id(app)
    # A recipe added after the shortlist was shown isn't planned with.
    get_recipe_store().put(_recipe("Beef Stew", ["beef"], total_time_minutes=60, servings=4))
    started = app.post("/api/shop/plan/debate", json={"shortlist_id": shown}, headers=ME)
    assert started.status_code == 200, started.text
    prefix = fake.seen[0][0].content[0]["text"]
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
    monkeypatch.setattr(meal_debate, "_planner_model",
                        lambda _uid: (FakeAgent([[FULL]]), None))
    held[0]()
    assert app.post("/api/shop/plan/debate", json={"shortlist_id": shown},
                    headers=ME).status_code == 200


# --- the planner agent's tools (no model) ---


def _bench(priorities=("quick", "variety", "pantry"), **kw):
    from app.modules.shop.meal_debate import _Bench

    return _Bench(_facts(priorities, **kw))


def _plan_args(*meals):
    return {"meals": [m.model_dump() for m in meals]}


def test_set_plan_checks_the_rules_and_scores():
    bench = _bench()
    out = bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"), _meal(2, "dinner", "r3")))
    assert out["problems"] == ["Not filled: Day 3 dinner."]
    assert "score" not in out and bench.valid_score() is None  # no score until it's valid
    assert bench.run("finish", {"summary": "Done."}) == {
        "finished": False, "problems": ["Not filled: Day 3 dinner."]}
    assert bench.draft is None
    out = bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"),
        _meal(2, "dinner", "r3"), _meal(3, "dinner", "r4")))
    assert out["problems"] == [] and out["total_change"] is None
    assert [p["priority"] for p in out["score"]["priorities"]] == [
        "Quick to make", "Variety (no repeated protein or cuisine)",
        "Use ingredients I already have"]
    assert bench.draft is not None  # the first valid plan is the draft
    out = bench.run("set_plan", _plan_args(
        _meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"),
        _meal(2, "dinner", "r4"), _meal(3, "dinner", "r2", left=1)))
    assert out["total_change"] is not None


def test_plan_with_follows_the_instructions():
    # Dinner only: r1 Taco Soup, r2 Shepherds Pie, r3 Chicken Picatta.
    bench = _bench(meals={"dinner": 3})
    link = {"day": 2, "meal": "dinner", "from_day": 1, "from_meal": "dinner"}
    out = bench.run("plan_with", {"leftovers": [link], "avoid": ["r2"],
                                  "only": [{"meal": "dinner", "day": 3, "recipes": ["r3"]}]})
    assert out["problems"] == [], out
    plan = {(p.day, p.meal): p for p in bench.plan}
    assert plan[(2, "dinner")].leftovers_from_day == 1
    assert plan[(1, "dinner")].title == "Taco Soup"  # r2 avoided, r3 kept for day 3
    assert plan[(3, "dinner")].title == "Chicken Picatta"
    assert "Day 2 dinner: r1 Taco Soup (leftovers from day 1)" in out["plan"]
    assert bench.instructions["avoid"] == ["r2"]

    # Preferred recipes win over a better score (Shepherds Pie is slower).
    one = _bench(meals={"dinner": 1})
    one.run("plan_with", {"prefer": ["r2"]})
    assert one.plan[0].title == "Shepherds Pie"

    # Instructions the app can't follow come back to fix.
    bad = bench.run("plan_with", {
        "keep": [{"day": 1, "meal": "dinner", "recipe": "z9"}],
        "leftovers": [{"day": 3, "meal": "dinner", "from_day": 3, "from_meal": "dinner"},
                      {"day": 2, "meal": "lunch", "from_day": 1, "from_meal": "dinner"}],
    })
    assert "plan" not in bad
    text = " ".join(bad["problems"])
    assert "'z9' isn't a candidate id" in text
    assert "cook it 1 to 3 days before" in text
    assert "both meals must be meals to plan" in text


def test_recipe_details_and_unknown_tools():
    bench = _bench()
    out = bench.run("recipe_details", {"recipe": "r2"})
    assert out["facts"].startswith("Taco Soup | 40 min") and "beans" in out["ingredients"]
    assert "isn't a candidate id" in bench.run("recipe_details", {"recipe": "z9"})["error"]
    assert "no tool" in bench.run("buy_groceries", {})["error"]


def test_claude_caches_the_whole_conversation(monkeypatch):
    from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware

    from app.modules.settings.store import get_store
    from app.modules.shop import meal_debate, model_call

    claude = object()
    settings = get_store().get("alice")
    monkeypatch.setattr(type(settings), "provider_for", lambda self, task: "anthropic")
    monkeypatch.setattr(model_call, "claude", lambda *_a, **_k: claude)
    model, name = meal_debate._planner_model("alice")
    # The plain model: create_agent binds the tools.
    assert model is claude and name == "claude-sonnet-5-5"

    # A Claude planner caches the whole conversation on every reply.
    built = {}

    def create_agent(model, tools, *, middleware, name):
        built.update(tools=[t.name for t in tools], middleware=middleware)
        return lambda state: state

    import langchain.agents
    monkeypatch.setattr(langchain.agents, "create_agent", create_agent)
    monkeypatch.setattr(meal_debate, "_planner_model", lambda _uid: (claude, name))
    meal_debate._graph(meal_debate._Job("alice", meal_debate.MealDebate(debate_id="x"),
                                        _facts()))
    assert built["tools"] == ["plan_with", "search_recipes", "set_plan", "recipe_details",
                              "price_plan", "finish"]
    assert any(isinstance(m, AnthropicPromptCachingMiddleware) for m in built["middleware"])


def test_a_recipe_on_two_meal_lists_has_one_id():
    from app.modules.shop.meal_debate import _check

    facts = _facts(meals={"lunch": 1, "dinner": 2})
    text = facts.text()
    # Taco Soup fits lunch and dinner: the same id in both lists.
    lunch, dinner = text.split("Suggested for LUNCH")[1].split("Suggested for DINNER")
    assert "r1 | Taco Soup" in lunch and "r1 | Taco Soup" in dinner
    # So cooking it for lunch and again for dinner is plainly the same recipe.
    _, problems = _check([_meal(1, "lunch", "r1"), _meal(1, "dinner", "r1"),
                          _meal(2, "dinner", "r2")], facts)
    assert any("already cooked" in p for p in problems)


def test_a_meal_being_made_must_stay():
    from app.modules.shop.meal_debate import _check
    from app.modules.shop.schemas import FixedMeal

    facts = _facts()
    facts.fixed = {(2, "dinner"): "chicken-picatta"}
    plan = [_meal(1, "breakfast", "r1"), _meal(1, "dinner", "r2"),
            _meal(2, "dinner", "r3"), _meal(3, "dinner", "r4")]
    _, problems = _check(plan, facts)
    assert problems[0] == ("Day 2 dinner: the person is already making Chicken Picatta for "
                           "this meal; keep it.")
    assert FixedMeal(day=2, meal="dinner", recipe_id="x").day == 2


def test_the_agent_hears_about_meals_being_made(app, monkeypatch):
    from app.modules.shop import meal_debate

    fake = FakeAgent([[("finish", {"summary": "Done."})]])
    monkeypatch.setattr(meal_debate, "_planner_model", lambda _uid: (fake, None))
    body = {**BODY, "fixed": [{"day": 2, "meal": "dinner", "recipe_id": "taco-soup"}]}
    shown = _shortlist_id(app, body)
    started = app.post("/api/shop/plan/debate", json={"shortlist_id": shown}, headers=ME)
    debate = app.get(f"/api/shop/plan/debate/{started.json()['debate_id']}", headers=ME).json()
    plan = {(p["day"], p["meal"]): p["title"] for p in debate["plan"]}
    assert plan[(2, "dinner")] == "Taco Soup"
    task = fake.seen[0][0].content[1]["text"]
    assert "The person is already making these" in task and "Taco Soup" in task


# --- the person's words: "Anything else this week?" and revising ---


def _start(app, fake, monkeypatch, request=""):
    from app.modules.shop import meal_debate

    monkeypatch.setattr(meal_debate, "_planner_model", lambda _uid: (fake, None))
    started = app.post("/api/shop/plan/debate",
                       json={"shortlist_id": _shortlist_id(app), "request": request}, headers=ME)
    assert started.status_code == 200, started.text
    return started.json()["debate_id"]


def _get(app, debate_id):
    return app.get(f"/api/shop/plan/debate/{debate_id}", headers=ME).json()


def test_the_persons_request_comes_first(app, monkeypatch):
    fake = FakeAgent([[("plan_with", {"avoid": ["r2"]})],
                      [("finish", {"summary": "Kept fish out."})]])
    debate = _get(app, _start(app, fake, monkeypatch, request="  No fish this week.  "))
    task = fake.seen[0][0].content[1]["text"]
    assert 'The person asked, in their own words: "No fish this week."' in task
    assert "Their words come first" in task
    assert [s["tool"] for s in debate["steps"]] == ["request", "plan_with", "finish"]
    assert debate["steps"][0]["text"] == "You asked: No fish this week."
    assert debate["chat"] == [{"role": "person", "text": "No fish this week."},
                              {"role": "planner", "text": "Kept fish out."}]


def test_a_plan_can_be_sent_back_with_a_change(app, monkeypatch):
    fake = FakeAgent([
        [("plan_with", {"avoid": ["r2"]})],
        [("finish", {"summary": "A good week."})],
        # The revision: Shepherds Pie on day 1, its leftovers on day 3.
        [_plan(_meal(1, "breakfast", "r1"), _meal(1, "dinner", "r3"),
               _meal(2, "dinner", "r2"), _meal(3, "dinner", "r3", left=1))],
        [("finish", {"summary": "Shepherds Pie twice, as asked."})],
    ])
    debate_id = _start(app, fake, monkeypatch)
    first = _get(app, debate_id)
    res = app.post(f"/api/shop/plan/debate/{debate_id}/revise",
                   json={"message": "Make the pie and have it again later."}, headers=ME)
    assert res.status_code == 200, res.text
    debate = _get(app, debate_id)
    assert debate["status"] == "done", debate
    plan = {(p["day"], p["meal"]): p for p in debate["plan"]}
    assert plan[(3, "dinner")]["leftovers_from_day"] == 1
    assert plan[(1, "dinner")]["title"] == "Shepherds Pie"
    assert debate["summary"] == "Shepherds Pie twice, as asked."
    # The app's plan stays the baseline the scorecard compares against.
    assert debate["draft_score"] == first["draft_score"]
    assert [t["role"] for t in debate["chat"]] == ["planner", "person", "planner"]
    # The change picks up the same conversation: the planner sees what it did
    # before (its plan_with and finish), then the new request.
    seen = fake.seen[2]
    assert seen[0] == fake.seen[0][0]  # the same opening, so it's read from the cache
    assert [m.type for m in seen] == ["human", "ai", "tool", "ai", "tool", "human"]
    task = seen[-1].content
    assert 'asks for a change: "Make the pie and have it again later."' in task
    assert "Day 1 dinner: r" in task  # the current plan, with ids
    assert [s["tool"] for s in debate["steps"]][-3:] == ["request", "set_plan", "finish"]


def test_revising_is_refused_while_planning_and_for_others(app, monkeypatch):
    from app.modules.shop import meal_debate

    held = []
    monkeypatch.setattr(meal_debate, "_spawn", held.append)
    debate_id = _start(app, FakeAgent([]), monkeypatch)
    res = app.post(f"/api/shop/plan/debate/{debate_id}/revise", json={"message": "x"},
                   headers=ME)
    assert res.status_code == 409
    held[0]()  # the plan finishes
    other = app.post(f"/api/shop/plan/debate/{debate_id}/revise", json={"message": "x"},
                     headers=OTHER)
    assert other.status_code == 404
    assert app.post(f"/api/shop/plan/debate/{debate_id}/revise", json={"message": ""},
                    headers=ME).status_code == 422


def test_a_failed_revision_keeps_the_plan(app, monkeypatch):
    fake = FakeAgent([[("plan_with", {})], [("finish", {"summary": "A good week."})],
                      RuntimeError("down"), RuntimeError("down")])
    debate_id = _start(app, fake, monkeypatch)
    before = _get(app, debate_id)["plan"]
    app.post(f"/api/shop/plan/debate/{debate_id}/revise", json={"message": "Less pasta."},
             headers=ME)
    debate = _get(app, debate_id)
    assert debate["status"] == "done"
    assert debate["error"] == "Planning stopped unexpectedly."
    assert debate["plan"] == before

    # Nothing to resume after a failure: the next change starts over from the
    # plan, shown the instructions and the conversation so far.
    fake.script += [[("finish", {"summary": "Less pasta now."})]]
    app.post(f"/api/shop/plan/debate/{debate_id}/revise", json={"message": "Less pasta, please."},
             headers=ME)
    debate = _get(app, debate_id)
    assert debate["status"] == "done" and debate["error"] is None, debate
    assert debate["summary"] == "Less pasta now."
    task = fake.seen[-1][0].content[1]["text"]
    assert 'The person now asks: "Less pasta, please."' in task
    assert 'these plan_with instructions:\n{"keep": []' in task
    assert "- You: A good week." in task


def test_a_plan_with_the_standard_goals_reaches_the_agent(app, monkeypatch):
    """The form sends no priorities: every plan aims for the four goals."""
    from app.modules.shop import meal_debate

    fake = FakeAgent([[("finish", {"summary": "Done."})]])
    monkeypatch.setattr(meal_debate, "_planner_model", lambda _uid: (fake, None))
    body = {k: v for k, v in BODY.items() if k != "priorities"}
    started = app.post("/api/shop/plan/debate", json={"shortlist_id": _shortlist_id(app, body)},
                       headers=ME)
    debate = app.get(f"/api/shop/plan/debate/{started.json()['debate_id']}", headers=ME).json()
    assert debate["status"] == "done", debate
    assert [p["id"] for p in debate["score"]["priorities"]] == ["fridge", "use_up", "sale", "pantry"]
    assert "Use up the perishables already in the pantry" in fake.seen[0][0].content[0]["text"]


def test_last_nights_dinner_packed_for_lunch():
    """"Bring leftovers for lunch": each lunch is the night before's dinner,
    made big enough for both."""
    from app.modules.shop.meal_debate import batches

    # Lunch's list comes first: r1 Taco Soup; dinners r1 Taco Soup,
    # r2 Shepherds Pie, r3 Chicken Picatta.
    bench = _bench(meals={"lunch": 3, "dinner": 3})
    links = [{"day": d + 1, "meal": "lunch", "from_day": d, "from_meal": "dinner"}
             for d in (1, 2)]
    out = bench.run("plan_with", {"leftovers": links})
    assert out["problems"] == [], out
    plan = {(p.day, p.meal): p for p in bench.plan}
    for d in (1, 2):
        assert plan[(d + 1, "lunch")].leftovers_from_day == d
        assert plan[(d + 1, "lunch")].title == plan[(d, "dinner")].title
    made = {(p.day, p.meal): p.batches for p in batches(bench.plan, bench.facts)}
    # Shepherds Pie serves 6: dinner and lunch for 2 is one batch; Taco
    # Soup serves 4: exactly one batch for 4 eaters.
    assert all(made[(d, "dinner")] == 1.0 for d in (1, 2))


def test_search_reaches_recipes_off_the_shortlist(monkeypatch):
    """A request for a dish the shortlist left out: the agent finds it in
    the library and can plan with it."""
    from app.modules.rag import service
    from app.modules.shop.schemas import MealCandidate

    def offline(*_a, **_k):
        raise RuntimeError("no index")

    monkeypatch.setattr(service, "search", offline)  # plain word matches instead
    bench = _bench(meals={"dinner": 2})
    lasagna = MealCandidate(recipe_id="spinach-lasagna", title="Spinach Lasagna",
                            meal_types=["dinner"], meal_types_guessed=False,
                            ingredients=["spinach", "ricotta", "lasagna noodles"])
    short = bench.facts.short
    short.pool = {"dinner": [*short.candidates["dinner"], lasagna]}

    out = bench.run("search_recipes", {"query": "something with spinach", "meal": "dinner"})
    assert [r["facts"].split(" | ")[0] for r in out["recipes"]] == ["Spinach Lasagna"]
    found = out["recipes"][0]
    assert found["new"] and found["recipe"] == "r4"
    # Now it's a candidate: plan_with can use it.
    planned = bench.run("plan_with", {"prefer": ["r4"]})
    assert planned["problems"] == [] and "Spinach Lasagna" in planned["plan"]
    # Found again, it keeps its id.
    again = bench.run("search_recipes", {"query": "lasagna"})
    assert again["recipes"][0]["recipe"] == "r4" and not again["recipes"][0]["new"]
    assert bench.run("search_recipes", {"query": "sushi"})["recipes"] == []


def test_any_candidate_can_fill_any_meal():
    """Meal tags are a default: the planner can put a dinner at breakfast
    with only, or move a recipe with prefer."""
    bench = _bench(meals={"breakfast": 1, "dinner": 2})  # r1 Pancakes is breakfast
    out = bench.run("plan_with", {"only": [{"meal": "breakfast", "day": 1, "recipes": ["r3"]}]})
    assert out["problems"] == [], out
    plan = {(p.day, p.meal): p.title for p in bench.plan}
    assert plan[(1, "breakfast")] == "Shepherds Pie"
    # Left alone, the app keeps to each meal's own list.
    bench.run("plan_with", {})
    assert {(p.day, p.meal): p.title for p in bench.plan}[(1, "breakfast")] == "Pancakes"
    assert "Meal types are your call" in meal_debate_rules()


def meal_debate_rules():
    from app.modules.shop.meal_debate import _rules
    return _rules()


def test_plans_come_with_the_facts_for_the_summary():
    """What the plan uses from the pantry and the sales, by recipe, so the
    agent's summary can name them without inventing any."""
    bench = _bench(meals={"dinner": 1})
    short = bench.facts.short
    short.store = "Smith's"
    short.fridge = ["ground beef"]
    for found in short.candidates.values():
        for i, c in enumerate(found):
            found[i] = c.model_copy(update={
                "pantry": ["ground beef", "salt"], "sale_savings": 2.5,
                "sale_items": [("ground beef", "Kroger Ground Beef", 2.5)]})
    bench.facts.ids = {k: next(c for f in short.candidates.values() for c in f
                               if c.recipe_id == v.recipe_id)
                       for k, v in bench.facts.ids.items()}
    out = bench.run("plan_with", {"only": [{"meal": "dinner", "recipes": ["r1"]}]})
    uses = out["what_it_uses"]
    assert uses["store"] == "Smith's"
    assert uses["pantry_perishables"] == ["ground beef (Taco Soup)"]
    assert uses["pantry_staples"] == ["salt (Taco Soup)"]
    assert uses["on_sale"] == ["ground beef: Kroger Ground Beef, saves $2.50 (Taco Soup)"]
    assert uses["sale_savings_total"] == "$2.50"


# --- the person's calendar ---


def _evenings(monkeypatch, free, out=None, booked=None):
    """A fake calendar: `free` is minutes free to cook on each date (Dec 7 = day 1)."""
    from datetime import date, datetime, time, timedelta, timezone

    from app.modules.calendar import eating_out, week_plan
    from app.modules.calendar.availability import TimeWindow

    def window(on, minutes):
        end = datetime.combine(on, time(18, 0), tzinfo=timezone.utc)
        return [TimeWindow(end - timedelta(minutes=minutes), end)] if minutes else []

    days = {date(2026, 12, 6 + n): m for n, m in enumerate(free, 1)}
    found = week_plan.Evenings(
        windows={d: window(d, m) for d, m in days.items()}, busy={},
        meals_out={date(2026, 12, 6 + n): t for n, t in (out or {}).items()},
        dinner=time(18, 0), room={})
    monkeypatch.setattr(week_plan, "evenings", lambda *_a: found)
    monkeypatch.setattr(week_plan, "confirmed_events", lambda *_a: {
        date(2026, 12, 6 + n): [{"meal_name": t}] for n, t in (booked or {}).items()})
    monkeypatch.setattr(eating_out, "marks", lambda _uid: {})


def _dated(meals):
    from datetime import date

    facts = _facts(meals=meals)
    facts.req = facts.req.model_copy(update={"start_date": date(2026, 12, 7),
                                             "timezone": "UTC"})
    return facts


def test_each_evening_on_the_calendar_becomes_a_time_limit(monkeypatch):
    from app.modules.shop.meal_debate import _calendar

    _evenings(monkeypatch, [120, 30, 0], out={2: "Dinner at Mom's"}, booked={3: "Taco Soup"})
    facts = _dated({"dinner": 3})
    _calendar("alice", facts)
    assert facts.minutes == {(1, "dinner"): 120, (2, "dinner"): 30, (3, "dinner"): 0}
    assert facts.calendar == [
        "- Day 1 (Mon Dec 7) dinner: 120 min free to cook before dinner at 6:00 PM",
        "- Day 2 (Tue Dec 8) dinner: 30 min free to cook before dinner at 6:00 PM; "
        "looks like a meal out (\"Dinner at Mom's\")",
        "- Day 3 (Wed Dec 9) dinner: no free time to cook before dinner at 6:00 PM; "
        "already has Taco Soup on the calendar",
    ]
    assert "A cooked dinner must fit its evening's free stretch" in facts.text()


def test_no_calendar_means_no_time_limits(monkeypatch):
    from app.modules.calendar import week_plan
    from app.modules.shop.meal_debate import _calendar

    monkeypatch.setattr(week_plan, "evenings", lambda *_a: None)  # not connected
    facts = _dated({"dinner": 2})
    _calendar("alice", facts)
    assert facts.minutes == {} and facts.calendar == []
    assert any("cooking times weren't checked" in n for n in facts.notes)
    # Without dates there's nothing to look up.
    undated = _facts(meals={"dinner": 2})
    _calendar("alice", undated)
    assert undated.minutes == {} and undated.notes == []


def test_a_cooked_dinner_has_to_fit_its_evening(monkeypatch):
    from app.modules.shop.meal_debate import _calendar, _check

    # Dinner only: r1 Taco Soup 40 min, r2 Shepherds Pie 90 min, r3 Chicken Picatta 45 min.
    _evenings(monkeypatch, [120, 30, 60])
    facts = _dated({"dinner": 3})
    _calendar("alice", facts)
    _, problems = _check([_meal(1, "dinner", "r2"), _meal(2, "dinner", "r1"),
                          _meal(3, "dinner", "r3")], facts)
    assert problems == ["Day 2 (Tue Dec 8) dinner: Taco Soup takes 40 min, but there are "
                        "only 30 free minutes to cook that evening. Choose a quicker recipe "
                        "or leftovers of an earlier meal."]
    # Leftovers need no cooking, so they fit a busy evening.
    _, problems = _check([_meal(1, "dinner", "r2"), _meal(2, "dinner", "r2", left=1),
                          _meal(3, "dinner", "r3")], facts)
    assert problems == []


def test_the_app_plans_around_busy_evenings(monkeypatch):
    from app.modules.shop.meal_debate import _Bench, _calendar

    # Only 30 minutes on Tuesday: no recipe fits, so the app leaves it empty...
    _evenings(monkeypatch, [120, 30, 120])
    bench = _Bench(_dated({"dinner": 3}))
    _calendar("alice", bench.facts)
    out = bench.run("plan_with", {})
    assert out["problems"] == ["Not filled: Day 2 (Tue Dec 8) dinner."]
    assert (2, "dinner") not in {(p.day, p.meal) for p in bench.plan}
    # ...and the planner fills it with leftovers of Monday's dinner.
    link = {"day": 2, "meal": "dinner", "from_day": 1, "from_meal": "dinner"}
    out = bench.run("plan_with", {"leftovers": [link]})
    assert out["problems"] == [], out
    assert {(p.day, p.meal): p.leftovers_from_day for p in bench.plan}[(2, "dinner")] == 1


def test_a_recipe_without_a_time_needs_an_open_evening(monkeypatch):
    from app.modules.shop.meal_debate import _calendar, _check

    # Dinner only: r1 is Taco Soup, here without a time.
    _evenings(monkeypatch, [45, 60, 120])
    facts = _dated({"dinner": 3})
    taco = facts.ids["r1"]
    facts.ids["r1"] = taco.model_copy(update={"total_time_minutes": None})
    _calendar("alice", facts)
    _, problems = _check([_meal(1, "dinner", "r1")], facts)
    assert ("Day 1 (Mon Dec 7) dinner: Taco Soup doesn't say how long it takes, but there "
            "are only 45 free minutes to cook that evening. Choose a quicker recipe or "
            "leftovers of an earlier meal.") in problems
    # 60 minutes or more is an open evening: a recipe without a time fits.
    _, problems = _check([_meal(2, "dinner", "r1")], facts)
    assert not any("how long" in p for p in problems)
    assert "a recipe with no time" in facts.text()


def test_optimize_keeps_untimed_recipes_off_short_evenings():
    from app.modules.shop.meal_plan import optimize
    from app.modules.shop.schemas import MealCandidate, MealShortlist

    def c(rid, minutes):
        return MealCandidate(recipe_id=rid, title=rid, meal_types=["dinner"],
                             meal_types_guessed=False, total_time_minutes=minutes)

    short = MealShortlist(slots={"dinner": 2},
                          candidates={"dinner": [c("untimed", None), c("quick", 20)]})
    plan = optimize([(1, "dinner"), (2, "dinner")], short, ["quick"],
                    minutes={(1, "dinner"): 45, (2, "dinner"): 90})
    assert {p.day: p.recipe_id for p in plan} == {1: "quick", 2: "untimed"}


# --- leftovers that keep ---


def test_which_dishes_keep_as_leftovers():
    from app.modules.shop.meal_plan import keeps_badly

    for title in ["5 Ingredient Balsamic Steak Salad", "Fresh Spring Rolls {& Lettuce Wraps}",
                  "Spicy Turkey Lettuce Wraps", "Beef Birria Fries", "Crispy Oven Baked Chicken Wings",
                  "Easy, Cheesy, Ground Beef Nachos", "5 Ingredient Easy Shrimp Tostadas"]:
        assert keeps_badly(title), title
    for title in ["Taco Soup", "Tortellini Caprese Pasta Salad", "Kale and Wild Rice Salad",
                  "Chickpea, Feta and Cucumber Salad", "Bang Bang Chicken Fried Rice",
                  "Sweet and Sour Chicken Stir-Fry", "Falafel Wraps"]:
        assert keeps_badly(title) is None, title


def test_code_refuses_leftovers_of_a_dish_that_doesnt_keep():
    from app.modules.shop.meal_debate import _check

    facts = _facts(meals={"dinner": 3})
    facts.ids["r1"] = facts.ids["r1"].model_copy(update={"title": "Balsamic Steak Salad"})
    _, problems = _check([_meal(1, "dinner", "r1"), _meal(2, "dinner", "r1", left=1),
                          _meal(3, "dinner", "r3")], facts)
    assert problems == ["Day 2 dinner: Balsamic Steak Salad can't be leftovers (a leafy "
                        "salad wilts); cook something else here, or plan leftovers of a "
                        "dish that keeps.", "Not filled: Day 2 dinner."]
    # Cooked fresh, it's fine.
    _, problems = _check([_meal(1, "dinner", "r1"), _meal(2, "dinner", "r2"),
                          _meal(3, "dinner", "r3")], facts)
    assert problems == []
    # The planner sees it in the recipe's facts.
    from app.modules.shop.meal_debate import _candidate_line

    assert "doesn't keep as leftovers" in _candidate_line(facts.ids["r1"])
    assert "doesn't keep" not in _candidate_line(facts.ids["r3"])


def test_optimize_cooks_a_dish_that_keeps_for_leftovers():
    from app.modules.shop.meal_plan import optimize
    from app.modules.shop.schemas import MealCandidate, MealShortlist

    def c(rid, title, pantry=()):
        return MealCandidate(recipe_id=rid, title=title, meal_types=["dinner"],
                             meal_types_guessed=False, total_time_minutes=20,
                             pantry=list(pantry))

    # The salad scores best (it uses the pantry), but Tuesday eats Monday's leftovers.
    short = MealShortlist(slots={"dinner": 2}, candidates={"dinner": [
        c("salad", "Steak Salad", pantry=["steak"]), c("chili", "Turkey Chili")]})
    plan = optimize([(1, "dinner"), (2, "dinner")], short, ["pantry"],
                    links={(2, "dinner"): (1, "dinner")})
    assert [(p.day, p.recipe_id, p.leftovers_from_day) for p in plan] == [
        (1, "chili", None), (2, "chili", 1)]


# --- the planner sets the focus; favorites ---


def test_plan_with_focus_changes_what_code_optimizes():
    bench = _bench(priorities=("quick", "variety", "pantry"), meals={"dinner": 2})
    # Rate the slowest recipe 5 stars: "make my favorites" should cook it.
    pie = next(sid for sid, c in bench.facts.ids.items() if c.title == "Shepherds Pie")
    for found in bench.facts.short.candidates.values():
        found[:] = [c.model_copy(update={"rating": 5}) if c.title == "Shepherds Pie" else c
                    for c in found]
    bench.facts.ids[pie] = bench.facts.ids[pie].model_copy(update={"rating": 5})
    out = bench.run("plan_with", {})
    assert [p["priority"] for p in out["score"]["priorities"]] == [
        "Quick to make", "Variety (no repeated protein or cuisine)",
        "Use ingredients I already have"]
    assert "Shepherds Pie" not in {p.title for p in bench.plan}  # 90 minutes: not quick

    # Favorites are a wish, not a goal code counts: the agent prefers them.
    assert bench.run("plan_with", {"focus": ["favorites"]})["problems"][0].startswith(
        "focus: favorites isn't a goal")
    out = bench.run("plan_with", {"focus": ["pantry", "use_up"], "prefer": [pie]})
    assert bench.facts.priorities == ["pantry", "use_up"]
    assert [(p["priority"], p["weight"]) for p in out["score"]["priorities"]] == [
        ("Use ingredients I already have", 3), ("Use up what I buy (whole packages)", 3)]
    assert "Shepherds Pie" in {p.title for p in bench.plan}
    # Later calls without a focus keep it.
    bench.run("plan_with", {"avoid": []})
    assert bench.facts.priorities == ["pantry", "use_up"]


def test_a_focus_must_be_a_goal_code_measures():
    bench = _bench()
    out = bench.run("plan_with", {"focus": ["sale", "kid_friendly"]})
    assert out["error"] == "Fix these instructions and call plan_with again."
    assert out["problems"][0].startswith("focus: kid_friendly isn't a goal")
    assert bench.facts.priorities == ["quick", "variety", "pantry"]  # unchanged


def test_the_favorites_goal_counts_stars():
    from app.modules.shop.meal_plan import score_plan
    from app.modules.shop.schemas import MealCandidate, MealShortlist, PlannedMeal

    def c(rid, rating):
        return MealCandidate(recipe_id=rid, title=rid, meal_types=["dinner"],
                             meal_types_guessed=False, rating=rating)

    pool = [c("five", 5), c("four", 4), c("three", 3), c("plain", None)]
    short = MealShortlist(slots={"dinner": 2}, candidates={"dinner": pool})

    def plan(*rids):
        return [PlannedMeal(day=n, meal="dinner", recipe_id=r, title=r) for n, r in enumerate(rids, 1)]

    best = score_plan(plan("five", "four"), short, ["favorites"]).priorities[0]
    assert (best.score, best.detail) == (100.0, "2 rated 4+ stars")
    some = score_plan(plan("three", "plain"), short, ["favorites"]).priorities[0]
    assert some.score == 20.0  # 1 of the best 5 points
    # Nothing rated: not measured, so it doesn't count in the total.
    unrated = MealShortlist(slots={"dinner": 2}, candidates={"dinner": [c("a", None), c("b", None)]})
    assert score_plan(plan("a", "b"), unrated, ["favorites"]).priorities[0].score is None


# --- what it costs ---


class _FakePricing:
    """PlanCost without Kroger: each recipe's cost by title."""

    available = True

    def __init__(self, facts, costs, budget=None):
        self.budget = budget
        by_title = {c.title: c.recipe_id for c in facts.ids.values()}
        self.costs = {by_title[t]: v for t, v in costs.items()}

    def wait(self, seconds=0):
        return True

    def recipe_cost(self, rid):
        return self.costs.get(rid)

    def plan_cost(self, plan, labels):
        total = round(sum(self.costs.get(p.recipe_id, 0) for p in plan
                          if p.leftovers_from_day is None), 2)
        over = round(total - self.budget, 2) if self.budget and total > self.budget else None
        return {"status": "ok", "estimated_total": total, "budget": self.budget,
                "over_by": over, "remaining": None if over else (self.budget or 0) - total,
                "store_name": "Smith's", "unpriced": [],
                "meals": [{"meal_name": f"{labels[(p.day, p.meal)]}: {p.title}",
                           "cost": self.costs.get(p.recipe_id), "marginal_cost": None}
                          for p in plan]}


def _priced_bench(costs, budget=None, strict=False, priorities=("quick", "variety", "pantry")):
    bench = _bench(priorities=priorities, meals={"dinner": 2})
    bench.facts.req = bench.facts.req.model_copy(update={"strict_budget": strict, "budget": budget})
    bench.facts.pricing = _FakePricing(bench.facts, costs, budget)
    return bench


def test_focusing_on_cost_cooks_the_cheapest_meals():
    bench = _priced_bench({"Taco Soup": 9.0, "Shepherds Pie": 4.0, "Chicken Picatta": 20.0})
    out = bench.run("plan_with", {"focus": ["cost_per_serving"]})
    assert {p.title for p in bench.plan} == {"Taco Soup", "Shepherds Pie"}
    [goal] = out["score"]["priorities"]
    assert (goal["priority"], goal["score"], goal["measure"]) == (
        "Lowest cost", 100.0, "about $6.50 a meal")


def test_price_plan_reports_the_total_and_each_meal():
    bench = _priced_bench({"Taco Soup": 9.0, "Shepherds Pie": 4.0, "Chicken Picatta": 20.0},
                          budget=20.0)
    assert bench.run("price_plan", {})["error"].startswith("There's no plan to price yet")
    bench.run("plan_with", {"focus": ["cost_per_serving"]})
    out = bench.run("price_plan", {})
    assert out["cost"] == "About $13.00 at Smith's, $7.00 under the $20.00 budget."
    assert out["meals"] == ["Day 1 dinner: Shepherds Pie: $4.00", "Day 2 dinner: Taco Soup: $9.00"] or \
        out["meals"] == ["Day 1 dinner: Taco Soup: $9.00", "Day 2 dinner: Shepherds Pie: $4.00"]
    assert "Budget for these meals: $20.00 (a guide" in bench.facts.text()


def test_a_strict_budget_refuses_a_plan_over_it_until_cost_comes_first():
    bench = _priced_bench({"Taco Soup": 9.0, "Shepherds Pie": 4.0, "Chicken Picatta": 20.0},
                          budget=10.0, strict=True, priorities=("quick",))
    bench.run("plan_with", {})  # quickest: Taco Soup (40) and Chicken Picatta (45) = $29
    out = bench.run("finish", {"summary": "Done."})
    assert not out["finished"]
    assert out["problems"][0].startswith("The plan costs about $29.00, $19.00 over the "
                                         "person's strict $10.00 budget.")
    # The cheapest plan it can make ($13) is still over: submitted, with a note.
    bench.run("plan_with", {"focus": ["cost_per_serving"]})
    assert bench.run("finish", {"summary": "Cheapest week."}) == {"finished": True}
    from app.modules.shop.meal_debate import _final_cost

    priced = _final_cost(bench.facts, bench.plan)
    assert priced["over_by"] == 3.0 and "grocery" not in priced
    assert bench.facts.notes[-1] == ("This plan is about $3.00 over the $10.00 budget, and it's "
                                     "the cheapest one the planner could make.")


def test_without_a_store_there_are_no_prices():
    bench = _bench()
    bench.run("plan_with", {})
    assert bench.run("price_plan", {})["error"].startswith("Prices can't be looked up")
    assert bench.run("finish", {"summary": "Done."}) == {"finished": True}


def test_a_skipped_meal_is_left_out_until_the_next_plan_with():
    bench = _bench(meals={"dinner": 3})
    out = bench.run("plan_with", {"skip": [{"day": 2, "meal": "dinner", "reason": "eating out"}]})
    assert out["problems"] == []
    assert [p.day for p in bench.plan] == [1, 3]
    assert bench.facts.skipped == {(2, "dinner"): "eating out"}
    # A hand-written plan needs only the meals left.
    meals = [{"day": p.day, "meal": p.meal, "recipe": bench.facts.short_id(p.recipe_id),
              "why": "."} for p in bench.plan]
    assert bench.run("set_plan", {"meals": meals})["problems"] == []
    assert bench.run("plan_with", {"skip": [{"day": 9, "meal": "dinner", "reason": "x"}]})[
        "problems"] == ["skip: day 9 dinner isn't a meal to plan."]
    # Each call replaces the list.
    bench.run("plan_with", {})
    assert [p.day for p in bench.plan] == [1, 2, 3] and not bench.facts.skipped


def test_finish_reasons_land_on_the_meals():
    from app.modules.shop.meal_debate import _Reason, _why, _with_reasons
    from app.modules.shop.schemas import PlannedMeal

    plan = [PlannedMeal(day=1, meal="dinner", recipe_id="a", title="Tacos"),
            PlannedMeal(day=2, meal="dinner", recipe_id="b", title="Soup", why="Kept.")]
    out = _with_reasons(plan, [_Reason(day=1, why="Kid-friendly and uses the spinach."),
                               _Reason(day=3, why="No such meal.")])
    assert [p.why for p in out] == ["Kid-friendly and uses the spinach.", "Kept."]
    assert _why(" - ") == "" and _why(" Quick. ") == "Quick."
