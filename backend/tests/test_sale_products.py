"""Choosing Kroger products for weekly-ad deals (Kroger faked)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest


def _item(id_=1, name="X", **extra):
    from app.modules.shop.schemas import SaleItem

    return SaleItem(id=id_, name=name, has_details=True, **extra)


def _product(name, upc="0000000000001", **extra):
    from app.modules.shop.schemas import KrogerProduct

    return KrogerProduct(upc=upc, name=name, **extra)


def test_sizes_and_fit():
    from app.modules.shop.sale_products import size_fits, sizes

    assert sizes("19-32 oz") == [("oz", 19.0, 32.0)]
    assert sizes("Half Gallon") == [("oz", 64.0, 64.0)]
    assert sizes("8 ct / 30.4 ounce") == [("ct", 8.0, 8.0), ("oz", 30.4, 30.4)]
    want = sizes("14.4-16 fl oz")
    assert size_fits(want, "16 oz")  # fl oz and oz are treated alike
    assert size_fits(want, "1 pt")
    assert not size_fits(want, "28 oz")
    assert size_fits(sizes("3 ct"), "20 oz")  # can't compare: allowed
    assert size_fits(sizes("16 oz"), "1 lb")


def test_brand_ignores_apostrophes_and_uses_the_term():
    from app.modules.shop.sale_products import brand_fits

    milk = _item(brand="Smiths")
    assert brand_fits(milk, "smiths milk", _product("Milk", brand="Smith's™"))
    # The tile's brand is the first product's; the term names the other.
    tile = _item(name="Arrowhead Spring Water", brand="Arrowhead")
    assert brand_fits(tile, "dave s killer bread", _product("Bread", brand="Dave's Killer Bread"))
    assert not brand_fits(tile, "dave s killer bread", _product("Bread", brand="Wonder"))
    assert brand_fits(_item(brand=""), "white onions", _product("Onions", brand="Anything"))


def test_choose_ranks_by_name_then_ad_price_and_drops_misfits():
    from app.modules.shop.sale_products import choose

    item = _item(
        name="Private Selection Colossal Blueberries", brand="Private Selection",
        details="9.8 oz", price=3.99,
    )
    found = [
        _product("Private Selection Blueberry Feta Chopped Salad", upc="1" * 13,
                 brand="Private Selection", size="9.9 oz", price=3.99, regular_price=4.99),
        _product("Private Selection Fresh Colossal Blueberries", upc="2" * 13,
                 brand="Private Selection", size="9.8 oz", price=6.99, regular_price=6.99),
        _product("Private Selection Frozen Blueberries", upc="3" * 13,
                 brand="Private Selection", size="40 oz", price=9.99),
        _product("Private Selection Colossal Blueberries Out", upc="4" * 13,
                 brand="Private Selection", size="9.8 oz", in_stock=False),
        _product("Driscoll's Colossal Blueberries", upc="5" * 13,
                 brand="Driscoll's", size="9.8 oz"),
    ]
    chosen = choose(item, "private selection blueberries", found)
    assert [p.upc for p in chosen] == ["2" * 13, "1" * 13]


def test_choose_uses_the_details_size_for_brand_tiles():
    from app.modules.shop.sale_products import choose

    item = _item(name="Kroger or Private Selection Bacon", brand="Kroger | Private Selection",
                 details="12-16 oz")
    found = [
        _product("Kroger Fully Cooked Bacon", upc="1" * 13, brand="Kroger", size="2.1 oz"),
        _product("Kroger Thick Cut Bacon", upc="2" * 13, brand="Kroger", size="16 oz"),
    ]
    assert [p.upc for p in choose(item, "kroger bacon", found)] == ["2" * 13]


def test_find_falls_back_to_the_ad_words(monkeypatch):
    from app.modules.shop import kroger_client, sale_products

    terms = []

    def search(term, _loc, limit=10):
        terms.append(term)
        if term == "sharing size candy":
            return [_product("M&M'S Milk Chocolate Sharing Size", brand="M&M's", size="10 oz")]
        return []

    monkeypatch.setattr(kroger_client, "search_products", search)
    item = _item(name="M&M's Sharing Size Candy", brand="M&Ms", details="7.4-10.5 oz")
    found = sale_products.find(item, "m ms candy", "01400390")
    assert terms == ["m ms candy", "sharing size candy"]
    assert [p.name for p in found] == ["M&M'S Milk Chocolate Sharing Size"]


@pytest.fixture()
def kroger(tmp_data, monkeypatch):
    from app.modules.shop import kroger_client, sale_products

    class State:
        searches: list[str] = []
        fail = False

    state = State()

    def search(term, _loc, limit=10):
        state.searches.append(term)
        if state.fail:
            raise kroger_client.KrogerError("Kroger is down")
        return [_product(f"Kroger {term}", brand="Kroger", price=2.0, regular_price=3.0)]

    monkeypatch.setattr(sale_products, "_memory", {})
    monkeypatch.setattr(sale_products, "_spawn", lambda target: target())
    monkeypatch.setattr(kroger_client, "configured", lambda: True)
    monkeypatch.setattr(kroger_client, "search_products", search)
    return state


def _ad_and_matches(term="kroger ground beef"):
    from app.modules.shop.schemas import SaleMatch, WeeklyAd

    end = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    beef = _item(1, "Kroger Ground Beef", brand="Kroger")
    ad = WeeklyAd(flyer_id=10, merchant="Kroger", valid_from="", valid_to=end, items=[beef])
    matches = [
        SaleMatch(item=beef, status="matched", ingredients=["ground beef"], search_term=term),
        SaleMatch(item=_item(2, "Paper Towels"), status="unmatched"),
    ]
    return ad, matches


def test_products_are_looked_up_once_and_saved(kroger, tmp_data, monkeypatch):
    from app.modules.shop import sale_products

    ad, matches = _ad_and_matches()
    sale_products.products_for("01400390", ad, matches)  # starts (inline here)
    found, loading = sale_products.products_for("01400390", ad, matches)
    assert not loading
    assert [p.name for p in found[1]] == ["Kroger kroger ground beef"]
    assert 2 not in found
    assert kroger.searches == ["kroger ground beef"]
    assert list((tmp_data / "flipp" / "products").glob("10-01400390.json"))

    # A restart reads the saved copy; a changed term is looked up again.
    monkeypatch.setattr(sale_products, "_memory", {})
    sale_products.products_for("01400390", ad, matches)
    assert kroger.searches == ["kroger ground beef"]
    ad, matches = _ad_and_matches("ground beef")
    sale_products.products_for("01400390", ad, matches)
    assert kroger.searches == ["kroger ground beef", "ground beef"]


def test_failed_lookups_wait_before_retrying(kroger):
    from app.modules.shop import sale_products

    ad, matches = _ad_and_matches()
    kroger.fail = True
    sale_products.products_for("01400390", ad, matches)
    found, _ = sale_products.products_for("01400390", ad, matches)
    assert found == {}
    assert len(kroger.searches) == 1  # not again straight away

    kroger.fail = False
    next(iter(sale_products._memory.values())).last_attempt -= sale_products._RETRY_SECONDS + 1
    sale_products.products_for("01400390", ad, matches)
    found, _ = sale_products.products_for("01400390", ad, matches)
    assert 1 in found


def test_no_kroger_credentials_means_no_products(tmp_data, monkeypatch):
    from app.modules.shop import kroger_client, sale_products

    monkeypatch.setattr(kroger_client, "configured", lambda: False)
    ad, matches = _ad_and_matches()
    assert sale_products.products_for("01400390", ad, matches) == ({}, False)


def test_ad_terms_come_from_the_tiles_first_product():
    from app.modules.shop.sale_products import ad_term

    assert ad_term(_item(name="Coca-Cola, Pepsi or 7UP")) == "coca cola"
    assert ad_term(_item(name="Kroger 80% Lean Ground Beef")) == "kroger lean ground beef"
    assert ad_term(_item(name="Bud, Miller or Coors 30-Pack, 12 oz")) == "bud"
    assert ad_term(_item(name="La Costeña Chipotles Peppers")) == "la costena chipotles peppers"
    assert ad_term(_item(name="M&M's Sharing Size Candy")) == "m ms sharing size"


def test_every_ad_item_gets_products_and_terms_are_kept_apart(kroger):
    from app.modules.shop import sale_products

    ad, matches = _ad_and_matches("ground beef")  # the AI's term
    sale_products.products_for_ad("01400390", ad)
    found, _ = sale_products.products_for_ad("01400390", ad)
    assert [p.name for p in found[1]] == ["Kroger kroger ground beef"]
    # The recipes page uses the AI's term: looked up and kept separately.
    sale_products.products_for("01400390", ad, matches)
    found, _ = sale_products.products_for("01400390", ad, matches)
    assert [p.name for p in found[1]] == ["Kroger ground beef"]
    sale_products.products_for_ad("01400390", ad)
    assert kroger.searches == ["kroger ground beef", "ground beef"]


def test_shop_terms_cover_every_product_the_tile_names():
    from app.modules.shop.sale_products import shop_terms

    assert shop_terms(_item(name="Coca-Cola, Pepsi or 7UP", brand="Coca-Cola | Pepsi | 7UP")) == [
        ("coca cola", None), ("pepsi", None), ("7up", None),
    ]
    assert shop_terms(_item(
        name="Kroger Brown or Powdered Sugar", brand="Kroger",
        details="2 lb or Flour, 5 lb; Select Varieties",
    )) == [
        ("kroger brown sugar", "kroger brown"),
        ("kroger powdered sugar", None),
        ("kroger flour", "flour"),
    ]
    assert shop_terms(_item(
        name="Doritos", brand="Doritos",
        details="9-10.75 oz or Cheetos, 8-9 oz or Lay's Potato Chips, 7.75 oz",
    )) == [
        ("doritos", None),
        ("doritos cheetos", "cheetos"),
        ("doritos lays potato chips", "lays potato chips"),
    ]
    assert shop_terms(_item(name="Heineken", brand="Heineken",
                            details="12-Pack, 12 fl oz Bottles or Cans")) == [("heineken", None)]


def test_shop_choices_fit_the_deal_take_turns_and_use_backups(monkeypatch):
    from app.modules.shop import kroger_client, sale_products

    catalog = {
        "tillamook cheese": [
            _product("Tillamook Sharp Cheddar", upc="1" * 13, brand="Tillamook", size="8 oz"),
            _product("Tillamook Mozzarella", upc="2" * 13, brand="Tillamook", size="8 oz"),
            _product("Tillamook Cheddar Block", upc="3" * 13, brand="Tillamook", size="32 oz"),
            _product("Tillamook Swiss Out", upc="4" * 13, brand="Tillamook", size="8 oz",
                     in_stock=False),
        ],
        "doritos": [_product(f"Doritos {n}", upc=f"{n}" * 13, brand="Doritos", size="9.25 oz")
                    for n in range(5, 8)],
        "cheetos": [_product("Cheetos Puffs", upc="8" * 13, brand="Cheetos", size="8.5 oz")],
    }
    searched = []

    def search(term, _loc, limit=10):
        searched.append(term)
        return catalog.get(term, [])

    monkeypatch.setattr(kroger_client, "search_products", search)
    cheese = _item(name="Tillamook Cheese", brand="Tillamook", details="Select Varieties, 8 oz")
    assert [p.upc for p in sale_products.shop_choices(cheese, "x")] == ["1" * 13, "2" * 13]

    chips = _item(name="Doritos", brand="Doritos", details="9-10.75 oz or Cheetos, 8-9 oz")
    picked = sale_products.shop_choices(chips, "x")
    assert [p.name for p in picked][:2] == ["Doritos 5", "Cheetos Puffs"]  # turns
    assert "doritos cheetos" in searched and "cheetos" in searched  # the backup

    # The shopper's own search: whatever is in stock.
    assert [p.upc for p in sale_products.shop_choices(cheese, "x", "tillamook cheese")] == [
        "1" * 13, "2" * 13, "3" * 13,
    ]
    # Nothing fits: show what Kroger found, so there is still a choice.
    odd = _item(name="Tillamook Cheese", brand="Tillamook", details="Select Varieties, 5 lb")
    assert len(sale_products.shop_choices(odd, "x")) == 3
