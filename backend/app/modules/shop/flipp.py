"""This week's grocery flyer from Flipp.

Flipp has no public API. These are the endpoints its own website calls, so
they may change without notice. To keep traffic low, each flyer is fetched
once (a few calls at a time) and saved to disk until it expires.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.modules.shared import config
from app.modules.shop.schemas import FlyerLayout, SaleItem, WeeklyAd

logger = logging.getLogger(__name__)

FLYERS_API = "https://flyers-ng.flippback.com/api/flipp"
ITEMS_API = "https://backflipp.wishabi.com/flipp/items"
_TIMEOUT = 20.0
_DETAIL_WORKERS = 6
_DEFAULT_CHAIN = "kroger"
# display_type 1 is a product; 5 is a section banner like "BAKERY".
PRODUCT_TYPE = 1
_NUMBER_RE = re.compile(r"[0-9]+(\.[0-9]+)?")
# "2/" in "2/$10", or "5 for" in "5 for $5".
_MULTI_RE = re.compile(r"^\s*([0-9]{1,2})\s*(/|for\b)", re.IGNORECASE)

_RETRY_SECONDS = 30 * 60
# How long the chosen flyer for a store is reused before asking Flipp which
# ad is current again. Ads change weekly; never reused past the ad's end.
_FLYER_LIST_SECONDS = 6 * 60 * 60

_lock = threading.Lock()
# One fetch per flyer, even if several requests arrive at once.
_flyer_locks: dict[int, threading.Lock] = {}
_memory: dict[int, "_Flyer"] = {}
# (zip, store name) -> (the chosen flyer, when it was fetched).
_chosen: dict[tuple[str, str], tuple[dict[str, Any], datetime]] = {}


class FlippError(RuntimeError):
    """Flipp call failed. The message is safe to show to users."""


def _sid() -> str:
    # Flipp's site sends a random session id; it is not a credential.
    return "".join(random.choices("0123456789", k=16))


def get_json(
    url: str,
    params: dict[str, str] | None = None,
    *,
    client: httpx.Client | None = None,
) -> Any:
    """GET as JSON. Pass a shared client for many calls: a new client sets up
    a new connection each time, which is about 10x slower."""
    query = {**(params or {}), "sid": _sid()}
    try:
        if client is not None:
            resp = client.get(url, params=query)
        else:
            with httpx.Client(timeout=_TIMEOUT) as own:
                resp = own.get(url, params=query)
    except httpx.HTTPError as exc:
        raise FlippError("Could not reach Flipp. Try again shortly.") from exc
    if resp.status_code >= 400:
        raise FlippError(f"Flipp rejected the request ({resp.status_code}).")
    try:
        return resp.json()
    except ValueError as exc:
        raise FlippError("Flipp returned an unreadable response.") from exc


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _number(value: Any) -> float | None:
    text = _text(value)
    return float(text) if _NUMBER_RE.fullmatch(text) else None


def zip_from_address(address: str) -> str | None:
    """The last 5-digit group in a store address, e.g. '... OH 45202'."""
    found = re.findall(r"\b[0-9]{5}\b", address or "")
    return found[-1] if found else None


def _pick_flyer(
    flyers: list[Any], store_name: str, now: datetime
) -> dict[str, Any] | None:
    """The current "Weekly Ad" of the store's chain, newest first."""
    current = []
    for flyer in flyers:
        if not isinstance(flyer, dict) or flyer.get("name") != "Weekly Ad":
            continue
        start, end = _when(flyer.get("valid_from")), _when(flyer.get("valid_to"))
        if start and end and start <= now <= end:
            current.append(flyer)

    def merchant(flyer: dict[str, Any]) -> str:
        return str(flyer.get("merchant") or "").lower()

    # Kroger-family chains (Ralphs, Smith's, ...) each have their own flyer,
    # so match the merchant against the saved store's name first.
    store = store_name.lower()
    own = [f for f in current if merchant(f) and merchant(f) in store]
    chosen = own or [f for f in current if merchant(f) == _DEFAULT_CHAIN]
    if not chosen:
        return None
    return max(chosen, key=lambda f: _when(f.get("valid_from")))


