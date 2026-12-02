"""Weekly ad from Flipp (mocked HTTP)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

ALICE = {"X-User-Id": "alice"}
NOW = datetime.now(timezone.utc)


def _iso(days: float) -> str:
    return (NOW + timedelta(days=days)).isoformat()


def _flyer(fid, merchant="Kroger", name="Weekly Ad", start=-1, end=5):
    return {
        "id": fid,
        "merchant": merchant,
        "name": name,
        "valid_from": _iso(start),
        "valid_to": _iso(end),
    }


ITEMS = [
    {"id": 1, "display_type": 1, "name": "Tyson Chicken", "brand": "Tyson",
     "price": "12.99", "cutout_image_url": "https://f.wishabi.net/a.jpg"},
    {"id": 2, "display_type": 1, "name": "Challenge Butter", "brand": None,
     "price": "", "cutout_image_url": "http://insecure/b.jpg"},
    {"id": 3, "display_type": 5, "name": "BAKERY", "price": ""},
    {"id": 4, "display_type": 1, "name": "  ", "price": "1.00"},
    {"id": 5, "display_type": 1, "name": "DiGiorno Pizza", "price": "10.0"},
]
DETAILS = {
    1: {"current_price": "12.99", "pre_price_text": None,
        "price_text": "With Card", "sale_story": None},
    2: {"current_price": None, "sale_story": "BUY 1, GET 1 FREE with card"},
    5: {"current_price": "10.0", "pre_price_text": "2/",
        "price_text": "When you buy 2 With Card", "sale_story": "FINAL COST",
        "description": "Select Varieties, 14-30.3 oz",
        "disclaimer_text": "Quantities less than 2 are up to $6.49 each."},
}


@pytest.fixture()
def flipp(client, monkeypatch):
    from app.modules.shop import flipp as flipp_module

    monkeypatch.setattr(flipp_module, "_memory", {})
    monkeypatch.setattr(flipp_module, "_flyer_locks", {})
    monkeypatch.setattr(flipp_module, "_chosen", {})
    # These tests are about Flipp: the weekly-ad endpoint mustn't start real
    # Kroger product searches in the background.
    from app.modules.shop import kroger_client

    monkeypatch.setattr(kroger_client, "configured", lambda: False)
    client.calls = []
    client.flyers = [_flyer(10)]
    client.fail_with = None
    client.details_fail = False
    # Background detail fetches run inline unless a test holds them.
    client.held = None

    def spawn(target):
        if client.held is None:
            target()
        else:
            client.held.append(target)

    monkeypatch.setattr(flipp_module, "_spawn", spawn)

    class FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def get(self, url, params=None):
            client.calls.append((url, params))
            req = httpx.Request("GET", url)
            if client.fail_with:
                return httpx.Response(client.fail_with, text="secret", request=req)
            if "/flipp/items/" in url:
                item_id = int(url.rsplit("/", 1)[1])
                if client.details_fail or item_id not in DETAILS:
                    return httpx.Response(503, request=req)
                return httpx.Response(200, json={"item": DETAILS[item_id]}, request=req)
            body = ITEMS if url.endswith("/flyer_items") else {"flyers": client.flyers}
            return httpx.Response(200, json=body, request=req)

    monkeypatch.setattr(flipp_module.httpx, "Client", FakeClient)
    return client


def _ad(client):
    """The ad once its details have filled in (the first answer is basic)."""
    client.get("/api/shop/weekly-ad", headers=ALICE)
    return client.get("/api/shop/weekly-ad", headers=ALICE).json()


def _save_store(name="Kroger - Test", address="1 Main St, Cincinnati, OH 45202"):
    from app.modules.settings.store import get_store

    store = get_store()
    settings = store.get("alice")
    settings.kroger_store = {"location_id": "01400390", "name": name, "address": address}
    store.save(settings)


def test_needs_a_store(flipp):
    res = flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert res.status_code == 400
    assert "Kroger Connection" in res.json()["detail"]
    assert flipp.calls == []


def test_weekly_ad_uses_store_zip_and_keeps_products(flipp):
    _save_store()
    res = flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert res.status_code == 200
    data = _ad(flipp)
    assert data["complete"] is True
    assert data["loading"] is False
    assert data["flyer_id"] == 10
    assert data["store"]["name"] == "Kroger - Test"
    assert flipp.calls[0][1]["postal_code"] == "45202"
    names = [i["name"] for i in data["items"]]
    assert names == ["Tyson Chicken", "Challenge Butter", "DiGiorno Pizza"]
    chicken, butter, pizza = data["items"]
    assert chicken["price"] == 12.99
    assert chicken["quantity"] == 1
    assert chicken["deal"] == "With Card"
    assert chicken["image_url"] == "https://f.wishabi.net/a.jpg"
    assert butter["price"] is None
    assert butter["deal"] == "BUY 1, GET 1 FREE with card"
    assert butter["image_url"] is None


def test_multi_buy_is_not_shown_as_a_single_price(flipp):
    _save_store()
    pizza = _ad(flipp)["items"][2]
    assert pizza["ad_price"] == 10.0
    assert pizza["quantity"] == 2
    assert pizza["price"] == 5.0
    assert pizza["deal"] == "When you buy 2 With Card"  # "FINAL COST" dropped
    assert pizza["details"] == "Select Varieties, 14-30.3 oz"
    assert "$6.49" in pizza["fine_print"]


def test_multi_buy_patterns():
    from app.modules.shop.flipp import _parse_item

    item = {"id": 9, "display_type": 1, "name": "Yogurt", "price": "5.0"}
    sale = _parse_item(item, {"current_price": "5", "pre_price_text": "5 for"})
    assert (sale.quantity, sale.price) == (5, 1.0)
    unknown = _parse_item(item, {"current_price": "5", "pre_price_text": "Starting at"})
    assert unknown.price is None
    assert unknown.deal == "Starting at"


def test_without_details_no_price_is_claimed(flipp):
    _save_store()
    flipp.details_fail = True
    pizza = _ad(flipp)["items"][2]
    assert pizza["ad_price"] == 10.0
    assert pizza["price"] is None
    assert pizza["quantity"] is None
    assert pizza["has_details"] is False


def test_items_are_fetched_once_per_flyer(flipp):
    _save_store()
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    item_calls = [c for c in flipp.calls if c[0].endswith("/flyer_items")]
    detail_calls = [c for c in flipp.calls if "/flipp/items/" in c[0]]
    assert len(item_calls) == 1
    assert len(detail_calls) == 3


def test_saved_flyer_survives_a_restart(flipp, monkeypatch):
    from app.modules.shop import flipp as flipp_module

    _save_store()
    _ad(flipp)
    # As after a restart.
    monkeypatch.setattr(flipp_module, "_memory", {})
    monkeypatch.setattr(flipp_module, "_chosen", {})
    flipp.calls.clear()
    res = flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert res.json()["complete"] is True
    assert res.json()["items"][2]["quantity"] == 2
    # Only the flyer list is asked for again, to see which ad is current.
    assert [c[0].rsplit("/", 1)[1] for c in flipp.calls] == ["data"]


def _list_calls(client) -> int:
    return sum(1 for url, _ in client.calls if url.endswith("/data"))


def _age_saved_choice(hours: float) -> None:
    from app.modules.shop import flipp as flipp_module

    for key, (flyer, fetched) in list(flipp_module._chosen.items()):
        flipp_module._chosen[key] = (flyer, fetched - timedelta(hours=hours))


def test_flyer_list_is_asked_for_once_per_few_hours(flipp):
    _save_store()
    for _ in range(3):
        assert flipp.get("/api/shop/weekly-ad", headers=ALICE).status_code == 200
    assert _list_calls(flipp) == 1
    _age_saved_choice(7)
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert _list_calls(flipp) == 2


def test_saved_choice_is_not_used_after_the_ad_ends(flipp):
    from app.modules.shop import flipp as flipp_module

    _save_store()
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    key = next(iter(flipp_module._chosen))
    flyer, fetched = flipp_module._chosen[key]
    flipp_module._chosen[key] = ({**flyer, "valid_to": _iso(-0.01)}, fetched)
    flipp.flyers = [_flyer(11)]  # next week's ad
    assert flipp.get("/api/shop/weekly-ad", headers=ALICE).json()["flyer_id"] == 11
    assert _list_calls(flipp) == 2


def test_saved_choice_is_used_when_flipp_is_down(flipp):
    _save_store()
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    _age_saved_choice(7)
    flipp.fail_with = 503
    res = flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert res.status_code == 200
    assert res.json()["flyer_id"] == 10


def test_no_ad_is_not_saved(flipp):
    _save_store()
    flipp.flyers = []
    assert flipp.get("/api/shop/weekly-ad", headers=ALICE).status_code == 502
    flipp.flyers = [_flyer(10)]
    assert flipp.get("/api/shop/weekly-ad", headers=ALICE).status_code == 200
    assert _list_calls(flipp) == 2


def test_saved_ad_never_calls_flipp(flipp):
    from app.modules.shop import flipp as flipp_module

    _save_store()
    zip_code, name = "45202", "Kroger - Test"
    assert flipp_module.saved_ad(zip_code, name) is None  # nothing loaded yet
    assert flipp.calls == []
    _ad(flipp)
    flipp.calls.clear()
    ad = flipp_module.saved_ad(zip_code, name)
    assert ad is not None and ad.flyer_id == 10 and ad.complete
    assert [i.name for i in ad.items] == ["Tyson Chicken", "Challenge Butter", "DiGiorno Pizza"]
    assert flipp.calls == []


def test_saved_ad_needs_every_items_details(flipp):
    from app.modules.shop import flipp as flipp_module

    _save_store()
    flipp.details_fail = True
    _ad(flipp)
    assert flipp_module.saved_ad("45202", "Kroger - Test") is None


def test_incomplete_flyer_is_not_saved(flipp, tmp_data):
    _save_store()
    flipp.details_fail = True
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert not list((tmp_data / "flipp").glob("*.json"))


def test_picks_the_current_ad_of_the_stores_chain(flipp):
    _save_store(name="Ralphs - Downtown")
    flipp.flyers = [
        _flyer(1, start=-8, end=-1),  # last week
        _flyer(2),  # Kroger this week
        _flyer(3, merchant="Ralphs", start=-2),
        _flyer(4, merchant="Ralphs", start=-0.5),  # newer, overlapping
        _flyer(5, merchant="Ralphs", name="Home & Apparel"),
    ]
    assert flipp.get("/api/shop/weekly-ad", headers=ALICE).json()["flyer_id"] == 4


def test_falls_back_to_kroger(flipp):
    _save_store(name="Fresh Market Place")
    flipp.flyers = [_flyer(7, merchant="Walmart"), _flyer(8)]
    assert flipp.get("/api/shop/weekly-ad", headers=ALICE).json()["flyer_id"] == 8


def test_no_weekly_ad(flipp):
    _save_store()
    flipp.flyers = [_flyer(7, merchant="Walmart")]
    res = flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert res.status_code == 502
    assert "No weekly ad" in res.json()["detail"]


def test_flipp_error_is_not_leaked(flipp):
    _save_store()
    flipp.fail_with = 500
    res = flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert res.status_code == 502
    assert "secret" not in res.text


def test_zip_from_address():
    from app.modules.shop.flipp import zip_from_address

    assert zip_from_address("1 Main St, Cincinnati, OH 45202") == "45202"
    assert zip_from_address("12345 Long Rd, Dayton, OH 45402") == "45402"
    assert zip_from_address("") is None


def test_first_load_returns_basic_items_right_away(flipp):
    _save_store()
    flipp.held = []
    data = flipp.get("/api/shop/weekly-ad", headers=ALICE).json()
    assert data["complete"] is False
    assert data["loading"] is True
    assert [i["name"] for i in data["items"]] == [
        "Tyson Chicken", "Challenge Butter", "DiGiorno Pizza"
    ]
    assert all(i["price"] is None and not i["has_details"] for i in data["items"])
    assert not [c for c in flipp.calls if "/flipp/items/" in c[0]]
    assert len(flipp.held) == 1


def test_details_fill_in_on_a_later_request(flipp):
    _save_store()
    flipp.held = []
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    # A second request while the fill is running starts no second fill.
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert len(flipp.held) == 1
    flipp.held[0]()
    data = flipp.get("/api/shop/weekly-ad", headers=ALICE).json()
    assert (data["complete"], data["loading"]) == (True, False)
    assert data["items"][2]["quantity"] == 2


def test_failed_details_retry_after_wait(flipp, tmp_data):
    from app.modules.shop import flipp as flipp_module

    _save_store()
    flipp.details_fail = True
    data = _ad(flipp)
    assert (data["complete"], data["loading"]) == (False, False)
    assert not (tmp_data / "flipp").exists()

    def detail_calls():
        return len([c for c in flipp.calls if "/flipp/items/" in c[0]])

    before = detail_calls()
    flipp.get("/api/shop/weekly-ad", headers=ALICE)
    assert detail_calls() == before  # too soon to try again

    flipp.details_fail = False
    state = flipp_module._memory[10]
    state.last_attempt -= flipp_module._RETRY_SECONDS + 1
    data = _ad(flipp)
    assert detail_calls() > before
    assert data["complete"] is True
