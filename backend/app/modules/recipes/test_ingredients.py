"""Unit tests for ingredients.py's resolution and allergen-derivation logic.

Uses a small fixture table instead of the real ingredients.json so these stay
fast and don't break every time someone edits the data file.
"""

from __future__ import annotations

from app.modules.recipes.ingredients import derive_allergens, resolve_ingredient_id

TABLE = {
    "butter": {"id": "butter", "aliases": ["unsalted butter"], "allergens": ["dairy"]},
    "salt": {"id": "salt", "aliases": [], "allergens": []},
}


def test_resolve_by_alias() -> None:
    assert resolve_ingredient_id("unsalted butter", TABLE) == "butter"


def test_resolve_is_case_insensitive() -> None:
    assert resolve_ingredient_id("BUTTER", TABLE) == "butter"


def test_resolve_strips_whitespace() -> None:
    assert resolve_ingredient_id("  salt  ", TABLE) == "salt"


def test_resolve_unknown_name_returns_none() -> None:
    assert resolve_ingredient_id("saffron threads", TABLE) is None


def test_resolve_none_name_returns_none() -> None:
    assert resolve_ingredient_id(None, TABLE) is None


def test_derive_allergens_unions_matched_rows() -> None:
    ids, allergens, needs_check = derive_allergens(["butter", "salt"], TABLE)
    assert ids == ["butter", "salt"]
    assert allergens == ["dairy"]
    assert needs_check == []


def test_derive_allergens_unmatched_name_needs_check_no_allergens() -> None:
    ids, allergens, needs_check = derive_allergens(["saffron threads"], TABLE)
    assert ids == [None]
    assert allergens == []
    assert needs_check == ["ingredients[0]"]
