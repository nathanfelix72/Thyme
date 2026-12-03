"""Thyme's own cart: filled by adds to Kroger, ended by Ordered or Clear."""

from __future__ import annotations

import pytest

from app.modules.shop.schemas import KrogerProduct

ME = {"X-User-Id": "alice"}


def product(upc: str, price: float | None = 2.5) -> KrogerProduct:
    return KrogerProduct(upc=upc, name=f"Thing {upc[0]}", size="1 lb", price=price)


@pytest.fixture()
def api(client, monkeypatch):
    from app.modules.shared import config

    monkeypatch.setattr(config, "THYME_SECRETS_KEY", "")
    return client


def fill(*lines, unknown=False, user="alice", source="Soup"):
    from app.modules.shop import cart

    # (product, quantity) or (product, quantity, ingredient)
    cart.record(user, [(*line, None)[:3] for line in lines], source, unknown)


def test_starts_empty(api):
    body = api.get("/api/cart", headers=ME).json()
    assert body == {"items": [], "estimated_total": 0}


def test_records_lines_and_totals(api):
    fill((product("1" * 13), 2), (product("2" * 13, None), 1))
    body = api.get("/api/cart", headers=ME).json()
    assert [(i["name"], i["quantity"], i["source"]) for i in body["items"]] == [
        ("Thing 1", 2, "Soup"),
        ("Thing 2", 1, "Soup"),
    ]
    assert body["estimated_total"] == 5.0  # unpriced counts as nothing


def test_each_person_has_their_own_cart(api):
    fill((product("1" * 13), 1), user="bob")
    assert api.get("/api/cart", headers=ME).json()["items"] == []


def test_remove_and_confirm(api):
    fill((product("1" * 13), 1), unknown=True)
    fill((product("2" * 13), 1))
    first, second = api.get("/api/cart", headers=ME).json()["items"]
    assert first["unknown"] and not second["unknown"]

    body = api.post(f"/api/cart/items/{first['id']}/confirm", headers=ME).json()
    assert not body["items"][0]["unknown"]

    body = api.delete(f"/api/cart/items/{second['id']}", headers=ME).json()
    assert [i["id"] for i in body["items"]] == [first["id"]]
    assert api.delete(f"/api/cart/items/{second['id']}", headers=ME).status_code == 404


def test_clear_records_nothing(api):
    from app.modules.settings.store import get_store

    fill((product("1" * 13), 1))
    assert api.post("/api/cart/clear", headers=ME).json()["items"] == []
    assert not get_store().get("alice").cart_orders


def test_ordered_uses_estimate_by_default(api):
    from app.modules.settings.store import get_store

    fill((product("1" * 13), 2))
    order = api.post("/api/cart/ordered", json={}, headers=ME).json()
    assert (order["estimated_total"], order["actual_total"]) == (5.0, 5.0)
    assert len(order["items"]) == 1
    assert api.get("/api/cart", headers=ME).json()["items"] == []
    assert [o["id"] for o in get_store().get("alice").cart_orders] == [order["id"]]


def test_ordered_keeps_what_was_actually_paid(api):
    fill((product("1" * 13), 2))
    order = api.post("/api/cart/ordered", json={"actual_total": 6.37}, headers=ME).json()
    assert (order["estimated_total"], order["actual_total"]) == (5.0, 6.37)


def test_ordered_needs_items_and_a_sane_total(api):
    assert api.post("/api/cart/ordered", json={}, headers=ME).status_code == 409
    fill((product("1" * 13), 1))
    res = api.post("/api/cart/ordered", json={"actual_total": -1}, headers=ME)
    assert res.status_code == 422


# --- filled by the real add paths ---


@pytest.fixture()
def kroger(monkeypatch, tmp_data):
    from app.modules.shared import config
    from app.modules.shop import kroger_account, kroger_client

    monkeypatch.setattr(config, "THYME_SECRETS_KEY", "")

    class State:
        outcome: Exception | None = None

    state = State()

    def add(_token, _lines):
        if state.outcome:
            raise state.outcome

    monkeypatch.setattr(kroger_account, "user_access_token", lambda _uid: "tok")
    monkeypatch.setattr(
        kroger_client,
        "get_product",
        lambda upc, _loc: KrogerProduct(upc=upc, name="Mozzarella", price=3.0, pickup=True,
                                        in_stock=True),
    )
    monkeypatch.setattr(kroger_client, "add_to_cart", add)
    return state


def test_deal_add_is_saved(kroger):
    from app.modules.shop import cart
    from app.modules.shop.orders import add_product

    add_product("alice", "loc", "1" * 13, 2, "PICKUP")
    [line] = cart.items("alice")
    assert (line["name"], line["quantity"], line["price"], line["source"], line["unknown"]) == (
        "Mozzarella", 2, 3.0, "Weekly ad", False
    )


