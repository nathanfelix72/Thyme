"""Deterministic keyword -> vegan/vegetarian rules, independent of the
ingredient table — same pattern as allergen_rules.py. An ingredient with no
matching keyword defaults to vegan=True, vegetarian=True (most produce,
grains, and pantry staples are); a bad or absent table entry can therefore
only make diet filtering over-cautious (treat something as non-vegan it
isn't), never silently mark a meat/dairy/egg item as plant-based.
"""

from __future__ import annotations

import re

# Meat, poultry, and seafood — excluded from both vegan and vegetarian.
_NON_VEGETARIAN_KEYWORDS: set[str] = {
    "meat", "beef", "pork", "bacon", "sausage", "ham", "salami", "pepperoni",
    "chicken", "turkey", "duck", "lamb", "veal", "venison", "chorizo",
    "prosciutto", "pancetta", "steak", "ribs", "brisket", "meatball",
    "gelatin", "lard", "anchovy", "salmon", "tuna", "cod", "tilapia",
    "halibut", "trout", "sardine", "mackerel", "swordfish", "herring",
    "snapper", "catfish", "mahi", "shrimp", "crab", "lobster", "mussel",
    "clam", "oyster", "scallop", "crawfish", "prawn", "fish",
}

# Animal-derived but not meat/seafood — vegetarian-safe, not vegan-safe.
_NON_VEGAN_ONLY_KEYWORDS: set[str] = {
    "milk", "cheese", "butter", "cream", "yogurt", "feta", "mozzarella",
    "parmesan", "parmigiano", "ricotta", "buttermilk", "mascarpone", "brie",
    "gouda", "cheddar", "provolone", "gruyere", "queso", "ghee", "whey",
    "casein", "egg", "mayonnaise", "mayo", "meringue", "honey",
}

_NON_VEGETARIAN_PATTERNS = [
    re.compile(rf"\b{re.escape(w)}\w*\b", re.IGNORECASE) for w in _NON_VEGETARIAN_KEYWORDS
]
_NON_VEGAN_ONLY_PATTERNS = [
    re.compile(rf"\b{re.escape(w)}\w*\b", re.IGNORECASE) for w in _NON_VEGAN_ONLY_KEYWORDS
]


def classify_diet(text: str) -> tuple[bool, bool]:
    """Returns (vegan, vegetarian) for `text`. Both default True."""
    if not text:
        return True, True
    is_non_vegetarian = any(p.search(text) for p in _NON_VEGETARIAN_PATTERNS)
    if is_non_vegetarian:
        return False, False
    is_vegetarian_only = any(p.search(text) for p in _NON_VEGAN_ONLY_PATTERNS)
    return not is_vegetarian_only, True
