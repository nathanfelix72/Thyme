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
        catalog: dict = {}

    state = State()
    state.searches = []
    state.catalog = {}

    def search(term, _loc, limit=10):
        state.searches.append(term)
        if state.fail:
            raise kroger_client.KrogerError("Kroger is down")
        if term in state.catalog:
            return state.catalog[term]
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
    assert list((tmp_data / "flipp" / "products").glob("10-01400390-v2.json"))

    # A restart reads the saved copy. Another wording of the same product
    # uses the saved products: no new search.
    monkeypatch.setattr(sale_products, "_memory", {})
    sale_products.products_for("01400390", ad, matches)
    ad, matches = _ad_and_matches("ground beef")
    found, _ = sale_products.products_for("01400390", ad, matches)
    assert [p.name for p in found[1]] == ["Kroger kroger ground beef"]
    assert kroger.searches == ["kroger ground beef"]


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


def _soda(kroger):
    from app.modules.shop.schemas import WeeklyAd

    end = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    soda = _item(1, "Coca-Cola, Pepsi or 7UP", brand="Coca-Cola | Pepsi | 7UP",
                 details="12-Pack, 12 oz", price=6.0)
    kroger.catalog = {
        "coca cola": [_product("Coca-Cola Soda 12-Pack", upc="1" * 13, brand="Coca-Cola",
                               size="12 ct / 12 fl oz", regular_price=9.0)],
        "pepsi": [_product("Pepsi Cola Soda 12-Pack", upc="2" * 13, brand="Pepsi",
                           size="12 ct / 12 fl oz", regular_price=8.0)],
        "7up": [_product("7UP Lemon Lime Soda 12-Pack", upc="3" * 13, brand="7UP",
                         size="12 ct / 12 fl oz", regular_price=8.5)],
    }
    return soda, WeeklyAd(flyer_id=10, merchant="Kroger", valid_from="", valid_to=end,
                          items=[soda])


def test_only_the_tiles_first_product_is_searched_ahead_of_time(kroger):
    from app.modules.shop import sale_products

    _soda_item, ad = _soda(kroger)
    sale_products.products_for_ad("01400390", ad)
    found, _ = sale_products.products_for_ad("01400390", ad)
    assert [p.name for p in found[1]] == ["Coca-Cola Soda 12-Pack"]
    assert kroger.searches == ["coca cola"]


def test_weekly_ad_and_recipes_share_one_lookup(kroger):
    from app.modules.shop import sale_products

    ad, matches = _ad_and_matches("ground beef")  # the AI's term
    sale_products.products_for_ad("01400390", ad)
    on_ad, _ = sale_products.products_for_ad("01400390", ad)
    for_recipes, _ = sale_products.products_for("01400390", ad, matches)
    assert [p.upc for p in for_recipes[1]] == [p.upc for p in on_ad[1]]
    assert kroger.searches == ["kroger ground beef"]


def test_a_recipes_product_the_tile_search_missed_is_searched_once(kroger):
    from app.modules.shop import sale_products
    from app.modules.shop.schemas import SaleMatch

    soda, ad = _soda(kroger)
    pepsi = [SaleMatch(item=soda, status="matched", ingredients=["pepsi"], search_term="pepsi")]
    sale_products.products_for_ad("01400390", ad)
    # The saved products are Coca-Cola: not shown for a Pepsi recipe.
    assert sale_products.saved_products("01400390", ad, pepsi) == {}
    sale_products.products_for("01400390", ad, pepsi)  # searches "pepsi" (inline)
    found, _ = sale_products.products_for("01400390", ad, pepsi)
    assert [p.name for p in found[1]] == ["Pepsi Cola Soda 12-Pack"]
    assert [p.name for p in sale_products.saved_products("01400390", ad, pepsi)[1]] == [
        "Pepsi Cola Soda 12-Pack"]
    sale_products.products_for("01400390", ad, pepsi)
    assert kroger.searches == ["coca cola", "pepsi"]


def test_shop_searches_the_rest_once_and_saves_it(kroger, monkeypatch):
    from app.modules.shop import sale_products

    _soda_item, ad = _soda(kroger)
    soda = ad.items[0]
    sale_products.products_for_ad("01400390", ad)
    picked = sale_products.shop_choices(soda, "01400390", ad=ad)
    assert [p.upc for p in picked] == ["1" * 13, "2" * 13, "3" * 13]
    assert kroger.searches == ["coca cola", "pepsi", "7up"]
    # Opening Shop again, even after a restart, uses the saved products.
    monkeypatch.setattr(sale_products, "_memory", {})
    assert [p.upc for p in sale_products.shop_choices(soda, "01400390", ad=ad)] == [
        "1" * 13, "2" * 13, "3" * 13]
    sale_products.products_for_ad("01400390", ad)
    assert kroger.searches == ["coca cola", "pepsi", "7up"]


def test_shop_before_any_lookup_searches_everything(kroger):
    from app.modules.shop import sale_products

    _soda_item, ad = _soda(kroger)
    assert len(sale_products.shop_choices(ad.items[0], "01400390", ad=ad)) == 3
    assert kroger.searches == ["coca cola", "pepsi", "7up"]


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


