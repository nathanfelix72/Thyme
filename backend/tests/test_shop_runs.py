"""Shopping runs: approvals, ownership, restart, and adding at most once."""

from __future__ import annotations

import json
import threading
import time

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.modules.recipes.schemas import Ingredient
from app.modules.shop import agent as shop
from app.modules.shop import kroger_client, runs
from app.modules.shop.runs import Conflict, RunError, RunNotFound, RunStore
from app.modules.shop.schemas import KrogerProduct

A, B, C = (f"000000000000{i}" for i in range(1, 4))
ME, OTHER = "alice", "mallory"


def product(upc, **kw):
    return KrogerProduct(
        **{"upc": upc, "name": f"P{upc[-1]}", "price": 4.0, "pickup": True, **kw}
    )


def found(upc=A, alternatives=(B,), *, retries=0, quantity=1, **kw):
    return {
        "status": "proposed" if upc else "no_match",
        "product": product(upc, **kw).model_dump() if upc else None,
        "quantity": quantity,
        "alternatives": [product(u).model_dump() for u in alternatives],
        "reason": "ok",
        "confidence": "high",
        "trace": [],
        "retries": retries,
    }


@pytest.fixture()
def path(tmp_path):
    return tmp_path / "runs.sqlite3"


@pytest.fixture()
def store(path):
    return RunStore(path)


def make(store, n=1, modality="PICKUP"):
    ingredients = [Ingredient(name=f"item {i}", quantity="1") for i in range(n)]
    context = shop.ShopContext(location_id="S", excluded=["nuts"], steps=["Mix."])
    return store.create(ME, context, ingredients, modality)


def searched(store, run, pos=0, result=None, snapshot=None):
    ticket = store.begin_search(run, pos)
    assert store.save_result(run, pos, ticket, result or found(), snapshot)


def item(store, run, pos=0):
    return store.get(ME, run).items[pos]


def approve(store, run, pos=0):
    store.approve(ME, run, pos, item(store, run, pos).version)


def ready(store, n=1, **kw):
    run = make(store, n, **kw)
    for pos in range(n):
        searched(store, run, pos)
    return run


# --- approval ---


def test_agent_result_is_pending_not_approved(store):
    run = ready(store)
    assert item(store, run).status == "pending"
    assert store.claim_approved(ME, run) == []


def test_only_approved_items_are_claimed(store):
    run = ready(store, 3)
    approve(store, run, 1)
    store.skip(ME, run, 2, item(store, run, 2).version)
    assert [i.pos for i in store.claim_approved(ME, run)] == [1]


def test_approval_needs_the_version_that_was_shown(store):
    run = ready(store)
    shown = item(store, run).version
    store.change(ME, run, 0, shown, upc=B, quantity=1)
    with pytest.raises(Conflict):
        store.approve(ME, run, 0, shown)
    assert item(store, run).status == "pending"


@pytest.mark.parametrize("change", [{"upc": B, "quantity": 1}, {"upc": A, "quantity": 2}])
def test_changing_product_or_quantity_clears_approval(store, change):
    run = ready(store)
    approve(store, run)
    store.change(ME, run, 0, item(store, run).version, **change)
    assert item(store, run).status == "pending"
    assert store.claim_approved(ME, run) == []


def test_cannot_choose_a_product_that_was_never_shown(store):
    run = ready(store)
    with pytest.raises(Conflict):
        store.change(ME, run, 0, item(store, run).version, upc=C, quantity=1)


def test_own_search_results_can_be_chosen(store):
    run = ready(store)
    store.offer(ME, run, 0, [product(C)])
    store.change(ME, run, 0, item(store, run).version, upc=C, quantity=1)
    assert item(store, run).product.upc == C


def test_search_does_not_disturb_an_approval(store):
    run = ready(store)
    approve(store, run)
    before = item(store, run)
    store.offer(ME, run, 0, [product(A, price=99.0), product(C)])
    after = item(store, run)
    assert (after.status, after.version) == ("approved", before.version)
    assert after.product.price == 4.0


