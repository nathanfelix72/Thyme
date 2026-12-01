"""Plain facts about products that the agent should not have to guess."""

from __future__ import annotations

import re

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


def unit_price(product: KrogerProduct) -> str | None:
    amount = _amount(product.size)
    if product.price is None or amount is None:
        return None
    return f"${product.price / amount[1]:.3f} per {_LABEL[amount[0]]}"
