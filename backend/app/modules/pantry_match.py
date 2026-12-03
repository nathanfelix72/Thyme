"""Matching a user's pantry against recipe ingredients.

Shared by Find (rag/service.py: ranking boost + "require a pantry item" filter)
and Budget (budget/service.py: which ingredients you already have).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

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


# ---- "can I make this with my pantry?" ----------------------------------------------

# Things nearly every kitchen has: never counted as missing (and never required in the pantry).
# Matched on the ingredient's name once descriptors are dropped ("kosher salt", "freshly ground
# black pepper", "unsalted butter", "all-purpose flour", "vegetable oil" all reduce to a staple;
# "peanut butter", "brown sugar", "flour tortillas" do not).
STAPLE_INGREDIENTS = frozenset({
    "salt", "pepper", "water", "cooking oil", "olive oil", "butter", "sugar", "flour",
})
# Words that describe a staple rather than change what it is.
_STAPLE_DESCRIPTORS = frozenset({
    "kosher", "sea", "table", "fine", "coarse", "ground", "black", "white", "freshly", "fresh", "cracked",
    "unsalted", "salted", "softened", "melted", "cold", "warm", "hot", "extra", "virgin", "light",
    "granulated", "all", "purpose", "plain", "vegetable", "canola", "neutral", "cooking", "regular",
    "tap", "filtered", "ice", "good", "quality", "of", "a", "the", "to", "taste", "and",
})
_OPTIONAL_WORDS = re.compile(r"\b(?:optional|garnish)\b", re.I)


def is_staple(name: str) -> bool:
    words = [w for w in _ingredient_tokens(name) if w not in _STAPLE_DESCRIPTORS]
    phrase = " ".join(words)
    if phrase == "oil":
        phrase = "cooking oil"
    if phrase in STAPLE_INGREDIENTS:
        return True
    # "salt and pepper": every word is a one-word staple.
    singles = {s for s in STAPLE_INGREDIENTS if " " not in s}
    return bool(words) and all(w in singles for w in words)


def is_optional(ingredient: Ingredient) -> bool:
    return bool(_OPTIONAL_WORDS.search(f"{ingredient.name} {ingredient.preparation or ''}"))


@dataclass
class PantryCoverage:
    """How much of a recipe the pantry covers. Staples and optional ingredients are
    ignored (listed in `ignored`), so `needed` is what actually has to be on hand."""

    needed: list[str] = field(default_factory=list)
    have: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    known: bool = True  # False when the recipe has no ingredients to check

    @property
    def has_everything(self) -> bool:
        return self.known and not self.missing

    @property
    def fraction(self) -> float:
        return 1.0 if not self.needed else len(self.have) / len(self.needed)


def _covered(ingredient: Ingredient, pantry_items: list[dict], pantry_ids: dict[str, str | None]) -> bool:
    if ingredient_in_pantry(ingredient, pantry_items, pantry_ids):
        return True
    # "butter or margarine": having any listed alternative is enough.
    for alt in ingredient.alternatives:
        stand_in = Ingredient(name=alt.name, ingredient_id=alt.ingredient_id)
        if ingredient_in_pantry(stand_in, pantry_items, pantry_ids):
            return True
    return False


def recipe_pantry_coverage(
    recipe: Recipe,
    pantry_items: list[dict],
    pantry_ids: dict[str, str | None],
) -> PantryCoverage:
    """Which of the recipe's ingredients the pantry covers. Each distinct ingredient counts once."""
    result = PantryCoverage()
    seen: set[str] = set()
    for ingredient in recipe.ingredients:
        name = ingredient.name.strip()
        if not name:
            continue
        key = ingredient.ingredient_id or " ".join(_ingredient_tokens(name))
        if key in seen:
            continue
        seen.add(key)
        if is_optional(ingredient) or is_staple(name):
            result.ignored.append(name)
        elif _covered(ingredient, pantry_items, pantry_ids):
            result.needed.append(name)
            result.have.append(name)
        else:
            result.needed.append(name)
            result.missing.append(name)
    result.known = bool(seen)
    return result
