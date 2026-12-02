"""Telling the order agent what's on sale for each ingredient (ad faked)."""

from __future__ import annotations

from types import SimpleNamespace


def _setup(monkeypatch, fail=False):
    from app.modules.shop import flipp, sale_hints, sale_match, sale_products
    from app.modules.shop.schemas import KrogerProduct, SaleItem, SaleMatch, WeeklyAd

    cheese = SaleItem(id=1, name="Tillamook Cheese", has_details=True, price=2.99,
                      deal="with card")
    ad = WeeklyAd(flyer_id=7, merchant="Smith's", valid_from="", valid_to="", items=[cheese])
    match = SaleMatch(item=cheese, status="matched", ingredients=["shredded cheddar cheese"],
                      search_term="tillamook cheese")
    product = KrogerProduct(upc="1" * 13, name="Tillamook Sharp Cheddar Shreds", size="8 oz")

    settings = SimpleNamespace(kroger_store={
        "location_id": "loc", "name": "Smith's", "address": "1 Main St, Salt Lake City, UT 84101",
    })
    monkeypatch.setattr(sale_hints, "get_store",
                        lambda: SimpleNamespace(get=lambda _uid: settings))

    def weekly_ad(_zip, _name):
        if fail:
            raise flipp.FlippError("down")
        return ad

    monkeypatch.setattr(flipp, "weekly_ad", weekly_ad)
    monkeypatch.setattr(sale_match, "sale_matches",
                        lambda _uid, _ad: SimpleNamespace(matches=[match]))
    monkeypatch.setattr(sale_products, "products_for",
                        lambda _loc, _ad, _m: ({1: [product]}, False))


def test_sale_ingredients_get_a_note(monkeypatch):
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import sale_hints

    _setup(monkeypatch)
    hints = sale_hints.for_order("u1", [
        Ingredient(name="flour"),
        Ingredient(name="cheddar cheese, shredded"),
    ])
    assert list(hints) == [1]
    note = hints[1].note
    assert 'Search "tillamook cheese"' in note
    assert "Tillamook Sharp Cheddar Shreds (8 oz)" in note
    assert "$2.99" in note
    assert hints[1].deals[0]["upcs"] == ["1" * 13]


def test_no_ad_means_no_notes(monkeypatch):
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import sale_hints

    _setup(monkeypatch, fail=True)
    assert sale_hints.for_order("u1", [Ingredient(name="cheddar cheese")]) == {}


def test_the_note_reaches_the_agent_request():
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import agent

    sent = {}

    class Graph:
        def invoke(self, state, _config):
            sent["text"] = state["messages"][0].content

    original = agent._result
    agent._result = lambda _g, _t: {}
    try:
        agent.start(Graph(), "t", Ingredient(name="cheddar"), sale="On sale this week: X")
    finally:
        agent._result = original
    assert sent["text"].endswith("On sale this week: X")


def test_sale_label_marks_deal_products_only():
    from app.modules.shop.sale_hints import sale_label
    from app.modules.shop.schemas import KrogerProduct, SaleItem

    cheese = SaleItem(id=2, name="Kroger Cheese", brand="Kroger", has_details=True,
                      price=2.99, deal="with card", details="Select Varieties, 12-16 oz")
    steaks = SaleItem(id=3, name="Boneless Beef Petite Sirloin Steaks", has_details=True,
                      price=6.99, deal="lb with card")
    deals = [
        {"item": cheese.model_dump(), "search_term": "kroger cheese", "upcs": ["9" * 13]},
        {"item": steaks.model_dump(), "search_term": "beef sirloin roast", "upcs": ["8" * 13]},
    ]

    def product(name, upc="0" * 13, **extra):
        return KrogerProduct(upc=upc, name=name, **extra)

    # Not one of the listed products, but the deal's brand, size and words.
    jack = product("Kroger Shredded Monterey Jack Cheese", brand="Kroger", size="16 oz")
    assert sale_label(jack, deals) == "On sale: Kroger Cheese $2.99 with card"
    assert sale_label(product("Petite Sirloin Steak", upc="8" * 13), deals).startswith(
        "On sale: Boneless Beef Petite Sirloin Steaks"
    )
    assert sale_label(product("Boneless Beef Chuck Roast"), deals) is None
    assert sale_label(product("Tillamook Sharp Cheddar", brand="Tillamook", size="8 oz"),
                      deals) is None
    assert sale_label(product("Kroger Cheese Block", brand="Kroger", size="32 oz"), deals) is None
