"""Ingredient table lookup: unit normalization and allergen derivation.

Allergens never come from the LLM — it only ever supplies a name. Everything
here maps that name to a table row and reads allergens off the row, so a
mislabeled or hallucinated allergen is impossible by construction; the
failure mode is an unresolved name, handled by needs_check instead.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
INGREDIENTS_PATH = DATA_DIR / "ingredients.json"

# Common variant spellings/plurals -> the canonical unit stored on a recipe.
# Anything not listed here passes through lowercased and unchanged.
_UNIT_ALIASES = {
    "cups": "cup",
    "tablespoon": "tbsp",
    "tablespoons": "tbsp",
    "tbsps": "tbsp",
    "teaspoon": "tsp",
    "teaspoons": "tsp",
    "tsps": "tsp",
    "pound": "lb",
    "pounds": "lb",
    "lbs": "lb",
    "ounce": "oz",
    "ounces": "oz",
    "clove": "clove",
    "cloves": "clove",
    "gram": "g",
    "grams": "g",
    "kilogram": "kg",
    "kilograms": "kg",
    "milliliter": "ml",
    "milliliters": "ml",
    "liter": "liter",
    "liters": "liter",
    "l": "liter",
    "pinch": "pinch",
    "pinches": "pinch",
    "packet": "packet",
    "packets": "packet",
    "milligram": "mg",
    "milligrams": "mg",
    "cans": "can",
    "bags": "bag",
    "boxes": "box",
    "jars": "jar",
    "sticks": "stick",
    "bunches": "bunch",
    "heads": "head",
    "packages": "package",
    "containers": "container",
    "slices": "slice",
}


def normalize_unit(unit: str | None) -> str | None:
    """Canonical spelling for a unit, or the lowercased original if unknown."""
    if unit is None:
        return None
    cleaned = unit.strip().lower()
    return _UNIT_ALIASES.get(cleaned, cleaned)


# Canonical spellings a unit can normalize to — used to recognize a unit
# word in split_quantity_unit_name without accepting arbitrary words
# (e.g. "flour" after a number shouldn't be mistaken for a unit).
_CANONICAL_UNITS = set(_UNIT_ALIASES.values())

_UNICODE_FRACTIONS = "¼½¾⅓⅔⅛⅜⅝⅞"

# A single number: "2", "2.5", "1/2", "1 1/2", or a unicode fraction.
_NUMBER = (
    rf"\d+\s+\d+/\d+"  # mixed: "1 1/2"
    rf"|\d+\s*/\s*\d+"  # fraction: "1/2"
    rf"|\d+(?:\.\d+)?"  # plain/decimal: "2", "2.5"
    rf"|[{_UNICODE_FRACTIONS}]"
)
# Optional range: "2-3", "2 to 3", "2–3".
_QUANTITY_RE = re.compile(
    rf"^\s*(?P<qty>(?:{_NUMBER})(?:\s*(?:-|–|to)\s*(?:{_NUMBER}))?)\s*"
)
_UNIT_WORD_RE = re.compile(r"^([A-Za-z]+)\.?\s*")
_LEADING_OF_RE = re.compile(r"^(?:of\s+)+", re.IGNORECASE)
_LEADING_PAREN_RE = re.compile(r"^\(([^)]*)\)\s*")


def split_quantity_unit_name(line: str) -> tuple[str | None, str | None, str]:
    """Pure-regex split of a raw ingredient line into (quantity, unit, name)
    — no LLM call. "2 cups flour, sifted" -> ("2", "cup", "flour, sifted").
    Falls back to (None, None, line) when the line doesn't start with a
    recognizable number (e.g. "salt to taste", "a pinch of cumin")."""
    text = line.strip()
    match = _QUANTITY_RE.match(text)
    if not match:
        return None, None, text

    quantity = match.group("qty").strip()
    rest = text[match.end():]

    # "2 (15 oz) cans black beans" — fold the clarifying parenthetical into
    # quantity so the unit word after it ("cans") is still found.
    paren_match = _LEADING_PAREN_RE.match(rest)
    if paren_match:
        quantity = f"{quantity} ({paren_match.group(1).strip()})"
        rest = rest[paren_match.end():]

    unit: str | None = None
    unit_match = _UNIT_WORD_RE.match(rest)
    if unit_match:
        candidate = normalize_unit(unit_match.group(1))
        if candidate in _CANONICAL_UNITS:
            unit = candidate
            rest = rest[unit_match.end():]

    rest = _LEADING_OF_RE.sub("", rest.strip()).strip(" ,")
    return quantity, unit, rest or text


def load_ingredient_entries(path: Path | None = None) -> list[dict]:
    """Raw ingredient rows, in file order — use this (not the table) to check
    for duplicate ids, since building the dict would silently drop one.

    With no explicit path, reads through the live ingredient store (Mongo
    when MONGO_URI is set, else this same JSON file) — see ingredients/store.py.
    Pass an explicit path to read a specific file regardless of backend
    (tests, one-off scripts against a fixture file, etc.).
    """
    if path is not None:
        return json.loads(path.read_text(encoding="utf-8"))
    from app.modules.ingredients.store import get_ingredient_store

    return [entry.model_dump() for entry in get_ingredient_store().list_all()]


def load_ingredient_table(path: Path | None = None) -> dict[str, dict]:
    """Ingredient table keyed by id, loaded from recipes/data/ingredients.json."""
    return {entry["id"]: entry for entry in load_ingredient_entries(path)}


def find_duplicate_keys(entries: list[dict]) -> list[str]:
    """Ids/aliases that collide case-insensitively across different rows.

    resolve_ingredient_id does a linear scan and returns the first match, so a
    collision would silently make one row unreachable rather than error.
    """
    owner_by_key: dict[str, str] = {}
    problems: list[str] = []

    for entry in entries:
        entry_id = entry["id"]
        for key in (entry_id, *entry.get("aliases", [])):
            lowered = key.strip().lower()
            owner = owner_by_key.setdefault(lowered, entry_id)
            if owner != entry_id:
                problems.append(f"'{key}' maps to both '{owner}' and '{entry_id}'")

    return problems


# Preparation-state/temperature/size words that never change WHICH
# ingredient something is — "warm water", "cold water", and "water" are
# the same ingredient; so are "tomatoes" and "tomatoes, diced". Kept
# deliberately conservative: no color/type words ("black", "red", "green")
# since those sometimes do denote a genuinely different product (black
# beans vs. pinto beans, red onion vs. yellow onion).
SAFE_MODIFIER_WORDS = {
    "chopped", "diced", "sliced", "minced", "grated", "shredded", "crushed",
    "melted", "softened", "peeled", "trimmed", "julienned", "cubed", "halved",
    "quartered", "drained", "rinsed", "undrained", "cooked", "raw", "fresh",
    "frozen", "dried", "canned", "warm", "cold", "hot", "chilled", "room",
    "temperature", "large", "small", "medium", "whole", "finely", "coarsely",
    "thinly", "lightly", "roughly", "packed", "loosely", "divided",
    "optional", "additional", "boneless", "skinless", "toasted", "roasted",
    "blanched",
}
_MODIFIER_WORD_RE = re.compile(
    r"\b(?:" + "|".join(sorted(SAFE_MODIFIER_WORDS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def strip_modifiers(text: str) -> str:
    """Remove preparation-state/temperature/size modifier words. Falls back
    to the original text if stripping would empty it out entirely."""
    cleaned = _MODIFIER_WORD_RE.sub("", text)
    cleaned = re.sub(r"[,\s]+", " ", cleaned).strip(" ,")
    return cleaned or text.strip()


_LAST_WORD_RE = re.compile(r"([A-Za-z]+)\W*$")


def _singular_suffix_candidates(word: str) -> list[str]:
    """Plausible singular forms of a plural word via standard English
    suffix rules — not a word list, so it generalizes to names not
    specifically anticipated. The caller validates each candidate against
    the real table; a wrong guess here just fails to match, same as
    today's silent miss."""
    w = word.lower()
    candidates: list[str] = []
    if w.endswith("ies") and len(w) > 4:
        candidates.append(w[:-3] + "y")
    if w.endswith("ves") and len(w) > 4:
        candidates.append(w[:-3] + "f")
        candidates.append(w[:-3] + "fe")
    if w.endswith("oes") and len(w) > 3:
        candidates.append(w[:-2])
    if w.endswith(("ses", "xes", "zes", "ches", "shes")) and len(w) > 3:
        candidates.append(w[:-2])
    if w.endswith("s") and not w.endswith("ss") and len(w) > 1:
        candidates.append(w[:-1])
    return candidates


