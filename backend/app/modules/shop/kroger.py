"""Kroger Products API client — price lookups for ingredients.

Uses the client-credentials OAuth grant (scope `product.compact`), which
only exposes public pricing/location data and needs no per-user Kroger
login — just an app client id/secret registered at developer.kroger.com.
"""

from __future__ import annotations

import base64
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from app.modules.shared import config

_TOKEN_URL = "https://api.kroger.com/v1/connect/oauth2/token"
_API_BASE = "https://api.kroger.com/v1"

_token_cache: dict[str, Any] = {"token": None, "expires_at": 0.0}


class KrogerNotConfigured(RuntimeError):
    """Raised when KROGER_CLIENT_ID/SECRET aren't set."""


def is_configured() -> bool:
    return bool(config.KROGER_CLIENT_ID and config.KROGER_CLIENT_SECRET)


def _get_token() -> str:
    if not is_configured():
        raise KrogerNotConfigured("Kroger API credentials are not configured.")
    now = time.time()
    if _token_cache["token"] and now < _token_cache["expires_at"] - 30:
        return _token_cache["token"]

    credentials = f"{config.KROGER_CLIENT_ID}:{config.KROGER_CLIENT_SECRET}"
    basic = base64.b64encode(credentials.encode()).decode()
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            _TOKEN_URL,
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"grant_type": "client_credentials", "scope": "product.compact"},
        )
    resp.raise_for_status()
    data = resp.json()
    _token_cache["token"] = data["access_token"]
    _token_cache["expires_at"] = now + float(data.get("expires_in", 1800))
    return _token_cache["token"]


def _get(path: str, params: dict[str, Any]) -> dict[str, Any]:
    token = _get_token()
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(
            f"{_API_BASE}{path}",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
    resp.raise_for_status()
    return resp.json()


def search_locations(zip_code: str, limit: int = 5) -> list[dict[str, Any]]:
    """Nearby Kroger-family store locations for a zip code, for the user to
    pick which one their prices should come from."""
    data = _get(
        "/locations",
        {
            "filter.zipCode.near": zip_code,
            "filter.radiusInMiles": 25,
            "filter.limit": limit,
        },
    )
    out = []
    for loc in data.get("data", []):
        address = loc.get("address") or {}
        label_parts = [address.get("addressLine1"), address.get("city"), address.get("state")]
        out.append(
            {
                "location_id": loc.get("locationId"),
                "name": loc.get("name") or loc.get("chain"),
                "address": ", ".join(p for p in label_parts if p),
            }
        )
    return out


def _front_image_url(product: dict[str, Any]) -> str | None:
    for image in product.get("images") or []:
        if image.get("perspective") == "front":
            sizes = image.get("sizes") or []
            if sizes:
                return sizes[0].get("url")
    return None


def search_products(term: str, location_id: str, limit: int = 5) -> list[dict[str, Any]]:
    """Priced product matches for a search term at one store location."""
    data = _get(
        "/products",
        {
            "filter.term": term,
            "filter.locationId": location_id,
            "filter.limit": limit,
        },
    )
    search_link = f"https://www.kroger.com/search?{urlencode({'query': term})}"
    out = []
    for product in data.get("data", []):
        items = product.get("items") or [{}]
        item = items[0]
        price = item.get("price") or {}
        page_uri = product.get("productPageURI")
        store_link = f"https://www.kroger.com{page_uri}" if page_uri else search_link
        out.append(
            {
                "product_id": product.get("productId"),
                "description": product.get("description"),
                "size": item.get("size"),
                "regular_price": price.get("regular"),
                "promo_price": price.get("promo"),
                "image_url": _front_image_url(product),
                "store_link": store_link,
            }
        )
    return out
