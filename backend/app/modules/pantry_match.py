"""Matching a user's pantry against recipe ingredients.

Shared by Find (rag/service.py: ranking boost + "require a pantry item" filter)
and Budget (budget/service.py: which ingredients you already have).
"""

from __future__ import annotations

import re

from app.modules.recipes.ingredients import load_ingredient_table, resolve_ingredient_id
from app.modules.recipes.schemas import Ingredient, Recipe

_INGREDIENT_ALIASES = {
    "garbanzo bean": "chickpea",
    "green onion": "scallion",
    "spring onion": "scallion",
}


def _ingredient_tokens(value: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", value.lower())
    normalized: list[str] = []
    for word in words:
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith(("ches", "shes", "xes", "zes", "oes")):
            word = word[:-2]
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        normalized.append(word)
    phrase = " ".join(normalized)
    for alias, canonical in _INGREDIENT_ALIASES.items():
        phrase = phrase.replace(alias, canonical)
    return phrase.split()


def _ingredient_matches(left: str, right: str) -> bool:
    left_words = _ingredient_tokens(left)
    right_words = _ingredient_tokens(right)
    if not left_words or not right_words:
        return False
    if len(left_words) == 1 or len(right_words) == 1:
        return left_words == right_words
    return any(
        right_words[index:index + len(left_words)] == left_words
        for index in range(len(right_words) - len(left_words) + 1)
    ) or any(
        left_words[index:index + len(right_words)] == right_words
        for index in range(len(left_words) - len(right_words) + 1)
    )


def pantry_coverage(
    recipe: Recipe,
    pantry_items: list[dict],
    pantry_ids: dict[str, str | None],
) -> list[str]:
    recipe_ids = set(recipe.ingredient_ids)
    recipe_names = [
        ingredient.name for ingredient in recipe.ingredients if ingredient.name.strip()
    ] + [name for name in recipe.ingredient_keywords if name.strip()]
    matches: list[str] = []
    for item in pantry_items:
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        ingredient_id = pantry_ids.get(name.casefold())
        if (ingredient_id and ingredient_id in recipe_ids) or any(
            _ingredient_matches(name, recipe_name) for recipe_name in recipe_names
        ):
            matches.append(name)
    return list(dict.fromkeys(matches))


def pantry_ingredient_ids(pantry_items: list[dict]) -> dict[str, str | None]:
    """Pantry item name (casefolded) -> catalog ingredient id, or None."""
    if not pantry_items:
        return {}
    table = load_ingredient_table()
    return {
        str(item.get("name", "")).strip().casefold(): resolve_ingredient_id(
            str(item.get("name", "")), table
        )
        for item in pantry_items
        if str(item.get("name", "")).strip()
    }


def ingredient_in_pantry(
    ingredient: Ingredient,
    pantry_items: list[dict],
    pantry_ids: dict[str, str | None],
) -> bool:
    """True if any pantry item is this recipe ingredient — same rule as
    pantry_coverage: matching catalog id, or a token-level name match."""
    for item in pantry_items:
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        item_id = pantry_ids.get(name.casefold())
        if item_id and ingredient.ingredient_id and item_id == ingredient.ingredient_id:
            return True
        if ingredient.name.strip() and _ingredient_matches(name, ingredient.name):
            return True
    return False
