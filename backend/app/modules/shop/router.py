"""Grocery list / store-order stubs. Kroger lives in kroger_router and
order_router; Walmart/Amazon ordering remain stubs below."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.modules.settings.store import get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.schemas import StubStatus
from app.modules.shop import flipp, flyer_offers, orders, sale_match, sale_products
from app.modules.shop.kroger_client import KrogerAuthError, KrogerError
from app.modules.shop.runs import Conflict
from app.modules.shop.schemas import (
    AddProduct,
    CartResult,
    DealProducts,
    KrogerStore,
    SaleMatches,
    WeeklyAd,
)

router = APIRouter(prefix="/api/shop", tags=["shop"])


@router.get("/weekly-ad", response_model=WeeklyAd)
def weekly_ad(user_id: str = Depends(get_current_user_id)) -> WeeklyAd:
    """This week's ad for the store chosen on the Kroger Connection tab,
    with the Kroger product for each item once the details are in."""
    ad = _weekly_ad(user_id)
    if ad.store and not ad.loading:
        # Sizes and brands come with the details, so wait for those.
        ad.products, ad.products_loading = sale_products.products_for_ad(
            ad.store.location_id, ad
        )
        ad.savings = sale_products.savings_by_item(ad.items, ad.products)
    ad.offers, ad.offers_loading = flyer_offers.offers_for(user_id, ad)
    return ad


@router.get("/sale-matches", response_model=SaleMatches)
def sale_matches(user_id: str = Depends(get_current_user_id)) -> SaleMatches:
    """Which of this week's ad items match ingredients in the user's recipes,
    and the Kroger products for those deals."""
    ad = _weekly_ad(user_id)
    result = sale_match.sale_matches(user_id, ad)
    if ad.store:
        result.products, result.products_loading = sale_products.products_for(
            ad.store.location_id, ad, result.matches
        )
        result.recipes = sale_match.rank_by_savings(
            result.recipes,
            sale_products.deal_savings(result.matches, result.products),
        )
    return result


@router.get("/deals/{item_id}/products", response_model=DealProducts)
def deal_products(
    item_id: int, q: str | None = None, user_id: str = Depends(get_current_user_id)
) -> DealProducts:
    """Products at the user's store for one deal, to pick from: those the
    tile names that fit the deal, or a search of the shopper's own."""
    ad = _weekly_ad(user_id)
    item = next((i for i in ad.items if i.id == item_id), None)
    if item is None or ad.store is None:
        raise HTTPException(status_code=404, detail="That deal isn’t in this week’s ad.")
    if q is not None and len(q.strip()) < 3:
        raise HTTPException(status_code=400, detail="Search for at least 3 letters.")
    try:
        found = sale_products.shop_choices(item, ad.store.location_id, q)
    except KrogerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return DealProducts(products=found)


@router.post("/cart", response_model=CartResult)
def add_to_cart(body: AddProduct, user_id: str = Depends(get_current_user_id)) -> CartResult:
    """Add one picked product to the user's Kroger cart, at most once."""
    saved = get_store().get(user_id).kroger_store
    if not saved:
        raise HTTPException(
            status_code=400,
            detail="Choose a store on the Kroger Connection tab of your Profile.",
        )
    try:
        done = orders.add_product(
            user_id, KrogerStore(**saved).location_id, body.upc, body.quantity, body.modality
        )
    except (Conflict, KrogerAuthError) as exc:
        # Not 401: that would look like being signed out of Thyme.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KrogerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return CartResult(added=done.added, unknown=done.unknown, message=done.message)


def _weekly_ad(user_id: str) -> WeeklyAd:
    saved = get_store().get(user_id).kroger_store
    store = KrogerStore(**saved) if saved else None
    zip_code = flipp.zip_from_address(store.address) if store else None
    if not store or not zip_code:
        raise HTTPException(
            status_code=400,
            detail="Choose a store on the Kroger Connection tab of your Profile.",
        )
    try:
        ad = flipp.weekly_ad(zip_code, store.name)
    except flipp.FlippError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    ad.store = store
    return ad


@router.get("", response_model=StubStatus)
def shop_root() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="Grocery list and store-order adapters will live here.",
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
