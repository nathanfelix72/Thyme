"""Kroger price lookups for budgeting: price selection + a 24h cache.

The cache is kept in memory and saved to the data folder (kroger_prices.json),
so a restart doesn't start every price over: a Kroger search takes 2-3 s. It's
keyed by (ingredient_id, store location). It holds the raw Kroger matches so the
"cheapest" rule can change without invalidating anything. Successful empty
results are cached (no point re-asking for something Kroger doesn't sell);
errors are never cached — the KrogerError propagates to the caller.

Prices come from shop/kroger_client.search_products, the same call the ingredient
price check and the shopping agent use, so all three agree. Products are turned
into plain dicts (see _as_match) so the selection rules below stay unchanged.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from app.modules.shared import config
from app.modules.shop import kroger_client
from app.modules.shop.schemas import KrogerProduct

CACHE_TTL_SECONDS = 24 * 60 * 60

# Same breadth as the ingredient price check (ingredients/router.py).
MATCHES_PER_LOOKUP = 5

_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]]]] = {}
_lock = threading.Lock()
log = logging.getLogger(__name__)

SAVE_AFTER_SECONDS = 2.0  # new prices are saved this long after they arrive, together
_persist = True  # tests keep the cache in memory only
_loaded = False
_saving: threading.Timer | None = None


def _path():
    return config.DATA_DIR / "kroger_prices.json"


def _load() -> None:
    """The saved prices that are still fresh, once. Lock held."""
    global _loaded
    if _loaded or not _persist:
        return
    _loaded = True
    try:
        saved = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    now = _now()
    for row in saved if isinstance(saved, list) else []:
        try:
            key, at, matches = (str(row[0]), str(row[1])), float(row[2]), list(row[3])
        except (TypeError, ValueError, IndexError):
            continue
        if now - at < CACHE_TTL_SECONDS and key not in _cache:
            _cache[key] = (at, matches)


def _save_soon() -> None:
    """Save the cache shortly, once for a burst of new prices. Lock held."""
    global _saving
    if not _persist or _saving is not None:
        return
    _saving = threading.Timer(SAVE_AFTER_SECONDS, _save)
    _saving.daemon = True
    _saving.start()


def _save() -> None:
    global _saving
    with _lock:
        _saving = None
        now = _now()
        rows = [[k[0], k[1], at, matches] for k, (at, matches) in _cache.items()
                if now - at < CACHE_TTL_SECONDS]
    try:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".tmp")
        part.write_text(json.dumps(rows), encoding="utf-8")
        part.replace(path)
    except OSError:
        log.warning("could not save Kroger prices", exc_info=True)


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
    """Forget every price, including the saved ones not loaded yet."""
    global _loaded
    with _lock:
        _cache.clear()
        _loaded = True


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
        _load()
        hit = _cache.get((ingredient_id, location_id))
        return bool(hit and _now() - hit[0] < CACHE_TTL_SECONDS)


def lookup_matches(ingredient_id: str, term: str, location_id: str) -> list[dict[str, Any]]:
    """Kroger matches for an ingredient at a store, cached for 24 hours.

    Raises kroger_client.KrogerError (not configured, unreachable, rate limited, term
    too short); nothing is cached in that case.
    """
    key = (ingredient_id, location_id)
    with _lock:
        _load()
        hit = _cache.get(key)
        if hit and _now() - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
    matches = [
        _as_match(p)
        for p in kroger_client.search_products(term, location_id, limit=MATCHES_PER_LOOKUP)
    ]
    with _lock:
        _cache[key] = (_now(), matches)
        _save_soon()
    return matches
