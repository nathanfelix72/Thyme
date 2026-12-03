"""The person's Thyme cart: what they've added to Kroger, until ordered or cleared."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field

from app.modules.shared.auth import get_current_user_id
from app.modules.shop import cart

router = APIRouter(prefix="/api/cart", tags=["cart"])

ItemId = Path(pattern=r"^[0-9a-f]{32}$")


class CartLine(BaseModel):
    id: str
    upc: str
    name: str
    brand: str = ""
    size: str = ""
    quantity: int
    price: float | None = None
    source: str = ""
    ingredient: str | None = None
    added_at: float
    unknown: bool = False


class CartView(BaseModel):
    items: list[CartLine]
    estimated_total: float


class MarkOrdered(BaseModel):
    # What was actually paid. Left out, the estimate is used.
    actual_total: float | None = Field(default=None, ge=0, le=100_000)


class OrderView(BaseModel):
    id: str
    ordered_at: float
    items: list[CartLine]
    estimated_total: float
    actual_total: float
    # What marking it ordered did to the pantry.
    pantry_added: int = 0
    pantry_updated: int = 0


def _view(user_id: str) -> CartView:
    items = cart.items(user_id)
    return CartView(items=items, estimated_total=cart.estimated_total(items))


@router.get("", response_model=CartView)
def get_cart(user_id: str = Depends(get_current_user_id)) -> CartView:
    return _view(user_id)


@router.delete("/items/{item_id}", response_model=CartView)
def remove_item(item_id: str = ItemId, user_id: str = Depends(get_current_user_id)) -> CartView:
    if not cart.remove(user_id, item_id):
        raise HTTPException(status_code=404, detail="That item isn’t in your cart.")
    return _view(user_id)


@router.post("/items/{item_id}/confirm", response_model=CartView)
def confirm_item(item_id: str = ItemId, user_id: str = Depends(get_current_user_id)) -> CartView:
    if not cart.confirm(user_id, item_id):
        raise HTTPException(status_code=404, detail="That item isn’t in your cart.")
    return _view(user_id)


@router.post("/clear", response_model=CartView)
def clear_cart(user_id: str = Depends(get_current_user_id)) -> CartView:
    cart.clear(user_id)
    return _view(user_id)


@router.post("/ordered", response_model=OrderView)
def mark_ordered(body: MarkOrdered, user_id: str = Depends(get_current_user_id)) -> OrderView:
    try:
        return OrderView(**cart.mark_ordered(user_id, body.actual_total))
    except cart.CartEmpty as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
