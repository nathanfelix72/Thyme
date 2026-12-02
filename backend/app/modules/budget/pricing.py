"""Kroger price lookups for budgeting: price selection + a 24h cache.

The cache is in-process (per API worker, cleared on restart) and keyed by
(ingredient_id, store location). It holds the raw Kroger matches so the
"cheapest" rule can change without invalidating anything. Successful empty
results are cached (no point re-asking for something Kroger doesn't sell);
HTTP errors are never cached — the exception propagates to the caller.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from app.modules.shop import kroger

CACHE_TTL_SECONDS = 24 * 60 * 60

_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()


def _now() -> float:
    return time.time()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def effective_price(match: dict[str, Any]) -> float | None:
    """promo_price if it's > 0, else regular_price if > 0, else None."""
    promo = match.get("promo_price")
    if promo is not None and promo > 0:
        return float(promo)
    regular = match.get("regular_price")
    if regular is not None and regular > 0:
        return float(regular)
    return None


def is_on_sale(match: dict[str, Any]) -> bool:
    promo = match.get("promo_price")
    regular = match.get("regular_price")
    if promo is None or promo <= 0:
        return False
    return regular is None or promo < regular


def cheapest_match(matches: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The match with the lowest effective (full package) price; first wins ties."""
    best: dict[str, Any] | None = None
    best_price: float | None = None
    for match in matches:
        price = effective_price(match)
        if price is None:
            continue
        if best_price is None or price < best_price:
            best, best_price = match, price
    return best


def lookup_matches(ingredient_id: str, term: str, location_id: str) -> list[dict[str, Any]]:
    """Kroger matches for an ingredient at a store, cached for 24 hours.

    Raises whatever kroger.search_products raises (httpx errors,
    KrogerNotConfigured); nothing is cached in that case.
    """
    key = (ingredient_id, location_id)
    with _lock:
        hit = _cache.get(key)
        if hit and _now() - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
    matches = kroger.search_products(term, location_id)
    with _lock:
        _cache[key] = (_now(), matches)
    return matches
