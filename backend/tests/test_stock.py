"""Stocking the pantry when a cart is marked as ordered."""

from __future__ import annotations

import pytest

from app.modules.shop import stock


@pytest.mark.parametrize(
    ("size", "quantity", "amount"),
    [
        ("16 oz", 2, "32 oz"),
        ("1 gal", 1, "1 gal"),
        ("1/2 gal", 2, "1 gal"),
        ("12 ct", 1, "12 ct"),
        ("", 3, "3"),
        ("6 ct / 12 fl oz", 2, "2 × 6 ct / 12 fl oz"),
    ],
)
def test_bought_amount(size, quantity, amount):
    assert stock.bought_amount(size, quantity) == amount


@pytest.mark.parametrize(
    ("have", "bought", "total"),
    [
        ("16 oz", "32 oz", "48 oz"),
        ("1 lb", "16 oz", "2 lb"),  # converted into the pantry's own unit
        ("2 cups", "16 fl oz", "4 cups"),
        ("3", "2", "5"),
        (None, "32 oz", "32 oz"),
        ("", "1 gal", "1 gal"),
        ("half a bag", "32 oz", "half a bag + 32 oz"),
        ("1 lb", "1 gal", "1 lb + 1 gal"),  # weight and volume never mix
        ("12 ct", "3", "12 ct + 3"),
    ],
)
def test_add_amounts(have, bought, total):
    assert stock.add_amounts(have, bought) == total


PHRASES = [
    (stock._words(name), name)
    for name in ("cheese", "mozzarella cheese", "potato", "butter", "chicken broth", "chicken")
]


@pytest.mark.parametrize(
    ("product", "ingredient"),
    [
        ("Kroger® Shredded Mozzarella Cheese", "mozzarella cheese"),
        ("Tillamook Cheese Block", "cheese"),
        ("Swanson Chicken Broth Carton", "chicken broth"),
        ("Lay's Potato Chips", None),
        ("Mystery Snack", None),
    ],
)
def test_deal_ingredient_is_what_the_name_ends_with(product, ingredient):
    assert stock.deal_ingredient(product, PHRASES) == ingredient


def test_stock_adds_new_and_tops_up_existing(monkeypatch):
    monkeypatch.setattr(stock, "_ingredient_phrases", lambda: PHRASES)
    pantry = [
        {"id": "a", "name": "Heavy Cream", "quantity": "8 fl oz", "category": None},
        {"id": "b", "name": "Leftover Soup", "kind": "leftover", "quantity": "2 servings"},
    ]
    bought = [
        {"name": "Kroger Heavy Whipping Cream", "size": "1 pt", "quantity": 1, "ingredient": "heavy cream"},
        {"name": "Kroger Shredded Mozzarella Cheese", "size": "8 oz", "quantity": 2, "ingredient": None},
        {"name": "Mystery Snack", "brand": "Acme", "size": "", "quantity": 1, "ingredient": None},
        {"name": "Leftover soup can", "size": "1 ct", "quantity": 1, "ingredient": "soup"},
    ]
    items, added, updated = stock.stock_pantry(pantry, bought)
    by_name = {i["name"]: i["quantity"] for i in items}
    assert by_name["Heavy Cream"] == "24 fl oz"
    assert by_name["mozzarella cheese"] == "16 oz"
    assert by_name["Acme Mystery Snack"] == "1"
    assert by_name["Leftover Soup"] == "2 servings"  # leftovers are never topped up
    assert by_name["soup"] == "1 ct"
    assert (added, updated) == (3, 1)
    assert pantry[0]["quantity"] == "8 fl oz"  # the input is not changed


def test_stock_works_without_the_ingredient_table(monkeypatch):
    def broken():
        raise RuntimeError("mongo down")

    monkeypatch.setattr(stock, "_ingredient_phrases", broken)
    items, added, _ = stock.stock_pantry([], [{"name": "Mozzarella", "size": "8 oz", "quantity": 1}])
    assert [i["name"] for i in items] == ["Mozzarella"] and added == 1
