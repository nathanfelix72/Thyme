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
from typing import Any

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


_APPROXIMATE_QUANTITY_RE = re.compile(
    r"^\s*(?:about|approximately|approx\.?|around|roughly|~)\s*",
    re.IGNORECASE,
)


def normalize_quantity(quantity: str | None) -> str | None:
    """Use a compact tilde marker for approximate amounts in recipe data."""
    if quantity is None:
        return None
    text = quantity.strip()
    if not text:
        return None
    if _APPROXIMATE_QUANTITY_RE.match(text):
        return f"~{_APPROXIMATE_QUANTITY_RE.sub('', text, count=1).strip()}"
    return text


# Canonical spellings a unit can normalize to — used to recognize a unit
# word in split_quantity_unit_name without accepting arbitrary words
# (e.g. "flour" after a number shouldn't be mistaken for a unit).
_CANONICAL_UNITS = set(_UNIT_ALIASES.values())
_COMPACT_UNIT_TOKENS = sorted(
    (set(_UNIT_ALIASES) | _CANONICAL_UNITS) - {"g"}, key=len, reverse=True
)
_COMPACT_UNIT_RE = re.compile(
    rf"^(?P<unit>{'|'.join(re.escape(unit) for unit in _COMPACT_UNIT_TOKENS)})"
    r"(?=[A-Z])(?P<name>[A-Za-z].*)"
)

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
        else:
            # Some PDFs serialize a compact amount as "4ozPancetta".
            # Only split a known unit when a capitalization boundary follows.
            compact_match = _COMPACT_UNIT_RE.match(rest)
            if compact_match:
                unit = normalize_unit(compact_match.group("unit"))
                rest = compact_match.group("name")

    rest = _LEADING_OF_RE.sub("", rest.strip()).strip(" ,")
    return quantity, unit, rest or text


def split_trailing_note(text: str) -> tuple[str, str | None]:
    """Pulls a trailing ", note" or "(note)" off the end of a line —
    "garlic clove, minced" -> ("garlic clove", "minced"); "garlic clove
    (scored, see tip)" -> ("garlic clove", "scored, see tip"). Nested
    parens are balanced so "(scored (surface cut a few times))" comes back
    whole rather than truncating at the first ")". Returns (text, None)
    when nothing looks like a trailing note."""
    cleaned = text.strip()

    if cleaned.endswith(")"):
        depth = 0
        open_index = None
        for index in range(len(cleaned) - 1, -1, -1):
            char = cleaned[index]
            if char == ")":
                depth += 1
            elif char == "(":
                depth -= 1
                if depth == 0:
                    open_index = index
                    break
        if open_index is not None:
            note = cleaned[open_index + 1 : -1].strip()
            core = cleaned[:open_index].strip(" ,")
            if core:
                return core, (note or None)

    core, _, note = cleaned.partition(",")
    core = core.strip()
    note = note.strip()
    if core and note:
        return core, note
    return cleaned, None


def extract_trailing_unit(name: str, unit: str | None) -> tuple[str, str | None]:
    """Some units — "clove", "stick", "sprig" — are as often written after
    the ingredient as before it: "garlic clove" means the same thing as
    "clove of garlic". If `unit` wasn't already found up front and `name`
    ends in a recognized unit word, split it off here: ("garlic clove",
    None) -> ("garlic", "clove").

    Skipped when nothing but prep/size filler would be left to name the
    ingredient — "whole cloves" is the spice itself (plural "cloves" *is*
    the ingredient), not a quantity of something measured in cloves, so
    stripping "cloves" there would leave no name at all."""
    if unit:
        return name, unit
    tokens = name.strip().rsplit(None, 1)
    if len(tokens) != 2:
        return name, unit
    prefix, last_word = tokens
    candidate = normalize_unit(last_word)
    if candidate not in _CANONICAL_UNITS:
        return name, unit
    # strip_modifiers() deliberately falls back to its input when stripping
    # would empty it out — exactly the case this guard needs to catch, so
    # the bare regex substitution is used here instead of that helper.
    content = re.sub(r"[,\s]+", " ", _MODIFIER_WORD_RE.sub("", prefix)).strip(" ,")
    if not content:
        return name, unit
    return prefix, candidate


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


_OES_PLURAL_WORDS = {"tomato", "potato", "mango", "avocado", "hero", "echo", "buffalo"}


def pluralize(word: str) -> str:
    """Standard-English plural of a singular word via suffix rules — the
    reverse of _singular_suffix_candidates, so "egg"/"eggs" and
    "tomato"/"tomatoes" round-trip through singularize_last_word."""
    w = word.rstrip()
    lower = w.lower()
    if lower.endswith("y") and not lower.endswith(("ay", "ey", "oy", "uy")):
        return w[:-1] + "ies"
    if lower.endswith("fe"):
        return w[:-2] + "ves"
    if lower.endswith("f") and not lower.endswith("ff"):
        return w[:-1] + "ves"
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        return w + "es"
    # "-o" plurals split between -s (photo, radio, taco) and -es (tomato,
    # potato, mango) with no reliable rule; cover the common grocery words.
    if lower in _OES_PLURAL_WORDS:
        return w + "es"
    return w + "s"


