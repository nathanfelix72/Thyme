"""Stocking the pantry from an order: what each bought item is called there,
how much was bought, and how that adds to what's already on hand."""

from __future__ import annotations

import logging
import re
from uuid import uuid4

from app.modules.shop.catalog import _NEED_UNITS, parse_quantity

logger = logging.getLogger(__name__)

# Words a product name can end with after the food itself ("Cheddar Cheese Block").
_PACKAGING = {
    "block", "bag", "bags", "can", "cans", "jar", "bottle", "bottles", "box", "carton",
    "container", "pack", "package", "tub", "loaf", "bunch", "pouch", "packet", "tray",
}
_AMOUNT_RE = re.compile(r"^\s*([\d.\s/½⅓⅔¼¾⅛-]+?)\s*([a-zA-Z][a-zA-Z .]*?)?\.?\s*$")


def _words(text: str) -> list[str]:
    """Lowercase words with plurals folded, so "tomatoes" matches "tomato"."""
    out = []
    for word in re.findall(r"[a-z]+", text.casefold()):
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith(("ches", "shes", "xes", "oes")):
            word = word[:-2]
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


# --- amounts ---


def _parse(text: str | None) -> tuple[float, str, str, float] | None:
    """'2 lb' -> (2, 'lb', 'weight', 16). A bare number is a count."""
    match = _AMOUNT_RE.match(text or "")
    if not match:
        return None
    number = parse_quantity(match.group(1))
    if number is None or number <= 0:
        return None
    unit = (match.group(2) or "").strip().casefold()
    if not unit:
        return number, "", "count", 1.0
    known = _NEED_UNITS.get(unit) or _NEED_UNITS.get(unit.removesuffix("s"))
    if known is None:
        return None
    return number, unit, known[0], known[1]


def _plain(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".") or "0"


def bought_amount(size: str, quantity: int) -> str:
    """'2 gal' for two 1 gal jugs. Sizes that can't be read stay as written."""
    size = (size or "").strip()
    parsed = _parse(size)
    if parsed:
        number, unit, _, _ = parsed
        return f"{_plain(number * quantity)} {unit}".strip()
    if not size:
        return str(quantity)
    return size if quantity == 1 else f"{quantity} × {size}"


def add_amounts(have: str | None, bought: str) -> str:
    """Add up when the units can be converted, in the pantry's own unit.
    Otherwise keep both, so nothing the person wrote is lost."""
    if not (have or "").strip():
        return bought
    old, new = _parse(have), _parse(bought)
    if old and new and old[2] == new[2] and (old[2] != "count" or old[1] == new[1]):
        total = old[0] + new[0] * new[3] / old[3]
        return f"{_plain(total)} {old[1]}".strip()
    return f"{have.strip()} + {bought}"


# --- names ---


def _ingredient_phrases() -> list[tuple[list[str], str]]:
    """(words, name) for every ingredient name and alias without numbers in it."""
    from app.modules.ingredients.service import list_ingredients

    phrases = []
    for entry in list_ingredients():
        for name in (entry.id.replace("_", " "), *entry.aliases):
            if not re.search(r"\d", name) and len(name.split()) <= 4:
                words = _words(name)
                if words:
                    phrases.append((words, name.strip().casefold()))
    return phrases


def deal_ingredient(product_name: str, phrases: list[tuple[list[str], str]]) -> str | None:
    """The longest ingredient the product name ends with, ignoring packaging
    words: "Kroger Shredded Mozzarella Cheese" -> "mozzarella cheese", while
    "Lay's Potato Chips" is not "potato"."""
    words = _words(product_name)
    while words and words[-1] in _PACKAGING:
        words.pop()
    best: tuple[int, str] | None = None
    for phrase, name in phrases:
        n = len(phrase)
        if n <= len(words) and words[-n:] == phrase and (best is None or n > best[0]):
            best = (n, name)
    return best[1] if best else None


# --- the pantry ---


def stock_pantry(pantry: list[dict], bought: list[dict]) -> tuple[list[dict], int, int]:
    """Add an order's items to the pantry. Returns (pantry, added, updated)."""
    try:
        phrases = _ingredient_phrases() if any(not b.get("ingredient") for b in bought) else []
    except Exception:  # noqa: BLE001 — names fall back to the product's
        logger.warning("ingredient table unavailable; using product names", exc_info=True)
        phrases = []
    items = [dict(item) for item in pantry]
    added = updated = 0
    touched: set[str] = set()
    for line in bought:
        name = (
            line.get("ingredient")
            or deal_ingredient(line.get("name", ""), phrases)
            or " ".join(x for x in (line.get("brand"), line.get("name")) if x)
        ).strip()[:120]
        if not name:
            continue
        amount = bought_amount(line.get("size", ""), int(line.get("quantity") or 1))
        key = _words(name)
        found = next(
            (i for i in items if i.get("kind") != "leftover" and _words(i.get("name", "")) == key),
            None,
        )
        if found is None:
            found = {"id": str(uuid4()), "name": name, "quantity": amount, "category": None}
            items.append(found)
            added += 1
        else:
            found["quantity"] = add_amounts(found.get("quantity"), amount)[:80]
            if found["id"] not in touched:
                updated += 1
        touched.add(found["id"])
    return items, added, updated
