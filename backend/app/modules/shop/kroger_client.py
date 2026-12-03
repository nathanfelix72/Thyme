"""Kroger public API: OAuth, stores, products and cart add."""

from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.modules.shared import config
from app.modules.shop.schemas import CartItem, KrogerProduct, KrogerStore

API_BASE = "https://api.kroger.com/v1"
AUTH_URL = f"{API_BASE}/connect/oauth2/authorize"
TOKEN_URL = f"{API_BASE}/connect/oauth2/token"
CART_SCOPE = "cart.basic:write"
PRODUCT_SCOPE = "product.compact"
_TIMEOUT = 20.0
_EXPIRY_MARGIN = 60
_MAX_TERM_WORDS = 8
_UPC_RE = re.compile(r"[0-9]{13}")

_lock = threading.Lock()
# (client_id, token, monotonic expiry)
_app_token: tuple[str, str, float] | None = None


class KrogerError(RuntimeError):
    """Kroger call failed. The message is safe to show to users."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class KrogerAuthError(KrogerError):
    """The user has to connect their Kroger account again."""

    def __init__(
        self, message: str = "Reconnect your Kroger account on the Kroger Connection tab of your Profile."
    ) -> None:
        super().__init__(message)


class KrogerCartUnknown(KrogerError):
    """The add may or may not have happened, so retrying could duplicate it."""

    def __init__(self) -> None:
        super().__init__(
            "Kroger didn’t confirm the request. Check your Kroger cart before "
            "trying again, since the items may already be there."
        )


def configured() -> bool:
    return bool(config.KROGER_CLIENT_ID and config.KROGER_CLIENT_SECRET)


def redirect_uri() -> str:
    return config.KROGER_REDIRECT_URI


def build_auth_url(state: str) -> str:
    params = {
        "client_id": config.KROGER_CLIENT_ID,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": CART_SCOPE,
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def _request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    # Upstream bodies are never surfaced: they can echo credentials.
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        raise KrogerError("Could not reach Kroger. Try again shortly.") from exc
    if resp.status_code == 429:
        raise KrogerError("Kroger's request limit was reached. Try again later.")
    if resp.status_code >= 400:
        raise KrogerError(
            f"Kroger rejected the request ({resp.status_code}).",
            status=resp.status_code,
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise KrogerError("Kroger returned an unreadable response.") from exc
    if not isinstance(data, dict):
        raise KrogerError("Kroger returned an unexpected response.")
    return data


def _token_request(data: dict[str, str]) -> dict[str, Any]:
    return _request(
        "POST",
        TOKEN_URL,
        data=data,
        auth=(config.KROGER_CLIENT_ID, config.KROGER_CLIENT_SECRET),
    )


def exchange_code(code: str) -> dict[str, Any]:
    return _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(),
        }
    )


def app_token() -> str:
    """Cached client-credentials token; not tied to any user."""
    global _app_token
    with _lock:
        if (
            _app_token
            and _app_token[0] == config.KROGER_CLIENT_ID
            and time.monotonic() < _app_token[2]
        ):
            return _app_token[1]
        data = _token_request(
            {"grant_type": "client_credentials", "scope": PRODUCT_SCOPE}
        )
        token = data.get("access_token")
        if not token:
            raise KrogerError("Kroger did not return an access token.")
        try:
            lifetime = int(data.get("expires_in") or 0)
        except (TypeError, ValueError):
            lifetime = 0
        expiry = time.monotonic() + max(0, lifetime - _EXPIRY_MARGIN)
        _app_token = (config.KROGER_CLIENT_ID, str(token), expiry)
        return str(token)


def _get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    return _request(
        "GET",
        f"{API_BASE}{path}",
        params=params,
        headers={
            "Authorization": f"Bearer {app_token()}",
            "Accept": "application/json",
        },
    )


def _parse_store(item: Any) -> KrogerStore | None:
    if not isinstance(item, dict) or not item.get("locationId"):
        return None
    address = item.get("address") or {}
    region = f"{address.get('state') or ''} {address.get('zipCode') or ''}".strip()
    parts = [address.get("addressLine1"), address.get("city"), region]
    return KrogerStore(
        location_id=str(item["locationId"]),
        name=str(item.get("name") or item.get("chain") or "Kroger store"),
        address=", ".join(str(p) for p in parts if p),
        zip_code=str(address.get("zipCode") or "").strip() or None,
    )


def search_stores(zip_code: str) -> list[KrogerStore]:
    data = _get(
        "/locations",
        {
            "filter.zipCode.near": zip_code,
            "filter.radiusInMiles": "25",
            "filter.limit": "20",
        },
    )
    stores = (_parse_store(item) for item in data.get("data") or [])
    return [s for s in stores if s]


def get_store_details(location_id: str) -> KrogerStore:
    store = _parse_store(_get(f"/locations/{location_id}").get("data"))
    if not store:
        raise KrogerError("Kroger could not find that store.")
    return store


def _money(value: Any) -> float | None:
    """Kroger uses 0 for 'no price', so only positive numbers count."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    return amount if 0 < amount < float("inf") else None


