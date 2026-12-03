"""Kroger price lookups for budgeting: price selection + a 24h cache.

The cache is in-process (per API worker, cleared on restart) and keyed by
(ingredient_id, store location). It holds the raw Kroger matches so the
"cheapest" rule can change without invalidating anything. Successful empty
results are cached (no point re-asking for something Kroger doesn't sell);
errors are never cached — the KrogerError propagates to the caller.

Prices come from shop/kroger_client.search_products, the same call the ingredient
price check and the shopping agent use, so all three agree. Products are turned
into plain dicts (see _as_match) so the selection rules below stay unchanged.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from app.modules.shop import kroger_client
from app.modules.shop.schemas import KrogerProduct

CACHE_TTL_SECONDS = 24 * 60 * 60

# Same breadth as the ingredient price check (ingredients/router.py).
MATCHES_PER_LOOKUP = 5

_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()


def _now() -> float:
    return time.time()


def _as_match(product: KrogerProduct) -> dict[str, Any]:
    """A Kroger product as the match dict the rules below work on. A promo price is
    only reported when it beats the regular price (as ingredients/router.py does)."""
    return {
        "product_id": product.upc,
        "description": product.name,
        "size": product.size or None,
        "regular_price": product.regular_price,
        "promo_price": product.price if product.price != product.regular_price else None,
    }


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


def is_cached(ingredient_id: str, location_id: str) -> bool:
    """True when lookup_matches would answer from the cache (no Kroger request)."""
    with _lock:
        hit = _cache.get((ingredient_id, location_id))
        return bool(hit and _now() - hit[0] < CACHE_TTL_SECONDS)


def lookup_matches(ingredient_id: str, term: str, location_id: str) -> list[dict[str, Any]]:
    """Kroger matches for an ingredient at a store, cached for 24 hours.

    Raises kroger_client.KrogerError (not configured, unreachable, rate limited, term
    too short); nothing is cached in that case.
    """
    key = (ingredient_id, location_id)
    with _lock:
        hit = _cache.get(key)
        if hit and _now() - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
    matches = [
        _as_match(p)
        for p in kroger_client.search_products(term, location_id, limit=MATCHES_PER_LOOKUP)
    ]
    with _lock:
        _cache[key] = (_now(), matches)
    return matches
