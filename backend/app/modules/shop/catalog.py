"""Plain facts about products that the agent should not have to guess."""

from __future__ import annotations

import math
import re
from typing import Any

from app.modules.shop.schemas import KrogerProduct

# Kroger-family store brands. The API has no such flag, so this list is ours.
_HOUSE_BRANDS = (
    "kroger",
    "simple truth",
    "private selection",
    "smart way",
    "home chef",
    "heritage farm",
    "murrays",
    "big k",
    "comforts",
    "bakery fresh",
)

# unit -> (kind, amount in the kind's base unit)
_UNITS = {
    "oz": ("weight", 1.0),
    "lb": ("weight", 16.0),
    "lbs": ("weight", 16.0),
    "g": ("weight", 0.035274),
    "kg": ("weight", 35.274),
    "fl oz": ("volume", 1.0),
    "pt": ("volume", 16.0),
    "qt": ("volume", 32.0),
    "gal": ("volume", 128.0),
    "ml": ("volume", 0.033814),
    "l": ("volume", 33.814),
    "ct": ("count", 1.0),
    "each": ("count", 1.0),
}
_LABEL = {"weight": "oz", "volume": "fl oz", "count": "each"}
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?|\d+/\d+)\s*(fl oz|[a-z]+)\.?")


def _words(text: str) -> list[str]:
    """Lowercase words with simple plurals folded: 'Peanuts' -> 'peanut'."""
    text = text.lower().replace("’", "").replace("'", "")
    out = []
    for word in re.findall(r"[^\W_]+", text):
        if len(word) > 4 and word.endswith("oes"):
            word = word[:-2]
        elif len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


def _contains(haystack: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return bool(n) and any(
        haystack[i : i + n] == needle for i in range(len(haystack) - n + 1)
    )


def excluded_match(text: str, excluded: list[str]) -> str | None:
    """The excluded term named in text, if any.

    Matches words only: it cannot know that butter is dairy, so it is not an
    allergy check.
    """
    words = _words(text)
    return next((term for term in excluded if _contains(words, _words(term))), None)


def is_house_brand(product: KrogerProduct) -> bool:
    words = _words(product.brand) or _words(product.name)
    return any(
        words[: len(brand)] == brand for brand in (_words(b) for b in _HOUSE_BRANDS)
    )


def _amount(size: str) -> tuple[str, float] | None:
    """('volume', 16.0) for both '1 pt' and '16 fl oz'."""
    parts = []
    for number, unit in _SIZE_RE.findall(size.lower()):
        if unit not in _UNITS:
            return None
        top, _, bottom = number.partition("/")
        if bottom and not float(bottom):
            return None
        value = float(top) / (float(bottom) if bottom else 1.0)
        kind, factor = _UNITS[unit]
        parts.append((kind, value * factor))
    if len(parts) == 1 and parts[0][1] > 0:
        return parts[0]
    # "6 ct / 12 fl oz": six packages of twelve ounces
    if len(parts) == 2 and parts[0][0] == "count" and parts[1][0] != "count":
        total = parts[0][1] * parts[1][1]
        return (parts[1][0], total) if total > 0 else None
    return None


def unit_cost(product: KrogerProduct) -> tuple[str, float] | None:
    """(kind, dollars per base unit). Only comparable within one kind."""
    amount = _amount(product.size)
    if product.price is None or amount is None:
        return None
    return amount[0], product.price / amount[1]


def unit_price(product: KrogerProduct) -> str | None:
    cost = unit_cost(product)
    return f"${cost[1]:.3f} per {_LABEL[cost[0]]}" if cost else None


# --- does a package cover what the recipe needs? ---

# Recipe units, kept apart from _UNITS so package sizes still parse the same.
_NEED_UNITS = {
    **_UNITS,
    "cup": ("volume", 8.0),
    "c": ("volume", 8.0),
    "tbsp": ("volume", 0.5),
    "tablespoon": ("volume", 0.5),
    "tsp": ("volume", 1 / 6),
    "teaspoon": ("volume", 1 / 6),
    "fluid ounce": ("volume", 1.0),
    "pint": ("volume", 16.0),
    "quart": ("volume", 32.0),
    "gallon": ("volume", 128.0),
    "milliliter": ("volume", 0.033814),
    "liter": ("volume", 33.814),
    "ounce": ("weight", 1.0),
    "pound": ("weight", 16.0),
    "gram": ("weight", 0.035274),
    "kilogram": ("weight", 35.274),
    "count": ("count", 1.0),
    "dozen": ("count", 12.0),
}
_VULGAR = {
    "½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4",
    "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
}  # fmt: skip
_NUMBER_RE = re.compile(r"(?:(\d+)\s+)?(\d+)\s*/\s*(\d+)|(\d+(?:\.\d+)?|\.\d+)")
_ROUNDING = 0.02  # "500 ml" and "16.9 fl oz" are the same package


def _number(text: str) -> float | None:
    match = _NUMBER_RE.fullmatch(text.strip())
    if not match:
        return None
    whole, top, bottom, plain = match.groups()
    if plain:
        value = float(plain)
    elif int(bottom):
        value = int(whole or 0) + int(top) / int(bottom)
    else:
        return None
    return value if 0 < value <= 100_000 else None


def parse_quantity(text: str | None) -> float | None:
    """'1 1/2', '1½' and '.5' are numbers. A range means its larger end."""
    text = (text or "").strip()[:40]
    for char, plain in _VULGAR.items():
        text = text.replace(char, f" {plain}")
    text = text.replace("⁄", "/")
    values = [_number(p) for p in re.split(r"\s*(?:-|–|—|\bto\b|\bor\b)\s*", text)]
    if len(values) > 2 or any(v is None for v in values):
        return None
    return max(v for v in values if v is not None)


def need_amount(quantity: float | None, unit: str | None) -> tuple[str, float] | None:
    """A recipe amount in base units.

    A bare number has no unit to trust: three garlic cloves are not three
    heads, so it is never compared with a package count.
    """
    # Cooks' shorthand: "T" and "t" differ only by case.
    raw = (unit or "").strip().rstrip(".")
    name = {"T": "tbsp", "t": "tsp"}.get(raw, raw.lower().replace(".", ""))
    known = _NEED_UNITS.get(name) or _NEED_UNITS.get(name.removesuffix("s"))
    if quantity is None or known is None:
        return None
    return known[0], quantity * known[1]


def _plain(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".") or "0"


def coverage(
    need: tuple[str, float] | None, product: KrogerProduct, quantity: int
) -> dict[str, Any] | None:
    """How far this many packages go, or None when it cannot be known.

    Never converts between weight and volume: that needs a density.
    """
    size = _amount(product.size)
    if need is None or size is None or need[0] != size[0] or need[1] <= 0:
        return None
    ratio = need[1] / size[1]
    needed = max(1, math.ceil(ratio * (1 - _ROUNDING) - 1e-9))
    label = _LABEL[need[0]]
    return {
        "enough": quantity >= needed,
        "packages_needed": needed,
        "share": round(quantity / ratio, 3),
        "total_price": (
            round(product.price * quantity, 2) if product.price is not None else None
        ),
        "need": f"{_plain(need[1])} {label}",
        "have": f"{_plain(size[1] * quantity)} {label}",
    }
