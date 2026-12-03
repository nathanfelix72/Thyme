"""Shopping run API: agent in the background, decisions, and cart adds.

Every Kroger and model call is faked. The real cart is never reachable here.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage

from app.modules.shop import agent, kroger_account, kroger_client, orders, runs
from app.modules.shop.kroger_client import (
    KrogerAuthError,
    KrogerCartUnknown,
    KrogerError,
)
from app.modules.shop.schemas import KrogerProduct

BASE = "/api/shop/runs"
A, B, C = (f"000000000000{i}" for i in range(1, 4))
ME, OTHER = {"X-User-Id": "alice"}, {"X-User-Id": "mallory"}


def product(upc, **kw):
    base = dict(name=f"P{upc[-1]}", brand="Acme", size="1 pt", price=4.0, pickup=True)
    return KrogerProduct(upc=upc, **{**base, **kw})


def call(name, **args):
    calls = [{"name": name, "args": args, "id": "c"}]
    return AIMessage(content="", tool_calls=calls)


class Model:
    """Searches, then proposes A. After any human note, proposes B."""

    def __init__(self):
        self.prompts = []

    def bind_tools(self, tools):
        # The need node gets no need back, so the agent runs as before.
        if tools == [agent.state_need]:
            return type("NoNeed", (), {"invoke": lambda _s, _m: AIMessage("")})()
        return self

    def invoke(self, messages):
        self.prompts.append(messages)
        text = " ".join(str(m.content) for m in messages[1:])
        if "explode" in text:
            raise RuntimeError("key sk-secret")
        if not any(m.type == "tool" for m in messages):
            return call("search_products", term="cream")
        upc, other = (B, A) if "asked" in text else (A, B)
        return call(
            "propose_match",
            upc=upc,
            quantity=1,
            alternatives=[other],
            reason="Fits.",
            confidence="high",
        )


class World:
    """Everything outside Thyme, and a record of what reached it."""

    def __init__(self):
        self.model = Model()
        self.catalog = {u: product(u) for u in (A, B, C)}
        self.carts = []
        self.locations = []
        self.cart_error = None
        self.lookup_error = None
        self.token_error = None
        self.jobs = []
        self.defer = False

    def submit(self, job):
        self.jobs.append(job) if self.defer else job()

    def search(self, term, location, **_kw):
        self.locations.append(location)
        if term == "cream":
            return [self.catalog[A], self.catalog[B]]
        return [self.catalog[C]]

    def get(self, upc, location):
        self.locations.append(location)
        if self.lookup_error:
            raise self.lookup_error
        return self.catalog[upc]

    def token(self, _user):
        if self.token_error:
            raise self.token_error
        return "tok"

    def add(self, token, items):
        assert token == "tok"
        self.carts.append([(i.upc, i.quantity, i.modality) for i in items])
        if self.cart_error:
            raise self.cart_error


@pytest.fixture()
def world(client, monkeypatch):
    from app.modules.settings.store import get_store
    from app.modules.shared import config

    monkeypatch.setattr(config, "THYME_SECRETS_KEY", "")
    w = World()
    monkeypatch.setattr(orders, "_submit", w.submit)
    monkeypatch.setattr(agent, "model_for", lambda _s: w.model)
    monkeypatch.setattr(kroger_client, "search_products", w.search)
    monkeypatch.setattr(kroger_client, "get_product", w.get)
    monkeypatch.setattr(kroger_client, "add_to_cart", w.add)
    monkeypatch.setattr(kroger_account, "user_access_token", w.token)
    settings = get_store().get("alice")
    settings.kroger_refresh_token = "r"
    settings.kroger_store = {"location_id": "S1", "name": "Store", "address": ""}
    settings.always_exclude_ingredients = ["peanuts"]
    get_store().save(settings)
    w.client = client
    return w


def post(world, path, body=None, user=ME):
    return world.client.post(f"{BASE}{path}", json=body or {}, headers=user)


def begin(world, names=("cream",), **kw):
    body = {"title": "Soup", "ingredients": [{"name": n} for n in names], **kw}
    res = post(world, "", body)
    assert res.status_code == 201, res.text
    return res.json()


def fetch(world, run, user=ME):
    return world.client.get(f"{BASE}/{run['id']}", headers=user)


def act(world, run, action, pos=0, user=ME, **body):
    current = fetch(world, run).json()["items"][pos]
    body = {"version": current["version"], **body}
    return post(world, f"/{run['id']}/items/{pos}/{action}", body, user)


def add(world, run, user=ME, body=None):
    return post(world, f"/{run['id']}/add", body, user)


def statuses(world, run):
    return [i["status"] for i in fetch(world, run).json()["items"]]


# --- starting ---


def test_start_returns_at_once_then_fills_in(world):
    world.defer = True
    run = begin(world)
    assert run["searching"] is True
    assert run["items"][0]["status"] == "queued"
    for job in world.jobs:
        job()
    run = fetch(world, run).json()
    item = run["items"][0]
    assert run["searching"] is False
    assert (item["status"], item["product"]["upc"]) == ("pending", A)
    assert [p["upc"] for p in item["alternatives"]] == [B]
    assert [s["tool"] for s in item["steps"]] == ["search_products", "propose_match"]
    assert item["steps"][0]["detail"] == "cream"


def test_store_and_preferences_come_from_settings_not_the_request(world):
    run = begin(world, location_id="EVIL", excluded=[], shopping_preference="x")
    assert set(world.locations) == {"S1"}
    context = runs.get_run_store().get("alice", run["id"]).context
    assert (context.excluded, context.shopping_preference) == (["peanuts"], "cheapest")


def test_responses_do_not_expose_the_conversation(world):
    text = fetch(world, begin(world, raw_text="SECRET RECIPE")).text
    assert "SECRET RECIPE" not in text
    assert "snapshot" not in text
    assert "You shop for" not in text


@pytest.mark.parametrize("missing", ["kroger_refresh_token", "kroger_store"])
def test_start_needs_account_and_store(world, missing):
    from app.modules.settings.store import get_store

    settings = get_store().get("alice")
    setattr(settings, missing, None)
    get_store().save(settings)
    res = post(world, "", {"ingredients": [{"name": "x"}]})
    assert res.status_code == 409
    assert "Profile" in res.json()["detail"]


def test_start_without_an_api_key_explains(world, monkeypatch):
    def no_key(_settings):
        raise ValueError("Anthropic provider selected but no API key is saved.")

    monkeypatch.setattr(agent, "model_for", no_key)
    res = post(world, "", {"ingredients": [{"name": "x"}]})
    assert res.status_code == 400
    assert "AI settings" in res.json()["detail"]


def test_active_run_limit(world):
    world.defer = True
    for _ in range(orders.MAX_ACTIVE_RUNS):
        begin(world)
    assert post(world, "", {"ingredients": [{"name": "x"}]}).status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"ingredients": []},
        {"ingredients": [{"name": " "}]},
        {"ingredients": [{"name": "x"}] * 41},
        {"ingredients": [{"name": "x"}], "modality": "SHIP"},
    ],
)
def test_bad_requests(world, body):
    assert post(world, "", body).status_code == 422


def test_model_failure_is_shown_without_details(world):
    run = begin(world, ("explode", "cream"))
    text = fetch(world, run).text
    items = fetch(world, run).json()["items"]
    assert [i["agent_status"] for i in items] == ["failed", "proposed"]
    assert "sk-secret" not in text


def test_crashed_agent_never_leaves_an_item_searching(world, monkeypatch):
    def crash(*_a, **_k):
        raise RuntimeError

    monkeypatch.setattr(agent, "build_agent", crash)
    run = begin(world)
    assert fetch(world, run).json()["items"][0]["agent_status"] == "failed"
    assert statuses(world, run) == ["pending"]


# --- access ---


def test_every_endpoint_needs_sign_in(world, monkeypatch):
    from app.modules.shared import config

    run = begin(world)
    monkeypatch.setattr(config, "ALLOW_ANON", False)
    root = f"{BASE}/{run['id']}"
    assert world.client.get(root).status_code == 401
    assert world.client.post(BASE, json={}).status_code == 401
    for path in ("approve", "skip", "reopen", "change", "retry", "search"):
        assert world.client.post(f"{root}/items/0/{path}", json={}).status_code == 401
    assert world.client.post(f"{root}/add").status_code == 401


def test_other_users_see_nothing_and_change_nothing(world):
    run = begin(world)
    act(world, run, "approve")
    assert fetch(world, run, OTHER).status_code == 404
    for action, body in (
        ("approve", {}),
        ("skip", {}),
        ("reopen", {}),
        ("change", {"upc": B, "quantity": 1}),
        ("retry", {}),
        ("search", {"term": "milk"}),
    ):
        assert act(world, run, action, user=OTHER, **body).status_code == 404
    assert add(world, run, OTHER).status_code == 404
    assert statuses(world, run) == ["approved"]
    assert world.carts == []


# --- decisions ---


def test_nothing_is_added_without_approval(world):
    run = begin(world)
    assert add(world, run).status_code == 409
    assert world.carts == []


def test_request_cannot_smuggle_items_into_the_cart(world):
    run = begin(world, ("cream", "milk"))
    act(world, run, "approve")
    # Products and quantities can't be named: checked items are only (pos, version).
    smuggled = {"items": [{"upc": C, "quantity": 9}]}
    assert add(world, run, body=smuggled).status_code == 422
    assert world.carts == []
    assert add(world, run, body={"upcs": [B]}).json()["added"] == 1
    assert world.carts == [[(A, 1, "PICKUP")]]


def test_stale_approval_is_refused(world):
    run = begin(world)
    shown = fetch(world, run).json()["items"][0]["version"]
    act(world, run, "change", upc=B, quantity=1)
    res = post(world, f"/{run['id']}/items/0/approve", {"version": shown})
    assert res.status_code == 409
    assert statuses(world, run) == ["pending"]


def test_swap_approve_and_add(world):
    run = begin(world)
    act(world, run, "change", upc=B, quantity=2)
    run = act(world, run, "approve").json()
    assert run["approved_total"] == 8.0
    assert run["items"][0]["product"]["upc"] == B
    assert [p["upc"] for p in run["items"][0]["alternatives"]] == [A]
    add(world, run)
    assert world.carts == [[(B, 2, "PICKUP")]]


def test_reason_is_only_shown_beside_the_agents_own_pick(world):
    run = begin(world)

    def reason():
        return fetch(world, run).json()["items"][0]["reason"]

    assert reason() == "Fits."
    act(world, run, "change", upc=B, quantity=1)
    assert reason() == ""
    act(world, run, "change", upc=A, quantity=2)
    assert reason() == "Fits."


def test_skip_and_reopen(world):
    run = begin(world)
    act(world, run, "skip")
    assert statuses(world, run) == ["skipped"]
    act(world, run, "reopen")
    assert statuses(world, run) == ["pending"]


def test_own_search_then_choose(world):
    run = begin(world)
    assert act(world, run, "change", upc=C, quantity=1).status_code == 409
    found = act(world, run, "search", term="other").json()["products"]
    assert [p["upc"] for p in found] == [C]
    res = act(world, run, "change", upc=C, quantity=1)
    assert res.json()["items"][0]["product"]["upc"] == C


def test_own_search_warns_about_excluded_products(world):
    world.catalog[C] = product(C, name="Peanut Butter")
    run = begin(world)
    [found] = act(world, run, "search", term="other").json()["products"]
    assert found["excluded_because"] == "peanuts"


def test_retry_resumes_the_agent_and_needs_new_approval(world):
    run = begin(world)
    act(world, run, "approve")
    act(world, run, "retry", note="the other brand")
    item = fetch(world, run).json()["items"][0]
    assert (item["status"], item["product"]["upc"]) == ("pending", B)
    assert item["retries_left"] == agent.MAX_RETRIES - 1
    assert "the other brand" in world.model.prompts[-1][-1].content
    assert len(world.locations) == 1  # remembered its search
    assert add(world, run).status_code == 409


def test_retry_after_a_crash_starts_over_with_the_note(world, monkeypatch):
    real = agent.build_agent
    monkeypatch.setattr(agent, "build_agent", lambda *_a: 1 / 0)
    run = begin(world)
    monkeypatch.setattr(agent, "build_agent", real)
    act(world, run, "retry", note="organic")
    item = fetch(world, run).json()["items"][0]
    assert item["status"] == "pending"
    assert item["product"]
    assert item["retries_left"] == agent.MAX_RETRIES - 1
    assert "organic" in world.model.prompts[0][1].content


def test_retries_run_out(world):
    run = begin(world)
    for _ in range(agent.MAX_RETRIES):
        assert act(world, run, "retry").status_code == 200
    assert act(world, run, "retry").status_code == 409


@pytest.mark.parametrize("pos", ["7", "-1", "40", "x"])
def test_unknown_items(world, pos):
    run = begin(world)
    res = post(world, f"/{run['id']}/items/{pos}/skip", {"version": 1})
    assert res.status_code in (404, 422)


def test_unknown_run(world):
    assert world.client.get(f"{BASE}/{'0' * 32}", headers=ME).status_code == 404
    assert world.client.get(f"{BASE}/nope", headers=ME).status_code == 422


# --- adding ---


def test_add_marks_items_added_and_only_once(world):
    run = begin(world)
    act(world, run, "approve")
    body = add(world, run).json()
    assert (body["added"], body["run"]["items"][0]["status"]) == (1, "added")
    assert add(world, run).status_code == 409
    assert len(world.carts) == 1


def test_added_items_are_saved_to_the_thyme_cart(world):
    run = begin(world)
    act(world, run, "approve")
    add(world, run)
    [line] = world.client.get("/api/cart", headers=ME).json()["items"]
    assert (line["upc"], line["source"], line["unknown"]) == (A, "Soup", False)
    assert world.client.get("/api/cart", headers=OTHER).json()["items"] == []


# --- adding the checked items ---


def checked(world, run, *positions):
    items = fetch(world, run).json()["items"]
    return {"items": [{"pos": p, "version": items[p]["version"]} for p in positions]}


def test_adds_only_the_checked_items(world):
    run = begin(world, ("cream", "milk"))
    act(world, run, "change", 1, upc=B, quantity=1)
    body = add(world, run, body=checked(world, run, 1)).json()
    assert body["added"] == 1
    assert world.carts == [[(B, 1, "PICKUP")]]
    assert [i["status"] for i in body["run"]["items"]] == ["pending", "added"]


def test_unchecking_an_earlier_approval_leaves_it_out(world):
    run = begin(world, ("cream", "milk"))
    act(world, run, "approve", 0)
    act(world, run, "change", 1, upc=B, quantity=1)
    add(world, run, body=checked(world, run, 1))
    assert world.carts == [[(B, 1, "PICKUP")]]
    assert statuses(world, run) == ["pending", "added"]


def test_checked_items_wait_for_every_search(world):
    world.defer = True
    run = begin(world, ("cream", "milk"))
    world.jobs.pop(0)()  # only the first is found
    res = add(world, run, body={"items": [{"pos": 0, "version": 3}]})
    assert res.status_code == 409 and "every item" in res.json()["detail"]
    assert world.carts == []


def test_a_stale_check_adds_nothing(world):
    run = begin(world, ("cream", "milk"))
    stale = checked(world, run, 0, 1)
    act(world, run, "change", 1, upc=B, quantity=2)
    assert add(world, run, body=stale).status_code == 409
    assert world.carts == [] and statuses(world, run) == ["pending", "pending"]


def test_nothing_checked_is_refused(world):
    run = begin(world)
    assert add(world, run, body={"items": []}).status_code == 409


def test_delivery_is_passed_on(world):
    world.catalog = {u: product(u, delivery=True) for u in (A, B, C)}
    run = begin(world, modality="DELIVERY")
    act(world, run, "approve")
    add(world, run)
    assert world.carts == [[(A, 1, "DELIVERY")]]


def test_shared_product_is_one_line(world):
    run = begin(world, ("cream", "more cream"))
    act(world, run, "approve", 0)
    act(world, run, "approve", 1)
    assert add(world, run).json()["added"] == 2
    assert world.carts == [[(A, 2, "PICKUP")]]


@pytest.mark.parametrize(
    ("now", "why"),
    [
        ({"price": 9.0}, "price changed from $4.00 to $9.00"),
        ({"price": None}, "price changed"),
        ({"in_stock": False}, "no longer available"),
        ({"pickup": False}, "no longer available"),
        ({"size": "1 qt"}, "size changed"),
    ],
)
def test_changed_product_goes_back_instead_of_to_the_cart(world, now, why):
    run = begin(world)
    act(world, run, "approve")
    world.catalog[A] = product(A, **now)
    body = add(world, run).json()
    item = body["run"]["items"][0]
    assert (body["added"], body["sent_back"]) == (0, 1)
    assert item["status"] == "pending"
    assert why in item["note"]
    assert world.carts == []


def test_unchanged_items_are_still_added(world):
    run = begin(world, ("cream", "milk"))
    act(world, run, "change", 1, upc=B, quantity=1)
    act(world, run, "approve", 0)
    act(world, run, "approve", 1)
    world.catalog[A] = product(A, price=5.0)
    body = add(world, run).json()
    assert (body["added"], body["sent_back"]) == (1, 1)
    assert world.carts == [[(B, 1, "PICKUP")]]
    assert statuses(world, run) == ["pending", "added"]


def test_new_price_can_be_approved_and_added(world):
    run = begin(world)
    act(world, run, "approve")
    world.catalog[A] = product(A, price=5.0)
    add(world, run)
    assert act(world, run, "approve").json()["approved_total"] == 5.0
    assert add(world, run).json()["added"] == 1


def test_unconfirmed_add_is_unknown_and_never_resent(world):
    run = begin(world)
    act(world, run, "approve")
    world.cart_error = KrogerCartUnknown()
    body = add(world, run).json()
    assert body["unknown"] == 1
    assert "Check your Kroger cart" in body["message"]
    world.cart_error = None
    assert add(world, run).status_code == 409
    assert statuses(world, run) == ["unknown"]
    assert len(world.carts) == 1


def test_unexpected_error_while_sending_is_unknown(world):
    run = begin(world)
    act(world, run, "approve")
    world.cart_error = ZeroDivisionError()
    with pytest.raises(ZeroDivisionError):
        add(world, run)
    assert statuses(world, run) == ["unknown"]


@pytest.mark.parametrize(
    ("error", "code"), [(KrogerError("Refused."), 502), (KrogerAuthError(), 409)]
)
def test_refused_add_stays_approved(world, error, code):
    run = begin(world)
    act(world, run, "approve")
    world.cart_error = error
    assert add(world, run).status_code == code
    assert statuses(world, run) == ["approved"]


@pytest.mark.parametrize("error", [KrogerError("Down."), ZeroDivisionError()])
def test_failed_recheck_sends_nothing_and_stays_approved(world, error):
    run = begin(world)
    act(world, run, "approve")
    world.lookup_error = error
    if isinstance(error, KrogerError):
        assert add(world, run).status_code == 502
    else:
        with pytest.raises(ZeroDivisionError):
            add(world, run)
    assert statuses(world, run) == ["approved"]
    assert world.carts == []


def test_sign_in_problem_touches_nothing(world):
    run = begin(world)
    act(world, run, "approve")
    before = fetch(world, run).json()
    world.token_error = KrogerAuthError()
    assert add(world, run).status_code == 409
    assert fetch(world, run).json() == before


def test_too_many_of_one_product_sends_nothing(world):
    run = begin(world, tuple(f"cream {i}" for i in range(6)))
    for pos in range(6):
        act(world, run, "change", pos, upc=A, quantity=20)
        act(world, run, "approve", pos)
    assert add(world, run).status_code == 400
    assert statuses(world, run) == ["approved"] * 6
    assert world.carts == []


def test_recheck_uses_the_store_the_run_was_made_for(world):
    from app.modules.settings.store import get_store

    run = begin(world)
    act(world, run, "approve")
    settings = get_store().get("alice")
    settings.kroger_store = {"location_id": "S2", "name": "New", "address": ""}
    get_store().save(settings)
    add(world, run)
    assert set(world.locations) == {"S1"}


# --- the agent's reasoning ---

EXPLAINED = {
    "confidence": "low",
    "need": {"food": "cream", "amount": 2.0, "unit": "cup"},
    "quantity_reason": "One pint is enough.",
    "tradeoff": "Costs more.",
    "better_deal": "P2 costs less.",
    "alternative_notes": {B: "Bigger."},
}


def test_reasoning_is_shown_and_hidden_after_a_swap(world, monkeypatch):
    real = agent.start
    monkeypatch.setattr(agent, "start", lambda *a, **k: {**real(*a, **k), **EXPLAINED})
    run = begin(world)
    item = fetch(world, run).json()["items"][0]
    for key in EXPLAINED.keys() - {"need"}:
        assert item[key] == EXPLAINED[key]
    assert item["need"]["food"] == "cream"

    item = act(world, run, "change", upc=A, quantity=2).json()["items"][0]
    assert (item["quantity_reason"], item["tradeoff"]) == ("", "Costs more.")

    item = act(world, run, "change", upc=B, quantity=1).json()["items"][0]
    assert item["confidence"] is None
    assert (item["tradeoff"], item["better_deal"]) == ("", "")
    assert item["alternative_notes"] == {}
    assert item["need"]["food"] == "cream"  # about the ingredient, not the pick


def test_coverage_follows_the_chosen_quantity(world):
    body = [{"name": "cream", "quantity": "4", "unit": "cups"}]
    run = begin(world, ingredients=body)
    cover = fetch(world, run).json()["items"][0]["coverage"]
    assert (cover["enough"], cover["packages_needed"]) == (False, 2)
    run = act(world, run, "change", upc=A, quantity=2).json()
    cover = run["items"][0]["coverage"]
    assert (cover["enough"], cover["total_price"]) == (True, 8.0)


def test_results_saved_before_reasoning_existed_still_load(world, monkeypatch):
    real = agent.start
    old = ("status", "product", "quantity", "alternatives", "reason", "trace")

    def start(*a, **k):
        result = real(*a, **k)
        return {key: result[key] for key in old}

    monkeypatch.setattr(agent, "start", start)
    item = fetch(world, begin(world)).json()["items"][0]
    assert item["product"]["upc"] == A
    assert (item["need"], item["confidence"]) == (None, None)
