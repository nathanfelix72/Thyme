"""Kroger price-check API schemas."""

from __future__ import annotations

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