def test_offered_products_are_bounded_but_keep_the_selection(store):
    run = ready(store)
    for batch in range(10):
        upcs = [f"{batch:03d}{i:010d}" for i in range(20, 40)]
        store.offer(ME, run, 0, [product(u) for u in upcs])
    offered = item(store, run).offered
    assert len(offered) <= runs.MAX_OFFERED
    assert {A, B, upcs[0], upcs[-1]} <= set(offered)


@pytest.mark.parametrize("quantity", [0, -1, 21])
def test_quantity_limits(store, quantity):
    run = ready(store)
    with pytest.raises(RunError):
        store.change(ME, run, 0, item(store, run).version, upc=A, quantity=quantity)


def test_cannot_approve_without_a_product(store):
    run = make(store)
    searched(store, run, result=found(None))
    with pytest.raises(Conflict):
        approve(store, run)


@pytest.mark.parametrize(
    ("facts", "modality"),
    [
        ({"in_stock": False}, "PICKUP"),
        ({"pickup": False}, "PICKUP"),
        ({"delivery": False}, "DELIVERY"),
    ],
)
def test_cannot_approve_an_unavailable_product(store, facts, modality):
    run = make(store, modality=modality)
    searched(store, run, result=found(**facts))
    with pytest.raises(Conflict):
        approve(store, run)


def test_cannot_decide_while_searching(store):
    run = make(store)
    store.begin_search(run, 0)
    version = item(store, run).version
    for act in (store.approve, store.skip, store.reopen, store.start_retry):
        with pytest.raises(Conflict):
            act(ME, run, 0, version)


def test_reopen_undoes_approval_and_skip(store):
    run = ready(store)
    approve(store, run)
    store.reopen(ME, run, 0, item(store, run).version)
    store.skip(ME, run, 0, item(store, run).version)
    store.reopen(ME, run, 0, item(store, run).version)
    assert item(store, run).status == "pending"


# --- ownership and expiry ---


def test_other_users_get_not_found_everywhere(store):
    run = ready(store)
    approve(store, run)
    v = item(store, run).version
    for act in (
        lambda: store.get(OTHER, run),
        lambda: store.approve(OTHER, run, 0, v),
        lambda: store.change(OTHER, run, 0, v, upc=B, quantity=1),
        lambda: store.skip(OTHER, run, 0, v),
        lambda: store.reopen(OTHER, run, 0, v),
        lambda: store.offer(OTHER, run, 0, [product(C)]),
        lambda: store.start_retry(OTHER, run, 0, v),
        lambda: store.claim_approved(OTHER, run),
    ):
        with pytest.raises(RunNotFound):
            act()
    assert item(store, run).status == "approved"


def test_expired_run_is_gone_and_later_deleted(store, monkeypatch):
    run = ready(store)
    approve(store, run)
    now = time.time()
    monkeypatch.setattr(runs.time, "time", lambda: now + runs.RUN_SECONDS + 1)
    with pytest.raises(RunNotFound):
        store.get(ME, run)
    with pytest.raises(RunNotFound):
        store.claim_approved(ME, run)
    make(store)
    with store._tx() as db:
        rows = db.execute("SELECT 1 FROM items WHERE run_id = ?", (run,)).fetchall()
    assert rows == []


def test_unknown_item(store):
    run = ready(store)
    with pytest.raises(RunNotFound):
        store.skip(ME, run, 9, 1)


def test_run_size_limits(store):
    with pytest.raises(RunError):
        make(store, 0)
    with pytest.raises(RunError):
        make(store, runs.MAX_INGREDIENTS + 1)


# --- the agent ---


def test_search_can_only_be_claimed_once(store):
    run = make(store)
    store.begin_search(run, 0)
    with pytest.raises(Conflict):
        store.begin_search(run, 0)


def test_late_result_is_ignored(store):
    run = make(store)
    ticket = store.begin_search(run, 0)
    assert store.save_result(run, 0, ticket, found(), None)
    assert not store.save_result(run, 0, ticket, found(B), None)
    assert item(store, run).upc == A


