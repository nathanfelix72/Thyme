"""Kroger account link, preferred store and shopping preference (mocked HTTP)."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import httpx
import pytest

BASE = "/api/shop/kroger"
ALICE = {"X-User-Id": "alice"}


@pytest.fixture()
def kroger(client, monkeypatch):
    """Configured app whose Kroger HTTP goes to a scripted transport."""
    from app.modules.shared import config
    from app.modules.shop import kroger_client

    monkeypatch.setattr(config, "KROGER_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "KROGER_CLIENT_SECRET", "top-secret")
    monkeypatch.setattr(config, "KROGER_REDIRECT_URI", "http://localhost:5173/profile")
    monkeypatch.setattr(config, "THYME_SECRETS_KEY", "")
    monkeypatch.setattr(kroger_client, "_app_token", None)
    client.calls = []
    client.fail_with = None
    location = {
        "locationId": "01400390",
        "name": "Kroger - Test",
        "address": {
            "addressLine1": "1 Main St",
            "city": "Cincinnati",
            "state": "OH",
            "zipCode": "45202",
        },
    }

    def fake_request(_self, method, url, **kwargs):
        client.calls.append((method, url, kwargs))
        req = httpx.Request(method, url)
        if client.fail_with:
            return httpx.Response(client.fail_with, text="top-secret", request=req)
        if url.endswith("/token"):
            body = {"access_token": "a", "refresh_token": "r", "expires_in": 1800}
        elif url.endswith("/locations"):
            body = {"data": [location, {}]}
        else:
            body = {"data": location}
        return httpx.Response(200, json=body, request=req)

    class FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        request = fake_request

    monkeypatch.setattr(kroger_client.httpx, "Client", FakeClient)
    return client


def _state(client, user: str = "alice") -> str:
    url = client.get(f"{BASE}/auth-url", headers={"X-User-Id": user}).json()["url"]
    qs = parse_qs(urlparse(url).query)
    assert qs["scope"] == ["cart.basic:write"]
    assert qs["redirect_uri"] == ["http://localhost:5173/profile"]
    return qs["state"][0]


def _connect(client, state: str):
    return client.post(
        f"{BASE}/connect", json={"code": "c", "state": state}, headers=ALICE
    )


def test_unconfigured(client, monkeypatch):
    from app.modules.shared import config

    monkeypatch.setattr(config, "KROGER_CLIENT_ID", "")
    assert client.get(f"{BASE}/status").json()["configured"] is False
    assert client.get(f"{BASE}/auth-url").status_code == 501


def test_requires_sign_in(client, monkeypatch):
    from app.modules.shared import config

    monkeypatch.setattr(config, "ALLOW_ANON", False)
    assert client.get(f"{BASE}/status").status_code == 401
    res = client.post(f"{BASE}/connect", json={"code": "c", "state": "s"})
    assert res.status_code == 401


def test_connect_then_disconnect_keeps_store(kroger):
    from app.modules.settings.store import get_store

    res = _connect(kroger, _state(kroger))
    assert res.json()["connected"] is True
    assert "refresh" not in res.text
    assert get_store().get("alice").kroger_refresh_token == "r"
    assert "kroger_refresh" not in kroger.get("/api/settings", headers=ALICE).text

    kroger.put(f"{BASE}/store", json={"location_id": "01400390"}, headers=ALICE)
    body = kroger.delete(BASE, headers=ALICE).json()
    assert body["connected"] is False
    assert body["store"]["location_id"] == "01400390"
    assert get_store().get("alice").kroger_refresh_token is None


def test_connect_rejects_other_users_state(kroger):
    assert _connect(kroger, _state(kroger, "mallory")).status_code == 400
    assert not kroger.calls


@pytest.mark.parametrize("state", ["junk", "é"])
def test_connect_rejects_bad_state(kroger, state):
    assert _connect(kroger, state).status_code == 400


def test_connect_rejects_google_and_expired_state(kroger, monkeypatch):
    from app.modules.calendar.oauth_state import encode_oauth_state
    from app.modules.shop import kroger_router

    assert _connect(kroger, encode_oauth_state("alice")).status_code == 400
    monkeypatch.setattr(kroger_router, "_STATE_TTL_SECONDS", -10)
    assert _connect(kroger, _state(kroger)).status_code == 400


def test_upstream_error_is_not_leaked(kroger):
    state = _state(kroger)
    kroger.fail_with = 400
    res = _connect(kroger, state)
    assert res.status_code == 502
    assert "top-secret" not in res.text


def test_store_search_caches_app_token(kroger):
    for _ in range(2):
        stores = kroger.get(f"{BASE}/stores", params={"zip": "45202"}).json()["stores"]
    assert stores == [
        {
            "location_id": "01400390",
            "name": "Kroger - Test",
            "address": "1 Main St, Cincinnati, OH 45202",
        }
    ]
    assert sum(url.endswith("/token") for _, url, _ in kroger.calls) == 1
    # Without this scope Kroger answers product searches with 403.
    assert kroger.calls[0][2]["data"]["scope"] == "product.compact"
    assert kroger.calls[1][2]["params"]["filter.zipCode.near"] == "45202"


def test_input_validation(kroger):
    assert kroger.get(f"{BASE}/stores", params={"zip": "4520"}).status_code == 422
    res = kroger.put(f"{BASE}/store", json={"location_id": "../products"})
    assert res.status_code == 422


def test_store_is_per_user(kroger):
    kroger.put(f"{BASE}/store", json={"location_id": "01400390"}, headers=ALICE)
    other = kroger.get(f"{BASE}/status", headers={"X-User-Id": "bob"}).json()
    assert other["store"] is None


def test_preference_roundtrip_preserves_store(kroger):
    kroger.put(f"{BASE}/store", json={"location_id": "01400390"})
    assert kroger.get("/api/settings").json()["shopping_preference"] == "cheapest"
    for value in ("best_deal", "name_brand", "store_brand"):
        kroger.put("/api/settings", json={"shopping_preference": value})
        assert kroger.get("/api/settings").json()["shopping_preference"] == value
    bad = kroger.put("/api/settings", json={"shopping_preference": "x"})
    assert bad.status_code == 422
    assert kroger.get(f"{BASE}/status").json()["store"]["location_id"] == "01400390"
