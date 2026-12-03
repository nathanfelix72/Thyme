"""Reading offers from the weekly ad's banners (tiles and model faked)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

BABY_FP = (
    "Offer valid 12/2-12/8. Includes baby diapers, wipes, training pants, food and "
    "snacks. Participating item selection may vary by store. Discount applied at "
    "checkout with card. Items must be purchased in the same transaction."
)


def _read(**extra):
    from app.modules.shop.flyer_offers import _Read

    base = dict(headline="SAVE $15 AN EXTRA When you spend $60", kind="spend_save",
                spend=60.0, save=15.0, applies_to="select baby items", fine_print=BABY_FP)
    return _Read(**{**base, **extra})


def _ad(**extra):
    from app.modules.shop.schemas import FlyerLayout, SaleItem, WeeklyAd

    end = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    items = [
        SaleItem(id=1, name="Pampers", has_details=True, fine_print=BABY_FP),
        SaleItem(id=2, name="Gerber", has_details=True, fine_print=BABY_FP),
        SaleItem(id=3, name="Bananas", has_details=True, fine_print=""),
    ]
    layout = FlyerLayout(path="flyers/abc-123/", width=1024.0, height=512.0,
                         resolutions=[2.0, 1.0])
    return WeeklyAd(flyer_id=7, merchant="Smith's", valid_from="", valid_to=end,
                    items=items, layout=layout, **extra)


def test_link_keeps_money_offers_that_match_items():
    from app.modules.shop.flyer_offers import link

    reads = [
        _read(),
        _read(headline="SAVE $15 AN EXTRA When you spend $60!"),  # read twice
        _read(headline="Earn 4x points", kind="points", spend=None, save=None),
        _read(headline="$100 welcome bonus", fine_print="Valid for new cardholders."),
    ]
    offers = link(reads, _ad().items)
    assert len(offers) == 1
    assert offers[0].item_ids == [1, 2]
    assert (offers[0].spend, offers[0].save) == (60.0, 15.0)


def test_masked_strip_places_tiles_from_the_bottom_and_covers_items(monkeypatch):
    from PIL import Image

    from app.modules.shop import flyer_offers

    urls = []

    def tile(url, _client):
        urls.append(url)
        # Bottom row red, top row blue.
        row = int(url.rsplit("_", 1)[1].split(".")[0])
        return Image.new("RGB", (256, 256), (255, 0, 0) if row == 0 else (0, 0, 255))

    monkeypatch.setattr(flyer_offers, "_fetch_tile", tile)
    layout = _ad().layout
    strip, scale = flyer_offers.masked_strip(layout, [(0.0, 0.0, 100.0, 100.0)])
    # Zoom 0 (2 units per pixel) is nearest 2.3: 512x256 pixels, 2x1 tiles.
    assert scale == 2.0 and strip.size == (512, 256)
    assert sorted(urls) == [
        "https://f.wishabi.net/flyers/abc-123/0_0_0.jpg",
        "https://f.wishabi.net/flyers/abc-123/0_1_0.jpg",
    ]
    assert strip.getpixel((10, 10)) == flyer_offers._COVER  # the item box
    assert strip.getpixel((300, 200)) == (255, 0, 0)


@pytest.fixture()
def reader(tmp_data, monkeypatch):
    from PIL import Image

    from app.modules.shop import flyer_offers

    class State:
        calls = 0
        fail = False
        can_read = True

    state = State()

    def read_slice(_user, _piece):
        state.calls += 1
        if state.fail:
            raise RuntimeError("model down")
        return [_read()]

    monkeypatch.setattr(flyer_offers, "_memory", {})
    monkeypatch.setattr(flyer_offers, "_spawn", lambda target: target())
    monkeypatch.setattr(flyer_offers, "_item_boxes", lambda _id: [])
    monkeypatch.setattr(flyer_offers, "_fetch_tile",
                        lambda _u, _c: Image.new("RGB", (256, 256), "white"))
    monkeypatch.setattr(flyer_offers, "_read_slice", read_slice)
    monkeypatch.setattr(flyer_offers, "_can_read_images", lambda _u: state.can_read)
    return state


def test_offers_are_read_once_and_saved(reader, tmp_data, monkeypatch):
    from app.modules.shop import flyer_offers

    ad = _ad()
    flyer_offers.offers_for("u1", ad)  # starts (inline here)
    offers, loading = flyer_offers.offers_for("u1", ad)
    assert not loading and [o.item_ids for o in offers] == [[1, 2]]
    calls = reader.calls
    assert (tmp_data / "flipp" / "offers" / "7.json").exists()

    # Another user, or a restart, reuses the saved reading.
    flyer_offers.offers_for("u2", ad)
    monkeypatch.setattr(flyer_offers, "_memory", {})
    offers, _ = flyer_offers.offers_for("u2", ad)
    assert reader.calls == calls and len(offers) == 1


def test_failures_wait_and_no_claude_means_no_offers(reader):
    from app.modules.shop import flyer_offers

    reader.fail = True
    ad = _ad()
    flyer_offers.offers_for("u1", ad)
    assert flyer_offers.offers_for("u1", ad) == ([], False)
    calls = reader.calls
    flyer_offers.offers_for("u1", ad)
    assert reader.calls == calls  # not again straight away

    reader.fail = False
    flyer_offers._memory[7].last_attempt -= flyer_offers._RETRY_SECONDS + 1
    flyer_offers.offers_for("u1", ad)
    assert len(flyer_offers.offers_for("u1", ad)[0]) == 1

    flyer_offers._memory.clear()
    reader.can_read = False
    other = _ad()
    other.flyer_id = 8
    assert flyer_offers.offers_for("u3", other) == ([], False)


def test_nothing_happens_while_details_load_or_without_a_layout(reader):
    from app.modules.shop import flyer_offers

    assert flyer_offers.offers_for("u1", _ad(loading=True)) == ([], False)
    assert flyer_offers.offers_for("u1", _ad().model_copy(update={"layout": None})) == ([], False)
    assert reader.calls == 0


def test_layout_is_not_sent_to_the_browser():
    assert "layout" not in _ad().model_dump()
