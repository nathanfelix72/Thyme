"""Shopping agent with a scripted model and a fake Kroger catalog."""

from __future__ import annotations

import time

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.modules.recipes.schemas import Ingredient
from app.modules.shop import agent as shop
from app.modules.shop import kroger_client
from app.modules.shop.catalog import excluded_match, is_house_brand, unit_price
from app.modules.shop.schemas import KrogerProduct

A, B, OUT, NUT = (f"000000000000{i}" for i in range(1, 5))


def product(upc, name="Heavy Cream", **kw):
    base = dict(brand="Acme", size="1 pt", price=4.0, in_stock=True, pickup=True)
    return KrogerProduct(upc=upc, name=name, **{**base, **kw})


CATALOG = [
    product(A),
    product(B, "Kroger Heavy Cream", brand="Kroger"),
    product(OUT, "Sold Out Cream", in_stock=False),
    product(NUT, "Peanut Cream"),
]


class ScriptedModel:
    """Replies in order; the last reply repeats. Records what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def invoke(self, messages):
        self.prompts.append(messages)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        return reply


def calls(*pairs):
    return AIMessage(
        content="",
        tool_calls=[
            {"name": n, "args": a, "id": f"c{i}"} for i, (n, a) in enumerate(pairs)
        ],
    )


def search(term="cream"):
    return calls(("search_products", {"term": term}))


def propose(upc=A, alternatives=(B,), **kw):
    args = {"quantity": 1, "reason": "Fits.", "confidence": "high", **kw}
    return calls(
        ("propose_match", {"upc": upc, "alternatives": list(alternatives), **args})
    )


NO_MATCH = calls(("report_no_match", {"reason": "None here."}))


@pytest.fixture()
def kroger(monkeypatch):
    searches = []

    def fake_search(term, location_id, **_kw):
        searches.append((term, location_id))
        return [] if term == "nothing" else list(CATALOG)

    monkeypatch.setattr(kroger_client, "search_products", fake_search)
    monkeypatch.setattr(
        kroger_client,
        "get_product",
        lambda upc, _loc: next(p for p in CATALOG if p.upc == upc),
    )
    return searches


def run(*replies, **ctx):
    model = ScriptedModel(*replies)
    context = shop.ShopContext(location_id="STORE", **ctx)
    graph = shop.build_agent(model, context, InMemorySaver())
    result = shop.start(graph, "t", Ingredient(name="cream", quantity="1", unit="cup"))
    return result, model, graph


def errors(result):
    return [t["result"] for t in result["trace"] if t.get("error")]


# --- agency ---


def test_searches_then_proposes(kroger):
    result, model, _ = run(search(), propose())
    assert result["status"] == "proposed"
    assert result["product"]["upc"] == A
    assert [p["upc"] for p in result["alternatives"]] == [B]
    assert kroger == [("cream", "STORE")]
    assert "1 cup cream" in model.prompts[0][1].content


def test_researches_after_empty_result(kroger):
    result, _, _ = run(search("nothing"), search("heavy cream"), propose())
    assert [t for t, _ in kroger] == ["nothing", "heavy cream"]
    assert result["status"] == "proposed"


def test_reports_no_match(kroger):
    result, _, _ = run(search("nothing"), NO_MATCH)
    assert (result["status"], result["product"]) == ("no_match", None)


def test_context_tools(kroger):
    result, model, _ = run(
        calls(("get_recipe_context", {}), ("get_user_preferences", {})),
        NO_MATCH,
        recipe_title="Alfredo",
        shopping_preference="name_brand",
    )
    replies = [m.content for m in model.prompts[1] if isinstance(m, ToolMessage)]
    assert "Alfredo" in replies[0]
    assert "name_brand" in replies[1]
    assert not kroger


def test_there_is_no_cart_tool():
    assert set(shop.TOOLS) == {
        "search_products",
        "get_product_details",
        "get_recipe_context",
        "get_user_preferences",
        "propose_match",
        "report_no_match",
    }


# --- guardrails ---


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (propose("9999999999999"), "did not come from your searches"),
        (propose(A, ["9999999999999"]), "did not come from your searches"),
        (propose(OUT), "out of stock"),
        (propose(NUT), "excluded ingredient"),
        (propose(quantity=0), "Invalid arguments"),
        (calls(("add_to_cart", {"upc": A})), "no such tool"),
        (calls(("get_product_details", {"upc": "x"})), "Unknown UPC"),
    ],
)
def test_bad_call_is_refused_and_agent_recovers(kroger, bad, message):
    result, _, _ = run(search(), bad, propose(), excluded=["peanuts"])
    assert any(message in e for e in errors(result))
    assert result["product"]["upc"] == A


def test_proposing_before_searching_is_refused(kroger):
    result, _, _ = run(propose(), search(), propose())
    assert len(errors(result)) == 1


def test_unsuitable_alternatives_are_dropped(kroger):
    result, _, _ = run(
        search(), propose(A, [A, OUT, NUT, B, B]), excluded=["peanut"]
    )
    assert [p["upc"] for p in result["alternatives"]] == [B]


def test_model_cannot_alter_product_facts(kroger):
    result, _, _ = run(search(), propose(price=0.01, name="Free"))
    assert result["product"] == CATALOG[0].model_dump()


def test_model_cannot_choose_the_store(kroger):
    run(
        calls(("search_products", {"term": "cream", "location_id": "EVIL"})),
        NO_MATCH,
    )
    assert kroger == [("cream", "STORE")]


def test_lookup_limit(kroger):
    result, _, _ = run(search())
    assert len(kroger) == shop.MAX_LOOKUPS
    assert result["status"] == "needs_choice"
    assert result["product"] is None
    assert result["alternatives"]


def test_stopped_result_hides_unsuitable_products(kroger):
    result, _, _ = run(search(), excluded=["peanut"])
    assert [p["upc"] for p in result["alternatives"]] == [A, B]


def test_turn_limit_when_model_never_calls_a_tool(kroger):
    result, model, _ = run(AIMessage("I think cream is nice."))
    assert len(model.prompts) == shop.MAX_TURNS
    assert result["status"] == "needs_choice"
    assert isinstance(model.prompts[1][-1], HumanMessage)


def test_run_budget_is_shared(kroger):
    result, _, _ = run(search(), search(), NO_MATCH, budget=shop.CallBudget(1))
    assert len(kroger) == 1
    assert "No Kroger lookups left" in errors(result)[0]


def test_hung_model_is_cut_off(kroger, monkeypatch):
    monkeypatch.setattr(shop, "MAX_SECONDS", 0.2)
    began = time.time()
    result, _, _ = run(lambda: time.sleep(3) or NO_MATCH)
    assert result["status"] == "needs_choice"
    assert time.time() - began < 2


def test_model_error_is_reported_without_details(kroger):
    result, _, _ = run(RuntimeError("key sk-secret rejected"))
    assert result["status"] == "failed"
    assert "sk-secret" not in str(result)


def test_kroger_error_goes_back_to_agent(kroger, monkeypatch):
    def boom(*_a, **_k):
        raise kroger_client.KrogerError("Could not reach Kroger.")

    monkeypatch.setattr(kroger_client, "search_products", boom)
    result, _, _ = run(search(), NO_MATCH)
    assert errors(result) == ["Could not reach Kroger."]
    assert result["status"] == "no_match"


def test_every_tool_call_gets_a_reply(kroger):
    both = calls(
        ("report_no_match", {"reason": "x"}), ("search_products", {"term": "cream"})
    )
    _, _, graph = run(both)
    messages = graph.get_state(shop._config("t")).values["messages"]
    replies = [m.tool_call_id for m in messages if isinstance(m, ToolMessage)]
    assert replies == ["c0", "c1"]
    assert not kroger


# --- model choice ---


@pytest.mark.parametrize(
    ("setting", "expected"),
    [("claude-sonnet-5-5", "claude-sonnet-5-5"), ("", "claude-haiku-4-5")],
)
def test_agent_model_setting_leaves_other_features_alone(
    monkeypatch, setting, expected
):
    from app.modules.settings.store import UserSettings
    from app.modules.shared import config, llm

    built = []

    class Fake:
        def bind_tools(self, _tools):
            return self

    def fake_init(name, **kw):
        built.append((name, kw))
        return Fake()

    monkeypatch.setattr(llm, "init_chat_model", fake_init)
    monkeypatch.setattr(config, "SHOP_AGENT_CLAUDE_MODEL", setting)
    shop.model_for(
        UserSettings(user_id="u", provider="anthropic", anthropic_api_key="k")
    )
    llm.build_chat_model("anthropic", anthropic_api_key="k")
    assert built[0] == (f"anthropic:{expected}", {"api_key": "k"})
    assert built[1][0] == "anthropic:claude-haiku-4-5"


# --- human in the loop ---


def test_pauses_for_review(kroger):
    _, _, graph = run(search(), propose())
    state = graph.get_state(shop._config("t"))
    assert state.next == ("review",)
    shop.finish(graph, "t")
    assert graph.get_state(shop._config("t")).next == ()


def test_retry_resumes_with_the_note(kroger):
    _, model, graph = run(search(), propose(A), propose(B, [A]))
    result = shop.retry(graph, "t", "store brand please")
    assert result["product"]["upc"] == B
    assert "store brand please" in model.prompts[-1][-1].content
    # Same agent, same memory: it did not have to search again.
    assert len(kroger) == 1
    assert result["retries"] == 1
    assert {"tool": "human_feedback", "args": {"note": "store brand please"}} in result[
        "trace"
    ]


def test_retry_gets_fresh_limits(kroger):
    _, model, graph = run(search())
    model.replies = [propose()]
    assert shop.retry(graph, "t", "")["status"] == "proposed"


def test_retries_are_limited(kroger):
    _, model, graph = run(search(), propose())
    for _ in range(shop.MAX_RETRIES):
        shop.retry(graph, "t", "again")
    asked = len(model.prompts)
    result = shop.retry(graph, "t", "again")
    assert len(model.prompts) == asked
    assert result["product"]["upc"] == A


def test_ingredients_do_not_share_memory(kroger):
    model = ScriptedModel(search(), propose(), propose(), NO_MATCH)
    graph = shop.build_agent(
        model, shop.ShopContext(location_id="STORE"), InMemorySaver()
    )
    shop.start(graph, "one", Ingredient(name="cream"))
    result = shop.start(graph, "two", Ingredient(name="milk"))
    assert "did not come from your searches" in errors(result)[0]


# --- product facts ---


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ("1 pt", "$0.250 per fl oz"),
        ("16 fl oz", "$0.250 per fl oz"),
        ("5 lb", "$0.050 per oz"),
        ("1/2 gal", "$0.062 per fl oz"),
        ("4 ct / 8 fl oz", "$0.125 per fl oz"),
        ("2 ct", "$2.000 per each"),
        ("1 bunch", None),
        ("", None),
        ("0 oz", None),
        ("1/0 oz", None),
    ],
)
def test_unit_price(size, expected):
    assert unit_price(product(A, size=size)) == expected


@pytest.mark.parametrize(
    ("text", "terms", "hit"),
    [
        ("Skippy Peanut Butter", ["peanuts"], "peanuts"),
        ("Roma Tomatoes", ["tomato"], "tomato"),
        ("Blueberries", ["blueberry"], "blueberry"),
        ("Tree Nut Mix", ["tree nuts"], "tree nuts"),
        ("Eggplant", ["egg"], None),
        ("Butternut Squash", ["nut"], None),
        ("Anything", [""], None),
    ],
)
def test_excluded_match(text, terms, hit):
    assert excluded_match(text, terms) == hit


@pytest.mark.parametrize(
    ("brand", "expected"),
    [("Kroger", True), ("Simple Truth Organic", True), ("Land O' Lakes", False)],
)
def test_house_brand(brand, expected):
    assert is_house_brand(product(A, brand=brand)) is expected