def test_late_result_cannot_touch_an_approved_item(store):
    run = make(store)
    ticket = store.begin_search(run, 0)
    store.save_result(run, 0, ticket, found(), None)
    approve(store, run)
    assert not store.save_result(run, 0, ticket + 1, found(B), None)
    assert (item(store, run).upc, item(store, run).status) == (A, "approved")


def test_retry_clears_approval_and_returns_the_paused_agent(store):
    run = make(store)
    searched(store, run, snapshot={"memory": 1})
    approve(store, run)
    ticket, saved = store.start_retry(ME, run, 0, item(store, run).version)
    assert saved == {"memory": 1}
    assert item(store, run).status == "searching"
    assert store.save_result(run, 0, ticket, found(B, [A], retries=1), None)
    assert (item(store, run).upc, item(store, run).status) == (B, "pending")


def test_failed_retry_keeps_the_paused_agent(store):
    run = make(store)
    searched(store, run, snapshot={"memory": 1})
    ticket, _ = store.start_retry(ME, run, 0, item(store, run).version)
    store.save_result(run, 0, ticket, found(None), None)
    _, saved = store.start_retry(ME, run, 0, item(store, run).version)
    assert saved == {"memory": 1}


def test_retry_limit(store):
    run = make(store)
    searched(store, run, result=found(retries=shop.MAX_RETRIES))
    with pytest.raises(Conflict):
        store.start_retry(ME, run, 0, item(store, run).version)


def test_context_survives_storage(store):
    context = store.get(ME, make(store)).context
    assert (context.location_id, context.excluded) == ("S", ["nuts"])
    assert context.steps == ["Mix."]
    assert context.budget.take()


# --- adding at most once ---


def test_second_claim_is_empty(store):
    run = ready(store)
    approve(store, run)
    assert len(store.claim_approved(ME, run)) == 1
    assert store.claim_approved(ME, run) == []


def test_second_click_gets_only_newly_approved_items(store):
    run = ready(store, 2)
    approve(store, run, 0)
    store.claim_approved(ME, run)
    approve(store, run, 1)
    assert [i.pos for i in store.claim_approved(ME, run)] == [1]


