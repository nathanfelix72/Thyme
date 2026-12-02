
"""Deterministic keyword -> allergen rules, independent of the ingredient table.

A table match can be wrong or missing; these rules exist as a second,
unrelated signal so a line's final allergens are the UNION of "what the
table row says" and "what this line's own words say" — a bad or absent table
match can only make allergen reporting over-cautious, never silently miss an
allergen that's spelled out right in the text.
"""

from __future__ import annotations

import re

_KEYWORD_ALLERGENS: dict[str, str] = {
    "cheese": "dairy", "milk": "dairy", "butter": "dairy", "cream": "dairy",
    "yogurt": "dairy", "feta": "dairy", "mozzarella": "dairy", "parmesan": "dairy",
    "parmigiano": "dairy", "ricotta": "dairy", "buttermilk": "dairy",
    "mascarpone": "dairy", "brie": "dairy", "gouda": "dairy", "cheddar": "dairy",
    "provolone": "dairy", "gruyere": "dairy", "queso": "dairy", "ghee": "dairy",
    "whey": "dairy", "casein": "dairy",
    "flour": "wheat", "bread": "wheat", "pasta": "wheat", "noodle": "wheat",
    "bun": "wheat", "baguette": "wheat", "orzo": "wheat", "gnocchi": "wheat",
    "tortellini": "wheat", "breadcrumb": "wheat", "couscous": "wheat",
    "cracker": "wheat", "pretzel": "wheat", "pita": "wheat", "macaroni": "wheat",
    "spaghetti": "wheat", "penne": "wheat", "rigatoni": "wheat", "linguine": "wheat",
    "fettuccine": "wheat", "vermicelli": "wheat", "farro": "wheat", "barley": "wheat",
    "semolina": "wheat",
    "egg": "egg", "mayonnaise": "egg", "mayo": "egg", "meringue": "egg",
    "almond": "tree_nut", "pecan": "tree_nut", "walnut": "tree_nut",
    "cashew": "tree_nut", "pistachio": "tree_nut", "hazelnut": "tree_nut",
    "macadamia": "tree_nut",
    "peanut": "peanut",
    "salmon": "fish", "tuna": "fish", "cod": "fish", "anchovy": "fish",
    "halibut": "fish", "trout": "fish", "sardine": "fish", "mackerel": "fish",
    "tilapia": "fish", "swordfish": "fish", "herring": "fish", "snapper": "fish",
    "catfish": "fish", "mahi": "fish",
    "shrimp": "shellfish", "crab": "shellfish", "lobster": "shellfish",
    "mussel": "shellfish", "clam": "shellfish", "oyster": "shellfish",
    "scallop": "shellfish", "crawfish": "shellfish", "prawn": "shellfish",
    "soy": "soy", "miso": "soy", "tofu": "soy", "edamame": "soy", "tamari": "soy",
    "tempeh": "soy", "soybean": "soy",
    "sesame": "sesame", "tahini": "sesame",
}

# The FDA "major food allergens" — the 9 distinct allergen categories the
# keyword table above resolves to. Exposed to the frontend so Settings can
# offer a fixed checklist instead of free-text allergy entry.
COMMON_ALLERGENS: tuple[dict[str, str], ...] = (
    {"id": "dairy", "label": "Dairy"},
    {"id": "egg", "label": "Egg"},
    {"id": "fish", "label": "Fish"},
    {"id": "shellfish", "label": "Shellfish"},
    {"id": "tree_nut", "label": "Tree nut"},
    {"id": "peanut", "label": "Peanut"},
    {"id": "wheat", "label": "Wheat / gluten"},
    {"id": "soy", "label": "Soy"},
    {"id": "sesame", "label": "Sesame"},
)
COMMON_ALLERGEN_IDS: frozenset[str] = frozenset(a["id"] for a in COMMON_ALLERGENS)

# Phrases where one of their own words would trigger the WRONG allergen —
# e.g. "peanut butter" is peanut, not dairy; "almond milk" is tree_nut, not
# dairy. Maps phrase -> the single keyword inside it to suppress, so the
# phrase's *other* keyword (peanut, almond, soy, ...) still matches normally.
_EXCEPTIONS = {
    "peanut butter": "butter",
    "almond milk": "milk",
    "coconut milk": "milk",
    "oat milk": "milk",
    "soy milk": "milk",
    "coconut cream": "cream",
    "cream of tartar": "cream",
    "cocoa butter": "butter",
}

_KEYWORD_PATTERNS = {
    keyword: re.compile(rf"\b{re.escape(keyword)}\w*\b", re.IGNORECASE) for keyword in _KEYWORD_ALLERGENS
}
_EXCEPTION_PATTERNS = [
    (re.compile(rf"\b{re.escape(phrase)}\b", re.IGNORECASE), suppressed)
    for phrase, suppressed in _EXCEPTIONS.items()
]


def find_allergens(text: str) -> set[str]:
    """Allergens implied by keywords in `text`. Within a known exception
    phrase, only the one misleading keyword is blanked out — e.g. "butter" in
    "peanut butter" — so the phrase's real allergen keyword still matches."""
    if not text:
        return set()

    masked = text
    for phrase_pattern, suppressed_keyword in _EXCEPTION_PATTERNS:
        keyword_pattern = _KEYWORD_PATTERNS[suppressed_keyword]
        masked = phrase_pattern.sub(
            lambda match: keyword_pattern.sub(lambda km: " " * len(km.group()), match.group()),
            masked,
        )

    return {allergen for keyword, allergen in _KEYWORD_ALLERGENS.items() if _KEYWORD_PATTERNS[keyword].search(masked)}