def pluralize_last_word(text: str) -> str:
    """`text` with its last word pluralized — "diced tomato" -> "diced tomatoes"."""
    match = _LAST_WORD_RE.search(text)
    if not match:
        return text
    last = match.group(1)
    prefix = text[: match.start(1)]
    suffix = text[match.end(1):]
    return f"{prefix}{pluralize(last)}{suffix}"


def derive_singular_plural(name: str) -> tuple[str, str]:
    """Best-effort singular/plural pair for a freshly-coined catalog entry,
    from whichever form `name` was written in — "eggs" -> ("egg", "eggs")."""
    cleaned = name.strip().lower()
    candidates = singularize_last_word(cleaned)
    if candidates:
        return candidates[0], cleaned
    return cleaned, pluralize_last_word(cleaned)


def _quantity_implies_plural(quantity: str | None) -> bool:
    """Best-effort read of a recipe quantity string ("2", "1/2", "5-10",
    "1 1/2") for whether it calls for more than one. Unparseable or missing
    quantities default to singular — the safer-looking form when in doubt."""
    if not quantity:
        return False
    first = re.split(r"\s*[-–to]\s*", quantity.strip(), maxsplit=1)[0]
    match = re.match(r"(\d+)(?:\s+(\d+)/(\d+))?$|(\d+)/(\d+)$", first)
    if not match:
        return False
    if match.group(4):  # bare fraction, e.g. "1/2"
        value = int(match.group(4)) / int(match.group(5))
    else:
        whole = int(match.group(1))
        value = whole + (int(match.group(2)) / int(match.group(3)) if match.group(2) else 0)
    return value > 1


def display_name(entry: dict | Any, quantity: str | None = None) -> str:
    """The catalog's preferred display form for this ingredient at this
    quantity — name_plural when quantity calls for more than one,
    name_singular otherwise. Falls back to whatever the entry has (aliases,
    then id) for rows that predate these fields."""
    get = entry.get if isinstance(entry, dict) else lambda k: getattr(entry, k, None)
    plural = _quantity_implies_plural(quantity)
    name = (get("name_plural") if plural else get("name_singular")) or get("name_singular") or get("name_plural")
    if name:
        return name
    aliases = get("aliases") or []
    if aliases:
        return aliases[0]
    return str(get("id") or "").replace("_", " ")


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


# Quantity/unit/container/filler tokens stripped one at a time, leading-edge
# only, until nothing more matches — handles stacked cases like
# "to 3 cups cooked" or "2 packages (8 oz each)" that a single pass misses.
# Used to derive a clean candidate ingredient *name* from a raw line (for
# the AI-resolution agent and the starter-catalog import); matching against
# the table itself is handled separately by match_ingredient_line/
# resolve_ingredient_id above.
_LEADING_TOKEN = re.compile(
    r"^(?:"
    r"[\d\s/.\-–—¼½¾⅓⅔⅛⅜⅝⅞]+"
    r"|about|approx(?:imately)?|roughly|to|of|or|plus|extra|more|needed"
    r"|cups?|tablespoons?|tbsps?|teaspoons?|tsps?|ounces?|oz|pounds?|lbs?"
    r"|grams?|g|kg|ml|liters?|cloves?|pinch(?:es)?|packets?|packages?"
    r"|cans?|bags?|boxes?|jars?|sticks?|sprigs?|bunch(?:es)?|handfuls?"
    r"|containers?|heads?|slices?"
    r")\b\.?,?\s*",
    re.IGNORECASE,
)

# Candidates that are ONLY a prep/state word, not an ingredient, once
# cleaned — broader than SAFE_MODIFIER_WORDS above since it also rejects
# color/type words ("black", "natural") when they're the *entire* name,
# which is a different situation than stripping them out of a longer name.
_PREP_STOPLIST = {
    "boneless", "skinless", "cooked", "chopped", "diced", "minced", "grated",
    "shredded", "crushed", "melted", "softened", "sliced", "toasted",
    "natural", "black", "glaze", "fresh", "frozen", "dried", "canned", "raw",
    "peeled", "trimmed", "divided", "optional", "additional", "taste",
    "warm", "cold", "hot", "large", "small", "medium", "whole", "ground",
    "packed", "room", "temperature", "finely", "coarsely", "thinly", "lightly",
}


def extract_core_name(line: str) -> str:
    """Best-effort "just the ingredient" from a raw line, for grouping
    near-duplicate lines like "2 cups flour" and "1 cup flour" together."""
    text = re.sub(r"\([^)]*\)", "", line)
    text = text.split(",")[0]
    previous = None
    while previous != text:
        previous = text
        text = _LEADING_TOKEN.sub("", text).strip()
    return text.lower().strip()


def is_valid_candidate(name: str) -> bool:
    """Rejects empty names, bare prep/state words, and anything with a
    leftover digit (a sign the cleaner didn't fully strip a quantity)."""
    if not name or name in _PREP_STOPLIST:
        return False
    return not any(char.isdigit() for char in name)


def to_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "unknown"
