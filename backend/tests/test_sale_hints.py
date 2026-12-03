"""Telling the order agent what's on sale for each ingredient (ad faked)."""

from __future__ import annotations

from types import SimpleNamespace


def _setup(monkeypatch, *, ad_saved=True, matched=True):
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
    monkeypatch.setattr(flipp, "saved_ad", lambda _zip, _name: ad if ad_saved else None)
    monkeypatch.setattr(sale_match, "saved_matches",
                        lambda _uid, _ad: [match] if matched else None)
    monkeypatch.setattr(sale_products, "saved_products",
                        lambda _loc, _ad, _m: {1: [product]})

    # Starting an order must never fetch, match or search: these would.
    def must_not_run(*_args):
        raise AssertionError("an order start fetched or matched the ad")

    monkeypatch.setattr(flipp, "weekly_ad", must_not_run)
    monkeypatch.setattr(sale_match, "sale_matches", must_not_run)
    monkeypatch.setattr(sale_products, "products_for", must_not_run)


def test_sale_ingredients_get_a_note(monkeypatch):
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import sale_hints

    _setup(monkeypatch)
    sales = sale_hints.for_order("u1", [
        Ingredient(name="flour"),
        Ingredient(name="cheddar cheese, shredded"),
    ])
    assert sales.checked is True
    hints = sales.by_pos
    assert list(hints) == [1]
    note = hints[1].note
    assert 'Search "tillamook cheese"' in note
    assert "Tillamook Sharp Cheddar Shreds (8 oz)" in note
    assert "$2.99" in note
    assert hints[1].deals[0]["upcs"] == ["1" * 13]


def test_ad_not_loaded_means_not_checked(monkeypatch):
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import sale_hints

    _setup(monkeypatch, ad_saved=False)
    sales = sale_hints.for_order("u1", [Ingredient(name="cheddar cheese")])
    assert sales.checked is False
    assert sales.by_pos == {}


def test_ad_not_matched_means_not_checked(monkeypatch):
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import sale_hints

    _setup(monkeypatch, matched=False)
    sales = sale_hints.for_order("u1", [Ingredient(name="cheddar cheese")])
    assert sales.checked is False


def test_checked_with_nothing_on_sale(monkeypatch):
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import sale_hints

    _setup(monkeypatch)
    sales = sale_hints.for_order("u1", [Ingredient(name="flour")])
    assert sales.checked is True
    assert sales.by_pos == {}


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


def test_each_ingredient_gets_its_own_product_on_an_or_deal(monkeypatch):
    """One tile, two products: popcorn must not be sent to search for Jif."""
    from app.modules.recipes.schemas import Ingredient
    from app.modules.shop import flipp, sale_hints, sale_match, sale_products
    from app.modules.shop.schemas import KrogerProduct, SaleItem, SaleMatch, WeeklyAd

    item = SaleItem(id=1, name="Jif Peanut Butter", brand="Jif", has_details=True,
                    details="28 oz or Orville Redenbacher's Popcorn, 6 ct", price=2.99)
    ad = WeeklyAd(flyer_id=7, merchant="Smith's", valid_from="", valid_to="", items=[item])
    match = SaleMatch(item=item, status="matched",
                      ingredients=["creamy peanut butter", "microwave popcorn"],
                      search_term="jif peanut butter",
                      terms={"microwave popcorn": "orville redenbacher popcorn"})
    settings = SimpleNamespace(kroger_store={
        "location_id": "loc", "name": "Smith's", "address": "1 Main St, Salt Lake City, UT 84101",
    })
    asked = []
    monkeypatch.setattr(sale_hints, "get_store",
                        lambda: SimpleNamespace(get=lambda _uid: settings))
    monkeypatch.setattr(flipp, "saved_ad", lambda _zip, _name: ad)
    monkeypatch.setattr(sale_match, "saved_matches", lambda _uid, _ad: [match])
    monkeypatch.setattr(sale_products, "saved_products",
                        lambda _loc, _ad, ms: asked.append([m.search_term for m in ms]) or {})

    sales = sale_hints.for_order("u1", [
        Ingredient(name="creamy peanut butter"), Ingredient(name="microwave popcorn"),
    ])
    butter, popcorn = sales.by_pos[0], sales.by_pos[1]
    assert 'Search "jif peanut butter"' in butter.note
    assert 'Search "orville redenbacher popcorn"' in popcorn.note
    assert "or Orville Redenbacher's Popcorn, 6 ct" in popcorn.note  # the details
    assert asked == [["jif peanut butter"], ["orville redenbacher popcorn"]]

    # The sale popcorn is labelled; the 18-count box isn't the advertised size.
    deals = popcorn.deals
    six = KrogerProduct(upc="5" * 13, name="Orville Redenbacher's Butter Microwave Popcorn",
                        brand="Orville Redenbacher's", size="6 ct")
    big = six.model_copy(update={"upc": "6" * 13, "size": "18 ct"})
    assert sale_hints.sale_label(six, deals).startswith("On sale: Jif Peanut Butter")
    assert sale_hints.sale_label(big, deals) is None