def _parse_item(item: Any, detail: dict[str, Any] | None) -> SaleItem | None:
    """Combine a flyer item with its detail record, when there is one.

    The flyer list only has a bare number ("10.0" for "2/$10"), so a price
    is only shown as a single-item price when the detail confirms it.
    """
    if not isinstance(item, dict) or item.get("display_type") != PRODUCT_TYPE:
        return None
    name = _text(item.get("name"))
    if not name:
        return None
    image = str(item.get("cutout_image_url") or "")
    sale = SaleItem(
        id=int(item["id"]),
        name=name,
        brand=_text(item.get("brand")),
        ad_price=_number(item.get("price")),
        image_url=image if image.startswith("https://") else None,
    )
    if detail is None:
        return sale

    sale.has_details = True
    sale.ad_price = _number(detail.get("current_price")) or sale.ad_price
    pre = _text(detail.get("pre_price_text"))
    multi = _MULTI_RE.match(pre)
    sale.quantity = int(multi.group(1)) if multi else 1
    if sale.ad_price is not None and sale.quantity > 1:
        sale.price = round(sale.ad_price / sale.quantity, 2)
    elif sale.ad_price is not None and not pre:
        sale.price = sale.ad_price
    story = _text(detail.get("sale_story"))
    deal = [pre if pre and not multi else "", _text(detail.get("price_text"))]
    if story and story.upper() != "FINAL COST":
        deal.append(story)
    sale.deal = " · ".join(d for d in deal if d)
    sale.details = _text(detail.get("description"))
    sale.fine_print = _text(detail.get("disclaimer_text"))
    return sale


_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_N = r"(\d{1,2}|" + "|".join(_WORD_NUMBERS) + r")"
_BOGO_RE = re.compile(rf"\bbuy\s+{_N}\s*,?\s*get\s+{_N}\s+free", re.IGNORECASE)
_OR_MORE_RE = re.compile(rf"\bbuy\s+(?:any\s+)?{_N}\s+or\s+more\b", re.IGNORECASE)
_WHEN_BUY_RE = re.compile(rf"^\s*when\s+you\s+buy\s+{_N}\b", re.IGNORECASE)
_LIMIT_RE = re.compile(rf"\blimit\s+{_N}\b", re.IGNORECASE)


def _count(word: str) -> int:
    return int(word) if word.isdigit() else _WORD_NUMBERS[word.lower()]


_BUNDLE_RE = re.compile(
    r"same transaction|in (one|a single) transaction|when you spend|mix (&|and) match",
    re.IGNORECASE,
)


def deal_terms(item: SaleItem) -> SaleItem:
    """A copy of the item with the conditions its ad text states.

    Read at answer time rather than saved, so flyers saved before these
    fields existed get them too.
    """
    text = " ".join([item.deal, item.fine_print, item.details])
    minimum: int | None = None
    if item.quantity and item.quantity > 1:
        minimum = item.quantity
    elif bogo := _BOGO_RE.search(text):
        minimum = _count(bogo.group(1)) + _count(bogo.group(2))
    elif more := _OR_MORE_RE.search(text):
        minimum = _count(more.group(1))
    elif when := _WHEN_BUY_RE.match(item.deal):
        minimum = _count(when.group(1))
    limit = _LIMIT_RE.search(text)
    return item.model_copy(
        update={
            "coupon": "digital coupon" in text.lower(),
            "min_quantity": minimum if minimum and minimum > 1 else None,
            "limit": _count(limit.group(1)) if limit else None,
            "may_have_conditions": "*" in item.deal and minimum is None
            and not item.fine_print,
            # "Same transaction" with no count of this item: a bundle across
            # items. With a count it is just "buy 2+" (DiGiorno).
            "bundle": minimum is None and bool(_BUNDLE_RE.search(text)),
        }
    )