def singularize_last_word(text: str) -> list[str]:
    """Candidate forms of `text` with its last word's plural suffix undone
    — "diced tomatoes" -> ["diced tomato"]. Returns [] if the last word
    doesn't look plural by any of the suffix rules."""
    match = _LAST_WORD_RE.search(text)
    if not match:
        return []
    last = match.group(1)
    prefix = text[: match.start(1)]
    suffix = text[match.end(1):]
    return [f"{prefix}{candidate}{suffix}" for candidate in _singular_suffix_candidates(last)]


def resolve_ingredient_id(name: str | None, table: dict[str, dict]) -> str | None:
    """Case-insensitive match of `name` against a table id or one of its
    aliases. None if `name` is missing or matches no row."""
    if not name:
        return None
    needle = name.strip().lower()
    for ingredient_id, entry in table.items():
        if needle == ingredient_id.lower():
            return ingredient_id
        if needle in (alias.lower() for alias in entry.get("aliases", [])):
            return ingredient_id
    return None


def derive_allergens(
    names: list[str | None], table: dict[str, dict]
) -> tuple[list[str | None], list[str], list[str]]:
    """Resolve each ingredient name to a table id and union their allergens.

    A name that matches nothing gets ingredient_id=None and is listed in
    needs_check — it is never treated as allergen-free, since "unknown" and
    "safe" are not the same thing.

    Returns (ingredient_ids, sorted allergens, needs_check labels), where
    ingredient_ids and names are parallel lists.
    """
    ingredient_ids: list[str | None] = []
    allergens: set[str] = set()
    needs_check: list[str] = []

    for index, name in enumerate(names):
        ingredient_id = resolve_ingredient_id(name, table)
        ingredient_ids.append(ingredient_id)
        if ingredient_id is None:
            needs_check.append(f"ingredients[{index}]")
            continue
        allergens.update(table[ingredient_id].get("allergens", []))

    return ingredient_ids, sorted(allergens), needs_check