def test_simultaneous_clicks_claim_once(store):
    run = ready(store, 5)
    for pos in range(5):
        approve(store, run, pos)
    claimed, gate = [], threading.Barrier(8)

    def click():
        gate.wait()
        claimed.extend(i.pos for i in store.claim_approved(ME, run))

    threads = [threading.Thread(target=click) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(claimed) == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("status", ["added", "unknown"])
def test_settled_items_cannot_be_added_or_changed_again(store, status):
    run = ready(store)
    approve(store, run)
    store.settle(run, store.claim_approved(ME, run), status)
    v = item(store, run).version
    assert item(store, run).status == status
    assert store.claim_approved(ME, run) == []
    for act in (
        lambda: store.approve(ME, run, 0, v),
        lambda: store.reopen(ME, run, 0, v),
        lambda: store.change(ME, run, 0, v, upc=B, quantity=1),
        lambda: store.start_retry(ME, run, 0, v),
    ):
        with pytest.raises(Conflict):
            act()


def test_definite_failure_can_be_added_later(store):
    run = ready(store)
    approve(store, run)
    store.settle(run, store.claim_approved(ME, run), "approved")
    assert len(store.claim_approved(ME, run)) == 1


def test_price_change_sends_item_back_with_new_facts(store):
    run = ready(store)
    approve(store, run)
    [claimed] = store.claim_approved(ME, run)
    store.send_back(run, claimed, product(A, price=9.0), "The price changed.")
    now = item(store, run)
    assert (now.status, now.product.price) == ("pending", 9.0)
    assert now.note == "The price changed."
    # Settling the rest of the claim must not mark this one as added.
    store.settle(run, [claimed], "added")
    assert item(store, run).status == "pending"


def test_same_product_twice_is_one_cart_line(store):
    run = ready(store, 2)
    v = item(store, run).version
    store.change(ME, run, 0, v, upc=A, quantity=3)
    items = store.get(ME, run).items
    [line] = runs.cart_items(items, "PICKUP")
    assert (line.upc, line.quantity, line.modality) == (A, 4, "PICKUP")


def test_absurd_total_is_refused_not_trimmed(store):
    run = ready(store, 6)
    for pos in range(6):
        v = item(store, run, pos).version
        store.change(ME, run, pos, v, upc=A, quantity=20)
    with pytest.raises(RunError):
        runs.cart_items(store.get(ME, run).items, "PICKUP")


# --- restart ---


def test_restart_keeps_decisions(store, path):
    run = ready(store, 2)
    approve(store, run, 0)
    store.skip(ME, run, 1, item(store, run, 1).version)
    again = RunStore(path)
    assert [i.status for i in again.get(ME, run).items] == ["approved", "skipped"]


def test_restart_closes_out_interrupted_searches(store, path):
    run = make(store, 2)
    ticket = store.begin_search(run, 0)
    again = RunStore(path)
    for got in again.get(ME, run).items:
        assert (got.status, got.result["status"]) == ("pending", "failed")
        assert got.product is None
    assert not again.save_result(run, 0, ticket, found(), None)


def test_restart_during_add_is_unknown_and_never_resent(store, path):
    run = ready(store)
    approve(store, run)
    store.claim_approved(ME, run)
    again = RunStore(path)
    assert again.get(ME, run).items[0].status == "unknown"
    assert again.claim_approved(ME, run) == []


def test_failed_transaction_changes_nothing(store):
    run = ready(store)
    with pytest.raises(RuntimeError), store._tx() as db:
        db.execute("UPDATE items SET status = 'approved'")
        raise RuntimeError
    assert item(store, run).status == "pending"


def test_one_store_per_process(tmp_data):
    assert runs.get_run_store() is runs.get_run_store()


class Scripted:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def bind_tools(self, tools):
        # The need node gets no need back, so the agent runs as before.
        if tools == [shop.state_need]:
            return type("NoNeed", (), {"invoke": lambda _s, _m: AIMessage("")})()
        return self

    def invoke(self, messages):
        self.prompts.append(messages)
        return self.replies.pop(0)


@pytest.mark.parametrize("old", [False, True])
def test_paused_agent_resumes_after_restart(store, path, monkeypatch, old):
    """Save to disk, rebuild everything, and retry with the old memory intact."""
    searches = []

    def search(term, _loc, **_kw):
        searches.append(term)
        return [product(A), product(B)]

    monkeypatch.setattr(kroger_client, "search_products", search)

    def call(name, args, i):
        # Claude's thinking blocks must come back exactly as they were sent.
        thinking = {"type": "thinking", "thinking": "", "signature": f"sig{i}"}
        calls = [{"name": name, "args": args, "id": f"c{i}"}]
        return AIMessage(content=[thinking], tool_calls=calls)

    def propose(upc, i):
        args = {"upc": upc, "quantity": 1, "reason": "r", "confidence": "high"}
        return call("propose_match", args, i)

    run = make(store)
    context = store.get(ME, run).context
    first = Scripted(call("search_products", {"term": "cream"}, 1), propose(A, 2))
    graph = shop.build_agent(first, context, InMemorySaver())
    ticket = store.begin_search(run, 0)
    result = shop.start(graph, "x", Ingredient(name="cream"))
    store.save_result(run, 0, ticket, result, shop.snapshot(graph, "x"))
    original = graph.get_state(shop._config("x")).values["messages"]

    again = RunStore(path)
    version = again.get(ME, run).items[0].version
    ticket, saved = again.start_retry(ME, run, 0, version)
    if old:  # saved before these existed
        for key in ("ingredient", "need", "nudged"):
            del saved[key]
    second = Scripted(propose(B, 3))
    graph = shop.build_agent(second, again.get(ME, run).context, InMemorySaver())
    shop.restore(graph, "y", saved)
    assert second.prompts == []  # restoring alone must not call the model
    result = shop.retry(graph, "y", "the other one")

    assert result["product"]["upc"] == B
    assert result["retries"] == 1
    assert searches == ["cream"]
    sent = second.prompts[0]
    assert sent[1:-1] == original
    assert "the other one" in sent[-1].content
    json.dumps(shop.snapshot(graph, "y"))
