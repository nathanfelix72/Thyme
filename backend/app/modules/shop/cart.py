"""Thyme's own record of the Kroger cart.

Kroger's API can add to a cart but can't read it back, so every add that goes
through Thyme is saved here. The person ends a cart one of two ways:

- Ordered: the cart becomes an order (what budgeting counts as bought), and
  what was bought is added to the pantry.
- Clear: the cart is emptied and nothing is recorded.
"""

from __future__ import annotations

import threading
import time
from uuid import uuid4

from app.modules.settings.store import get_store
from app.modules.shop import stock
from app.modules.shop.schemas import KrogerProduct

# Settings are read, changed and saved whole, so one change at a time.
_lock = threading.Lock()


class CartEmpty(Exception):
    """Nothing to mark as ordered. The message is safe to show to users."""


# (product, quantity, the recipe ingredient it was bought for, if any)
Line = tuple[KrogerProduct, int, str | None]


def _line(product: KrogerProduct, quantity: int, ingredient: str | None, source: str, unknown: bool) -> dict:
    return {
        "id": uuid4().hex,
        "upc": product.upc,
        "name": product.name,
        "brand": product.brand,
        "size": product.size,
        "quantity": quantity,
        "price": product.price,  # each, when it was added
        "source": source,  # "Weekly ad" or the recipe's title
        # Its name in the pantry. Deals have none: one is looked up when ordered.
        "ingredient": ingredient,
        "added_at": time.time(),
        # Kroger didn't say whether it was added: the person should check.
        "unknown": unknown,
    }


def estimated_total(items: list[dict]) -> float:
    """Items without a price count as nothing."""
    return round(sum((i.get("price") or 0) * i.get("quantity", 1) for i in items), 2)


def record(user_id: str, lines: list[Line], source: str, unknown: bool = False) -> None:
    """Save products just sent to Kroger."""
    if not lines:
        return
    with _lock:
        store = get_store()
        settings = store.get(user_id)
        items = list(settings.cart_items or [])
        items += [_line(*line, source, unknown) for line in lines]
        settings.cart_items = items
        store.save(settings)


def items(user_id: str) -> list[dict]:
    return list(get_store().get(user_id).cart_items or [])


def _change(user_id: str, item_id: str, change) -> bool:
    with _lock:
        store = get_store()
        settings = store.get(user_id)
        items = list(settings.cart_items or [])
        found = next((i for i in items if i.get("id") == item_id), None)
        if found is None:
            return False
        settings.cart_items = change(items, found)
        store.save(settings)
        return True


def remove(user_id: str, item_id: str) -> bool:
    return _change(user_id, item_id, lambda items, found: [i for i in items if i is not found])


def confirm(user_id: str, item_id: str) -> bool:
    """The person checked Kroger: it is in their cart."""

    def clear_flag(items: list[dict], found: dict) -> list[dict]:
        found["unknown"] = False
        return items

    return _change(user_id, item_id, clear_flag)


def clear(user_id: str) -> None:
    with _lock:
        store = get_store()
        settings = store.get(user_id)
        settings.cart_items = []
        store.save(settings)


def mark_ordered(user_id: str, actual_total: float | None) -> dict:
    """Turn the whole cart into an order, empty it, and add what was bought to
    the pantry. Without an actual total, the estimate is used."""
    with _lock:
        store = get_store()
        settings = store.get(user_id)
        items = list(settings.cart_items or [])
        if not items:
            raise CartEmpty("Your cart is empty.")
        estimate = estimated_total(items)
        order = {
            "id": uuid4().hex,
            "ordered_at": time.time(),
            "items": items,
            "estimated_total": estimate,
            "actual_total": round(actual_total, 2) if actual_total is not None else estimate,
        }
        settings.cart_orders = [*(settings.cart_orders or []), order]
        settings.cart_items = []
        settings.pantry_items, added, updated = stock.stock_pantry(
            list(settings.pantry_items or []), items
        )
        store.save(settings)
        return {**order, "pantry_added": added, "pantry_updated": updated}