def _detail(item_id: int, client: httpx.Client) -> dict[str, Any] | None:
    try:
        data = get_json(f"{ITEMS_API}/{item_id}", client=client)
    except FlippError:
        return None
    detail = data.get("item") if isinstance(data, dict) else None
    return detail if isinstance(detail, dict) else None


def _cache_dir() -> Path:
    return Path(config.DATA_DIR) / "flipp"


def _read_cache(flyer_id: int) -> list[SaleItem] | None:
    path = _cache_dir() / f"{flyer_id}.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return [SaleItem(**i) for i in saved["items"]]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(flyer_id: int, valid_to: str, items: list[SaleItem]) -> None:
    folder = _cache_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _prune(folder)
        payload = {"valid_to": valid_to, "items": [i.model_dump() for i in items]}
        (folder / f"{flyer_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        logger.warning("could not save flyer %s", flyer_id, exc_info=True)


def _prune(folder: Path) -> None:
    """Drop saved flyers that have expired."""
    now = datetime.now(timezone.utc)
    for path in folder.glob("*.json"):
        try:
            end = _when(json.loads(path.read_text(encoding="utf-8")).get("valid_to"))
        except (OSError, ValueError, AttributeError):
            end = None
        if end is None or end < now:
            path.unlink(missing_ok=True)


@dataclass
class _Flyer:
    """What is known about one flyer so far."""

    products: list[dict[str, Any]] = field(default_factory=list)
    items: list[SaleItem] = field(default_factory=list)
    complete: bool = False
    fetching: bool = False
    last_attempt: float = 0.0


def _spawn(target: Callable[[], None]) -> None:
    threading.Thread(target=target, daemon=True).start()


def _fill_details(state: _Flyer, flyer_id: int, valid_to: str) -> None:
    """Fetch missing item details in the background, swapping each in."""
    with _lock:
        todo = [
            (pos, raw)
            for pos, (raw, item) in enumerate(zip(state.products, state.items))
            if not item.has_details
        ]

    def fetch(job: tuple[int, dict[str, Any]]) -> None:
        pos, raw = job
        detail = _detail(int(raw["id"]), client)
        if detail is not None:
            parsed = _parse_item(raw, detail)
            if parsed:
                with _lock:
                    state.items[pos] = parsed

    try:
        # A few calls at a time, to stay polite to an unofficial API.
        limits = httpx.Limits(max_connections=_DETAIL_WORKERS)
        with (
            httpx.Client(timeout=_TIMEOUT, limits=limits) as client,
            ThreadPoolExecutor(max_workers=_DETAIL_WORKERS) as pool,
        ):
            list(pool.map(fetch, todo))
    finally:
        with _lock:
            state.fetching = False
            state.last_attempt = time.monotonic()
            state.complete = all(i.has_details for i in state.items)
            items = list(state.items)
        # Only save a complete copy; missing details are retried later.
        if state.complete:
            _write_cache(flyer_id, valid_to, items)


def _flyer_items(
    flyer_id: int, valid_to: str
) -> tuple[list[SaleItem], bool, bool]:
    """The flyer's items so far, whether every item has its details, and
    whether details are still being fetched.

    The first request gets the basic list at once; details fill in behind it.
    """
    with _lock:
        flyer_lock = _flyer_locks.setdefault(flyer_id, threading.Lock())
    with flyer_lock:
        state = _memory.get(flyer_id)
        if state is None:
            saved = _read_cache(flyer_id)
            if saved is not None:
                state = _Flyer(items=saved, complete=True)
            else:
                raw = get_json(
                    f"{FLYERS_API}/flyers/{flyer_id}/flyer_items", {"locale": "en-us"}
                )
                products = [
                    i for i in (raw if isinstance(raw, list) else [])
                    if isinstance(i, dict)
                    and i.get("display_type") == PRODUCT_TYPE
                    and _text(i.get("name"))
                ]
                state = _Flyer(
                    products=products,
                    items=[s for p in products if (s := _parse_item(p, None))],
                )
            _memory[flyer_id] = state
        with _lock:
            due = state.last_attempt == 0.0 or (
                time.monotonic() >= state.last_attempt + _RETRY_SECONDS
            )
            start = not state.complete and not state.fetching and due
            if start:
                state.fetching = True
            snapshot = (list(state.items), state.complete, state.fetching)
    if start:
        _spawn(lambda: _fill_details(state, flyer_id, valid_to))
    return snapshot


def _current_flyer(zip_code: str, store_name: str) -> dict[str, Any]:
    """The store's current weekly ad, asking Flipp at most every few hours.

    A saved choice is reused until it is _FLYER_LIST_SECONDS old or the ad
    ends, whichever is first. If Flipp can't be reached, a saved choice
    whose ad hasn't ended is used instead. "No ad" is never saved, so a new
    ad shows up as soon as Flipp has it.
    """
    key = (zip_code, store_name.casefold())
    now = datetime.now(timezone.utc)
    with _lock:
        saved = _chosen.get(key)
    if saved is not None:
        flyer, fetched = saved
        end = _when(flyer.get("valid_to"))
        if end is None or now > end:
            saved = None  # that ad is over
        elif (now - fetched).total_seconds() < _FLYER_LIST_SECONDS:
            return flyer
    try:
        data = get_json(f"{FLYERS_API}/data", {"locale": "en-us", "postal_code": zip_code})
    except FlippError:
        if saved is not None:
            return saved[0]
        raise
    flyers = data.get("flyers") if isinstance(data, dict) else None
    flyer = _pick_flyer(flyers or [], store_name, now)
    if not flyer:
        raise FlippError("No weekly ad was found for your store this week.")
    with _lock:
        _chosen[key] = (flyer, now)
    return flyer


def weekly_ad(zip_code: str, store_name: str) -> WeeklyAd:
    flyer = _current_flyer(zip_code, store_name)
    valid_to = str(flyer.get("valid_to") or "")
    items, complete, loading = _flyer_items(int(flyer["id"]), valid_to)
    return _ad(flyer, items, complete, loading)


def saved_ad(zip_code: str, store_name: str) -> WeeklyAd | None:
    """This week's ad from what is already saved, with every item's details.

    Never calls Flipp and never starts background work, so it is safe
    where nothing should wait or cost anything (starting an order). None
    when the store's current ad hasn't been loaded since the server
    started, has ended, or is missing item details.
    """
    with _lock:
        saved = _chosen.get((zip_code, store_name.casefold()))
    if saved is None:
        return None
    flyer = saved[0]
    end = _when(flyer.get("valid_to"))
    if end is None or datetime.now(timezone.utc) > end:
        return None
    flyer_id = int(flyer["id"])
    with _lock:
        state = _memory.get(flyer_id)
        items = list(state.items) if state is not None and state.complete else None
    if items is None:
        items = _read_cache(flyer_id)  # only complete flyers are saved
    if items is None:
        return None
    return _ad(flyer, items, complete=True, loading=False)


def _ad(flyer: dict[str, Any], items: list[SaleItem], complete: bool, loading: bool) -> WeeklyAd:
    return WeeklyAd(
        flyer_id=int(flyer["id"]),
        merchant=str(flyer.get("merchant") or ""),
        valid_from=str(flyer.get("valid_from") or ""),
        valid_to=str(flyer.get("valid_to") or ""),
        complete=complete,
        loading=loading,
        items=[deal_terms(i) for i in items],
        layout=_layout(flyer),
    )


def _layout(flyer: dict[str, Any]) -> FlyerLayout | None:
    """Where this flyer's page images are, when Flipp says."""
    path = str(flyer.get("path") or "")
    resolutions = flyer.get("resolutions")
    if not re.fullmatch(r"flyers/[0-9a-f-]+/", path) or not isinstance(resolutions, list):
        return None
    try:
        return FlyerLayout(
            path=path,
            width=float(flyer["width"]),
            height=float(flyer["height"]),
            resolutions=[float(r) for r in resolutions],
        )
    except (KeyError, TypeError, ValueError):
        return None