def _image_url(images: Any) -> str | None:
    best: str | None = None
    for image in images if isinstance(images, list) else []:
        if not isinstance(image, dict):
            continue
        sizes = image.get("sizes")
        urls = {
            str(s.get("size")): str(s.get("url") or "")
            for s in (sizes if isinstance(sizes, list) else [])
            if isinstance(s, dict)
        }
        url = urls.get("medium") or next(iter(urls.values()), "")
        if not url.startswith("https://"):
            continue
        if image.get("perspective") == "front":
            return url
        best = best or url
    return best



def _page_url(path: Any) -> str | None:
    """Kroger's own product page. Only site-relative paths are trusted."""
    if isinstance(path, str) and path.startswith("/") and not path.startswith("//"):
        return f"https://www.kroger.com{path}"
    return None


def _parse_product(item: Any) -> KrogerProduct | None:
    if not isinstance(item, dict):
        return None
    upc = str(item.get("upc") or "")
    name = str(item.get("description") or "").strip()
    if not _UPC_RE.fullmatch(upc) or not name:
        return None
    variants = item.get("items")
    offer = variants[0] if isinstance(variants, list) and variants else {}
    price = offer.get("price") or {}
    fulfillment = offer.get("fulfillment") or {}
    stock = (offer.get("inventory") or {}).get("stockLevel")
    regular = _money(price.get("regular"))
    promo = _money(price.get("promo"))
    return KrogerProduct(
        upc=upc,
        name=name,
        brand=str(item.get("brand") or ""),
        size=str(offer.get("size") or ""),
        price=promo or regular,
        regular_price=regular,
        in_stock=stock in ("HIGH", "LOW") if stock else None,
        pickup=bool(fulfillment.get("curbside")),
        delivery=bool(fulfillment.get("delivery")),
        image_url=_image_url(item.get("images")),
        page_url=_page_url(item.get("productPageURI")),
    )


def search_products(
    term: str, location_id: str, *, limit: int = 10
) -> list[KrogerProduct]:
    """Products at one store. Punctuation is dropped and long terms are cut."""
    words = re.findall(r"[^\W_]+", term)[:_MAX_TERM_WORDS]
    cleaned = " ".join(words)
    if len(cleaned) < 3:
        raise KrogerError("Search for at least 3 letters.")
    data = _get(
        "/products",
        {
            "filter.term": cleaned,
            "filter.locationId": location_id,
            "filter.limit": str(max(1, min(limit, 50))),
        },
    )
    products = (_parse_product(item) for item in data.get("data") or [])
    return [p for p in products if p]


def get_product(upc: str, location_id: str) -> KrogerProduct:
    if not _UPC_RE.fullmatch(upc):
        raise KrogerError("That is not a valid product code.")
    data = _get(f"/products/{upc}", {"filter.locationId": location_id})
    product = _parse_product(data.get("data"))
    if not product:
        raise KrogerError("Kroger could not find that product.")
    return product


def refresh_user_token(refresh_token: str) -> dict[str, Any]:
    """Trade a refresh token for new tokens. Callers must save the new one."""
    try:
        return _token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )
    except KrogerError as exc:
        if exc.status in (400, 401):
            raise KrogerAuthError() from exc
        raise


def add_to_cart(access_token: str, items: list[CartItem]) -> None:
    """Add to the user's real cart. Sent at most once: never retried here."""
    if not items:
        raise KrogerError("There is nothing to add.")
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.request(
                "PUT",
                f"{API_BASE}/cart/add",
                json={"items": [item.model_dump() for item in items]},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # Never connected, so nothing can have been added.
        raise KrogerError("Could not reach Kroger. Nothing was added.") from exc
    except httpx.HTTPError as exc:
        raise KrogerCartUnknown() from exc
    if resp.status_code >= 500:
        raise KrogerCartUnknown()
    if resp.status_code == 401:
        raise KrogerAuthError()
    if not 200 <= resp.status_code < 300:
        raise KrogerError(
            f"Kroger refused the cart request ({resp.status_code}).",
            status=resp.status_code,
        )
