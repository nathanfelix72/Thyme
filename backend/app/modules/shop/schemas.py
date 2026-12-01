"""Kroger price-check API schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class KrogerLocation(BaseModel):
    location_id: str
    name: str | None = None
    address: str | None = None


class KrogerLocationListResponse(BaseModel):
    locations: list[KrogerLocation] = Field(default_factory=list)


class KrogerPriceMatch(BaseModel):
    product_id: str | None = None
    description: str | None = None
    size: str | None = None
    regular_price: float | None = None
    promo_price: float | None = None
    image_url: str | None = None
    store_link: str


class IngredientPriceResponse(BaseModel):
    ingredient_id: str
    location_id: str
    location_name: str | None = None
    matches: list[KrogerPriceMatch] = Field(default_factory=list)


class KrogerStore(BaseModel):
    location_id: str
    name: str
    address: str = ""


class KrogerProduct(BaseModel):
    """A product as sold at one store. Built only from Kroger's response."""

    upc: str
    name: str
    brand: str = ""
    size: str = ""
    # What the shopper pays now: the promo price when there is one.
    price: float | None = None
    regular_price: float | None = None
    # None = Kroger did not report a stock level.
    in_stock: bool | None = None
    pickup: bool = False
    delivery: bool = False
    image_url: str | None = None


class CartItem(BaseModel):
    upc: str = Field(pattern=r"^[0-9]{13}$")
    quantity: int = Field(ge=1, le=99)
    modality: Literal["PICKUP", "DELIVERY"] = "PICKUP"


class KrogerStatus(BaseModel):
    configured: bool
    connected: bool
    store: KrogerStore | None = None


class KrogerAuthUrl(BaseModel):
    url: str


class KrogerConnect(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=4096)


class KrogerStoreList(BaseModel):
    stores: list[KrogerStore]


class KrogerStoreSelect(BaseModel):
    location_id: str = Field(pattern=r"^[A-Za-z0-9]{1,16}$")
