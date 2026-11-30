"""Grocery list / store-order API — Kroger price-check is implemented;
Walmart/Amazon ordering remain stubs below."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.modules.shared.auth import get_current_user_id
from app.modules.shared.schemas import StubStatus
from app.modules.shop import kroger
from app.modules.shop.schemas import KrogerLocation, KrogerLocationListResponse

router = APIRouter(prefix="/api/shop", tags=["shop"])


@router.get("", response_model=StubStatus)
def shop_root() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="Grocery list and store-order adapters will live here.",
    )


@router.get("/kroger/locations", response_model=KrogerLocationListResponse)
def kroger_locations(
    zip_code: str = Query(..., min_length=5, max_length=10),
    _user_id: str = Depends(get_current_user_id),
) -> KrogerLocationListResponse:
    """Nearby Kroger-family stores for a zip code, so the user can pick
    which one their ingredient prices should come from."""
    if not kroger.is_configured():
        raise HTTPException(status_code=400, detail="Kroger API is not configured.")
    try:
        locations = kroger.search_locations(zip_code.strip())
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"Kroger API error: {exc}") from exc
    return KrogerLocationListResponse(
        locations=[KrogerLocation(**loc) for loc in locations]
    )


@router.get("/list", response_model=StubStatus)
def grocery_list() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="TODO: build grocery list from the week plan.",
    )


@router.post("/order", response_model=StubStatus)
def place_order() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="TODO: place orders with Walmart, Amazon, or Sam's Club.",
    )
