"""Adding one picked deal product to the Kroger cart (Kroger faked)."""

from __future__ import annotations

import pytest


@pytest.fixture()
def kroger(monkeypatch):
    from app.modules.shop import kroger_account, kroger_client
    from app.modules.shop.schemas import KrogerProduct

    class State:
        sent: list = []
        product = KrogerProduct(upc="1" * 13, name="Tillamook Mozzarella", pickup=True,
                                delivery=False, in_stock=True)
        outcome: Exception | None = None
        forgot = False

    state = State()
    state.sent = []

    def add(token, lines):
        state.sent.append((token, lines))
        if state.outcome:
            raise state.outcome

    def forget(_uid):
        state.forgot = True

    monkeypatch.setattr(kroger_account, "user_access_token", lambda _uid: "tok")
    monkeypatch.setattr(kroger_account, "forget", forget)
    monkeypatch.setattr(kroger_client, "get_product", lambda _upc, _loc: state.product)
    monkeypatch.setattr(kroger_client, "add_to_cart", add)
    return state


def test_adds_once_with_the_picked_quantity(kroger):
    from app.modules.shop.orders import add_product

    done = add_product("u1", "loc", "1" * 13, 2, "PICKUP")
    assert done.added == 2 and "Tillamook Mozzarella" in done.message
    [(token, lines)] = kroger.sent
    assert token == "tok" and [(l.upc, l.quantity, l.modality) for l in lines] == [
        ("1" * 13, 2, "PICKUP")
    ]


def test_not_sent_when_not_offered_that_way(kroger):
    from app.modules.shop.orders import add_product
    from app.modules.shop.runs import Conflict

    with pytest.raises(Conflict):
        add_product("u1", "loc", "1" * 13, 1, "DELIVERY")
    assert kroger.sent == []


def test_unclear_answers_are_reported_not_retried(kroger):
    from app.modules.shop.kroger_client import KrogerAuthError, KrogerCartUnknown
    from app.modules.shop.orders import add_product

    kroger.outcome = KrogerCartUnknown()
    done = add_product("u1", "loc", "1" * 13, 1, "PICKUP")
    assert done.added == 0 and done.unknown == 1 and len(kroger.sent) == 1

    kroger.outcome = KrogerAuthError()
    with pytest.raises(KrogerAuthError):
        add_product("u1", "loc", "1" * 13, 1, "PICKUP")
    assert kroger.forgot
