"""Product search, token refresh and cart add (mocked HTTP)."""

from __future__ import annotations

import threading
import time

import httpx
import pytest

from app.modules.shop import kroger_account, kroger_client
from app.modules.shop.schemas import CartItem

UPC = "0001111050315"


def raw_product(**offer):
    base = {
        "size": "1 pt",
        "price": {"regular": 3.39, "promo": 0},
        "inventory": {"stockLevel": "LOW"},
        "fulfillment": {"curbside": True, "delivery": False},
    }
    return {
        "upc": UPC,
        "description": "Kroger® Heavy Whipping Cream Pint",
        "brand": "Kroger",
        "items": [{**base, **offer}],
        "images": [
            {"perspective": "back", "sizes": [{"size": "medium", "url": "https://x/b"}]},
            {"perspective": "front", "sizes": [{"size": "medium", "url": "https://x/f"}]},
        ],
    }


@pytest.fixture()
def http(tmp_data, monkeypatch):
    """Kroger HTTP answered by `http.reply`; requests recorded in `http.calls`."""
    from app.modules.shared import config

    class Http:
        calls: list = []
        reply = None

    Http.calls = []
    monkeypatch.setattr(config, "KROGER_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "KROGER_CLIENT_SECRET", "secret")
    monkeypatch.setattr(config, "THYME_SECRETS_KEY", "")
    monkeypatch.setattr(
        kroger_client, "_app_token", ("cid", "app", time.monotonic() + 999)
    )
    monkeypatch.setattr(kroger_account, "_cache", {})

    class FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def request(self, method, url, **kw):
            Http.calls.append((method, url, kw))
            result = Http.reply(method, url, kw)
            if isinstance(result, Exception):
                raise result
            status, body = result
            return httpx.Response(status, json=body)

    monkeypatch.setattr(kroger_client.httpx, "Client", FakeClient)
    return Http


def connect(refresh="r0", user="alice"):
    from app.modules.settings.store import get_store

    settings = get_store().get(user)
    settings.kroger_refresh_token = refresh
    get_store().save(settings)


def saved_refresh(user="alice"):
    from app.modules.settings.store import get_store

    return get_store().get(user).kroger_refresh_token


# --- products ---


def test_search_parses_product_and_passes_store(http):
    http.reply = lambda *_: (200, {"data": [raw_product(), {"upc": "bad"}, None]})
    [product] = kroger_client.search_products("heavy cream!", "01400513")
    assert product.upc == UPC
    assert product.name == "Kroger® Heavy Whipping Cream Pint"
    assert (product.price, product.in_stock) == (3.39, True)
    assert (product.pickup, product.delivery) == (True, False)
    assert product.image_url == "https://x/f"
    params = http.calls[0][2]["params"]
    assert params["filter.term"] == "heavy cream"
    assert params["filter.locationId"] == "01400513"


@pytest.mark.parametrize(
    ("offer", "field", "expected"),
    [
        ({"price": {"regular": 4, "promo": 2.5}}, "price", 2.5),
        ({"price": None}, "price", None),
        ({"price": {"regular": 0}}, "price", None),
        ({"inventory": {"stockLevel": "TEMPORARILY_OUT_OF_STOCK"}}, "in_stock", False),
        ({"inventory": None}, "in_stock", None),
        ({"fulfillment": None}, "pickup", False),
    ],
)
def test_product_fields(http, offer, field, expected):
    http.reply = lambda *_: (200, {"data": raw_product(**offer)})
    assert getattr(kroger_client.get_product(UPC, "1"), field) == expected


def test_search_limits_term(http):
    http.reply = lambda *_: (200, {"data": []})
    assert kroger_client.search_products("one two three " * 5, "1") == []
    assert len(http.calls[0][2]["params"]["filter.term"].split()) == 8
    with pytest.raises(kroger_client.KrogerError):
        kroger_client.search_products("a!", "1")


def test_bad_upc_never_reaches_kroger(http):
    with pytest.raises(kroger_client.KrogerError):
        kroger_client.get_product("../cart/add", "1")
    assert not http.calls


# --- user token ---


def test_refresh_saves_rotated_token_and_caches(http):
    connect()
    http.reply = lambda *_: (
        200,
        {"access_token": "a1", "refresh_token": "r1", "expires_in": 1800},
    )
    assert kroger_account.user_access_token("alice") == "a1"
    assert kroger_account.user_access_token("alice") == "a1"
    assert saved_refresh() == "r1"
    assert len(http.calls) == 1


def test_expired_access_token_uses_rotated_refresh(http):
    connect()
    n = iter(range(1, 9))

    def reply(*_):
        i = next(n)
        body = {"access_token": f"a{i}", "refresh_token": f"r{i}", "expires_in": 0}
        return 200, body

    http.reply = reply
    kroger_account.user_access_token("alice")
    assert kroger_account.user_access_token("alice") == "a2"
    assert http.calls[1][2]["data"]["refresh_token"] == "r1"
    assert saved_refresh() == "r2"


def test_simultaneous_requests_refresh_once(http):
    connect()

    def reply(*_):
        time.sleep(0.05)
        return 200, {"access_token": "a", "refresh_token": "r1", "expires_in": 1800}

    http.reply = reply
    got = []
    threads = [
        threading.Thread(
            target=lambda: got.append(kroger_account.user_access_token("alice"))
        )
        for _ in range(5)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == ["a"] * 5
    assert len(http.calls) == 1


def test_refresh_keeps_settings_saved_meanwhile(http):
    from app.modules.settings.store import get_store

    connect()

    def reply(*_):
        settings = get_store().get("alice")
        settings.display_name = "New"
        get_store().save(settings)
        return 200, {"access_token": "a", "refresh_token": "r1", "expires_in": 1800}

    http.reply = reply
    kroger_account.user_access_token("alice")
    assert get_store().get("alice").display_name == "New"


def test_disconnect_during_refresh_stays_disconnected(http):
    connect()

    def reply(*_):
        connect(None)
        return 200, {"access_token": "a", "refresh_token": "r1", "expires_in": 1800}

    http.reply = reply
    with pytest.raises(kroger_client.KrogerAuthError):
        kroger_account.user_access_token("alice")
    assert saved_refresh() is None


def test_disconnect_invalidates_cached_token(http):
    connect()
    http.reply = lambda *_: (200, {"access_token": "a", "expires_in": 1800})
    kroger_account.user_access_token("alice")
    connect(None)
    with pytest.raises(kroger_client.KrogerAuthError):
        kroger_account.user_access_token("alice")


def test_rejected_refresh_asks_to_reconnect(http):
    connect()
    http.reply = lambda *_: (400, {"error": "invalid_grant"})
    with pytest.raises(kroger_client.KrogerAuthError):
        kroger_account.user_access_token("alice")


def test_kroger_outage_is_not_a_reconnect(http):
    connect()
    http.reply = lambda *_: (503, {})
    with pytest.raises(kroger_client.KrogerError) as err:
        kroger_account.user_access_token("alice")
    assert not isinstance(err.value, kroger_client.KrogerAuthError)
    assert saved_refresh() == "r0"


# --- cart ---


def test_cart_add_body(http):
    http.reply = lambda *_: (204, None)
    kroger_client.add_to_cart("tok", [CartItem(upc=UPC, quantity=2)])
    method, url, kw = http.calls[0]
    assert (method, url) == ("PUT", "https://api.kroger.com/v1/cart/add")
    assert kw["json"] == {"items": [{"upc": UPC, "quantity": 2, "modality": "PICKUP"}]}
    assert kw["headers"]["Authorization"] == "Bearer tok"


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (httpx.ReadTimeout("t"), kroger_client.KrogerCartUnknown),
        ((502, {}), kroger_client.KrogerCartUnknown),
        ((401, {}), kroger_client.KrogerAuthError),
        ((400, {}), kroger_client.KrogerError),
        (httpx.ConnectError("c"), kroger_client.KrogerError),
    ],
)
def test_cart_failures_are_classified_and_never_retried(http, reply, error):
    http.reply = lambda *_: reply
    with pytest.raises(kroger_client.KrogerError) as err:
        kroger_client.add_to_cart("tok", [CartItem(upc=UPC, quantity=1)])
    assert type(err.value) is error
    assert len(http.calls) == 1


def test_empty_cart_request_is_not_sent(http):
    with pytest.raises(kroger_client.KrogerError):
        kroger_client.add_to_cart("tok", [])
    assert not http.calls


@pytest.mark.parametrize("bad", [{"upc": "123"}, {"quantity": 0}, {"quantity": 100}])
def test_cart_item_validation(bad):
    with pytest.raises(ValueError):
        CartItem(**{"upc": UPC, "quantity": 1, **bad})