def test_an_unexpected_error_also_waits_before_retrying(kroger, monkeypatch):
    from app.modules.shop import kroger_client, sale_products

    calls = []

    def broken(term, _loc, limit=10):
        calls.append(term)
        raise AttributeError("not a Kroger error")

    monkeypatch.setattr(kroger_client, "search_products", broken)
    ad, matches = _ad_and_matches()
    sale_products.products_for("01400390", ad, matches)
    found, loading = sale_products.products_for("01400390", ad, matches)
    assert found == {} and not loading
    assert len(calls) == 1  # not again straight away


def test_an_ingredients_own_term_is_looked_up_for_the_order_note(kroger):
    """Pepsi on a Coca-Cola tile: found by the ingredient's term, then
    saved_products gives it to an order without searching."""
    from app.modules.shop import sale_products
    from app.modules.shop.schemas import SaleMatch

    soda, ad = _soda(kroger)
    match = SaleMatch(item=soda, status="matched", ingredients=["cola", "pepsi"],
                      search_term="coca cola", terms={"pepsi": "pepsi"})
    for _ in range(3):
        sale_products.products_for("01400390", ad, [match])
    assert kroger.searches == ["coca cola", "pepsi"]
    own = match.model_copy(update={"search_term": match.term_for("pepsi")})
    found = sale_products.saved_products("01400390", ad, [own])
    assert [p.name for p in found[1]] == ["Pepsi Cola Soda 12-Pack"]


@pytest.mark.parametrize(
    ("name", "details", "term", "expected"),
    [
        ("Jif Peanut Butter", "28 oz or Orville Redenbacher's Popcorn, 6 ct",
         "orville redenbacher popcorn", "Orville Redenbacher's Popcorn"),
        ("Jif Peanut Butter", "28 oz or Orville Redenbacher's Popcorn, 6 ct",
         "jif peanut butter", "Jif Peanut Butter"),
        ("Coca-Cola, Pepsi or 7UP", "12-Pack, 12 oz", "pepsi", "Coca-Cola, Pepsi or 7UP"),
        ("Kroger Ground Beef", "16 oz", "ground beef", "Kroger Ground Beef"),
        ("Kroger Ground Beef", "16 oz", "", "Kroger Ground Beef"),
    ],
)
def test_deal_name_is_the_lines_own_product(name, details, term, expected):
    from app.modules.shop.sale_products import deal_name

    assert deal_name(_item(1, name, details=details), term) == expected


def test_recipe_lines_show_and_save_on_their_own_product(kroger):
    """The popcorn line of a Jif tile shows the popcorn and its savings."""
    from app.modules.shop import sale_products
    from app.modules.shop.schemas import (
        IngredientOnSale, RecipeOnSale, SaleMatch, WeeklyAd,
    )

    end = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    tile = _item(1, "Jif Peanut Butter", brand="Jif", price=2.0,
                 details="28 oz or Orville Redenbacher's Popcorn, 6 ct")
    ad = WeeklyAd(flyer_id=10, merchant="Kroger", valid_from="", valid_to=end, items=[tile])
    kroger.catalog = {
        "jif peanut butter": [_product("Jif Creamy Peanut Butter", upc="1" * 13, brand="Jif",
                                       size="28 oz", regular_price=4.0,
                                       image_url="https://img/jif.jpg")],
        "orville redenbacher popcorn": [_product(
            "Orville Redenbacher's Butter Microwave Popcorn", upc="2" * 13,
            brand="Orville Redenbacher's", size="6 ct", regular_price=3.0,
            image_url="https://img/popcorn.jpg")],
    }
    match = SaleMatch(item=tile, status="matched",
                      ingredients=["creamy peanut butter", "microwave popcorn"],
                      search_term="jif peanut butter",
                      terms={"microwave popcorn": "orville redenbacher popcorn"})
    for _ in range(3):  # the tile, then the popcorn term (inline here)
        sale_products.products_for("01400390", ad, [match])
    recipe = RecipeOnSale(recipe_id="p", title="Peanut Butter Popcorn", ingredient_count=2,
                          deal_count=1, on_sale=[
        IngredientOnSale(ingredient="creamy peanut butter", item_ids=[1],
                         terms=["jif peanut butter"]),
        IngredientOnSale(ingredient="microwave popcorn", item_ids=[1],
                         terms=["orville redenbacher popcorn"]),
    ])
    [priced], savings = sale_products.price_lines("01400390", ad, [recipe])
    butter, popcorn = priced.on_sale
    assert (butter.deal_name, butter.image_url) == ("Jif Peanut Butter", "https://img/jif.jpg")
    assert (popcorn.deal_name, popcorn.image_url) == (
        "Orville Redenbacher's Popcorn", "https://img/popcorn.jpg")
    assert savings == {(1, "jif peanut butter"): 2.0, (1, "orville redenbacher popcorn"): 1.0}
