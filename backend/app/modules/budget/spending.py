"""What was actually spent: the carts the person marked as ordered.

Orders are saved by the Cart page (shop/cart.py) on the user's settings. An order
belongs to the week of the day it was marked, in the person's time zone, and counts
its actual total, which starts at the estimate.

What's still in the cart is about to be spent, so the current week also shows its
estimate, kept apart from what was actually spent.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.budget import planning
from app.modules.budget.store import get_budget_store
from app.modules.settings.store import get_store  # read-only use
from app.modules.shop import cart


def week_bounds(start: date | None) -> tuple[date, date]:
    """[Sunday, next Sunday), the same weeks as the Plan and Budget pages."""
    anchor = start or date.today()
    week_start = anchor - timedelta(days=(anchor.weekday() + 1) % 7)
    return week_start, week_start + timedelta(days=7)


def week_spending(user_id: str, start: date | None, timezone_name: str) -> dict[str, Any]:
    zone = ZoneInfo(timezone_name)
    week_start, week_end = week_bounds(start)
    settings = get_store().get(user_id)
    orders = []
    for order in settings.cart_orders or []:
        day = datetime.fromtimestamp(order.get("ordered_at", 0), zone).date()
        if week_start <= day < week_end:
            orders.append({
                "id": order.get("id", ""),
                "ordered_on": day.isoformat(),
                "item_count": sum(i.get("quantity", 1) for i in order.get("items", [])),
                "estimated_total": order.get("estimated_total", 0.0),
                "actual_total": order.get("actual_total", 0.0),
            })
    orders.sort(key=lambda o: o["ordered_on"])
    spent = round(sum(o["actual_total"] for o in orders), 2)
    today = datetime.now(zone).date()
    cart_items = (settings.cart_items or []) if week_start <= today < week_end else []
    in_cart = cart.estimated_total(cart_items)
    budget = planning.weekly_budget(get_budget_store().get(user_id))
    return {
        "week_start": week_start.isoformat(),
        "week_end": (week_end - timedelta(days=1)).isoformat(),
        "spent": spent,
        # Only for the current week: the cart's estimate, not yet bought.
        "in_cart": in_cart,
        "in_cart_items": sum(i.get("quantity", 1) for i in cart_items),
        "budget": round(budget, 2) if budget else None,
        # After what's spent and what's in the cart.
        "left": round(budget - spent - in_cart, 2) if budget else None,
        "orders": orders,
    }
