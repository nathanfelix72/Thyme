"""Parses a quantity's STATED TEXT (e.g. "2-3", "1 1/2", "½") into a
Quantity(min, max). Never called on combined "quantity + unit" strings —
the LLM already splits those apart.
"""

from __future__ import annotations

import re

from app.modules.recipes.preview_schemas import Quantity

_QUANTITYLESS_PHRASES = {
    "to taste", "a pinch", "pinch", "pinches", "as needed", "as desired",
    "some", "a dash", "dash", "a splash", "splash", "a few", "a little",
}

_UNICODE_FRACTIONS = {
    "½": "1/2", "¼": "1/4", "¾": "3/4",
    "⅓": "1/3", "⅔": "2/3",
    "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
}

_MIXED_RE = re.compile(r"^(\d+)\s+(\d+)/(\d+)$")
_FRACTION_RE = re.compile(r"^(\d+)/(\d+)$")
_DECIMAL_RE = re.compile(r"^\d+(\.\d+)?$")
_MIXED_DASH_RE = re.compile(r"^(\d+)-(\d+)/(\d+)$")
_RANGE_RE = re.compile(r"^(.+?)\s*(?:-|–|to)\s*(.+)$")


class QuantityParseError(ValueError):
    """Raised when `text` contains digits but no recognizable quantity."""


def _expand_unicode_fractions(text: str) -> str:
    out: list[str] = []
    for ch in text:
        replacement = _UNICODE_FRACTIONS.get(ch)
        if replacement is None:
            out.append(ch)
            continue
        if out and out[-1].isdigit():
            out.append(" ")
        out.append(replacement)
    return "".join(out)


def _parse_number(text: str) -> float | None:
    text = text.strip()
    match = _MIXED_RE.match(text)
    if match:
        whole, num, den = match.groups()
        return int(whole) + int(num) / int(den)
    match = _FRACTION_RE.match(text)
    if match:
        num, den = match.groups()
        return int(num) / int(den)
    if _DECIMAL_RE.match(text):
        return float(text)
    return None


def parse_quantity(text: str | None) -> Quantity | None:
    """None means genuinely quantity-less ("to taste") or empty input.
    Raises QuantityParseError if `text` has digits we still can't parse —
    the caller should add that ingredient to needs_check rather than drop it.
    """
    if text is None:
        return None
    raw = text.strip()
    if not raw:
        return None

    normalized = _expand_unicode_fractions(raw)
    if normalized.lower() in _QUANTITYLESS_PHRASES:
        return None

    mixed_dash = _MIXED_DASH_RE.match(normalized)
    if mixed_dash:
        whole, num, den = mixed_dash.groups()
        value = int(whole) + int(num) / int(den)
        return Quantity(min=value, max=value)

    range_match = _RANGE_RE.match(normalized)
    if range_match:
        left, right = (_parse_number(side) for side in range_match.groups())
        if left is not None and right is not None:
            lo, hi = sorted((left, right))
            return Quantity(min=lo, max=hi)
    else:
        value = _parse_number(normalized)
        if value is not None:
            return Quantity(min=value, max=value)

    if any(ch.isdigit() for ch in normalized):
        raise QuantityParseError(raw)
    return None