def test_unclear_deal_add_is_saved_and_flagged(kroger):
    from app.modules.shop import cart
    from app.modules.shop.kroger_client import KrogerCartUnknown
    from app.modules.shop.orders import add_product

    kroger.outcome = KrogerCartUnknown()
    add_product("alice", "loc", "1" * 13, 1, "PICKUP")
    assert [line["unknown"] for line in cart.items("alice")] == [True]


def test_refused_deal_add_is_not_saved(kroger):
    from app.modules.shop import cart
    from app.modules.shop.kroger_client import KrogerError
    from app.modules.shop.orders import add_product

    kroger.outcome = KrogerError("no")
    with pytest.raises(KrogerError):
        add_product("alice", "loc", "1" * 13, 1, "PICKUP")
    assert cart.items("alice") == []


def test_a_cart_save_failure_still_reports_the_add(kroger, monkeypatch):
    from app.modules.shop import cart
    from app.modules.shop.orders import add_product

    def broken(*_args, **_kw):
        raise RuntimeError("disk full")

    monkeypatch.setattr(cart, "record", broken)
    assert add_product("alice", "loc", "1" * 13, 1, "PICKUP").added == 1


# --- what the Budget page counts as spent ---


def order_on(api, when: str, actual: float | None = None):
    """Mark a one-item cart ordered at `when` (local noon in Boise)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.modules.shop import cart

    fill((product("1" * 13), 2))
    stamp = datetime.fromisoformat(f"{when}T12:00").replace(tzinfo=ZoneInfo("America/Boise"))
    real_time = cart.time.time
    cart.time.time = lambda: stamp.timestamp()
    try:
        body = {} if actual is None else {"actual_total": actual}
        assert api.post("/api/cart/ordered", json=body, headers=ME).status_code == 200
    finally:
        cart.time.time = real_time


def spent(api, start: str):
    res = api.get(f"/api/budget/spent?start={start}&timezone_name=America/Boise", headers=ME)
    assert res.status_code == 200, res.text
    return res.json()


def test_spent_counts_the_weeks_orders_at_their_actual_total(api):
    order_on(api, "2026-11-29", actual=6.37)  # Sunday: this week
    order_on(api, "2026-12-05")  # Saturday: this week, estimate 5.00
    order_on(api, "2026-12-06")  # next Sunday: next week
    week = spent(api, "2026-12-02")
    assert (week["week_start"], week["week_end"]) == ("2026-11-29", "2026-12-05")
    assert week["spent"] == 11.37
    assert [o["ordered_on"] for o in week["orders"]] == ["2026-11-29", "2026-12-05"]
    assert week["orders"][0]["item_count"] == 2
    assert week["budget"] is None and week["left"] is None
    assert spent(api, "2026-12-06")["spent"] == 5.0


def test_spent_is_measured_against_the_weekly_budget(api):
    api.put("/api/budget/settings", json={"amount": 100, "period": "weekly"}, headers=ME)
    order_on(api, "2026-12-01", actual=30)
    week = spent(api, "2026-12-01")
    assert (week["budget"], week["left"]) == (100.0, 70.0)


def test_spent_rejects_a_bad_time_zone(api):
    res = api.get("/api/budget/spent?timezone_name=Not/AZone", headers=ME)
    assert res.status_code == 400


def test_ordered_stocks_the_pantry(api, monkeypatch):
    from app.modules import pantry
    from app.modules.shop import stock

    monkeypatch.setattr(stock, "_ingredient_phrases", lambda: [])
    pantry.add_item("alice", "heavy cream", "8 fl oz")
    fill((product("1" * 13).model_copy(update={"size": "1 pt"}), 1, "heavy cream"))
    fill((product("2" * 13), 2))  # a deal: no ingredient, so the product's name
    order = api.post("/api/cart/ordered", json={}, headers=ME).json()
    assert (order["pantry_added"], order["pantry_updated"]) == (1, 1)
    have = {i["name"]: i["quantity"] for i in pantry.list_items("alice")}
    assert have == {"heavy cream": "24 fl oz", "Thing 2": "2 lb"}


def test_clear_leaves_the_pantry_alone(api):
    from app.modules import pantry

    fill((product("1" * 13), 1, "heavy cream"))
    api.post("/api/cart/clear", headers=ME)
    assert pantry.list_items("alice") == []


def test_this_weeks_cart_counts_apart_from_spent(api):
    from datetime import date

    api.put("/api/budget/settings", json={"amount": 100, "period": "weekly"}, headers=ME)
    order_on(api, date.today().isoformat(), actual=30)
    fill((product("1" * 13), 4))  # $10 still in the cart
    week = spent(api, date.today().isoformat())
    assert (week["spent"], week["in_cart"], week["in_cart_items"], week["left"]) == (30.0, 10.0, 4, 60.0)


def test_other_weeks_leave_the_cart_out(api):
    fill((product("1" * 13), 4))
    week = spent(api, "2020-01-01")
    assert (week["in_cart"], week["in_cart_items"]) == (0, 0)
