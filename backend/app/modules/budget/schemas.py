from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

BudgetPeriod = Literal["weekly", "monthly"]


class BudgetSettingsUpdate(BaseModel):
    amount: float = Field(ge=0, allow_inf_nan=False)
    period: BudgetPeriod


class BudgetSettings(BaseModel):
    """What GET /api/budget/settings returns. `amount` is null until saved."""

    amount: float | None = None
    period: BudgetPeriod = "weekly"


class CostLine(BaseModel):
    ingredient_id: str | None = None
    name: str
    in_pantry: bool = False
    # Everything below is null for pantry items (not looked up).
    product: str | None = None
    size: str | None = None
    price: float | None = None
    regular_price: float | None = None
    on_sale: bool = False


class UnpricedIngredient(BaseModel):
    ingredient_id: str | None = None
    name: str
    reason: str


class RecipeCostResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    message: str | None = None
    recipe_id: str
    title: str | None = None
    location_id: str | None = None
    location_name: str | None = None
    servings: int | None = None
    total: float | None = None
    cost_per_serving: float | None = None
    lines: list[CostLine] = Field(default_factory=list)
    unpriced: list[UnpricedIngredient] = Field(default_factory=list)
