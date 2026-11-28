"""Recipe data contracts.

Two separate models, matching two separate stages:
  - RecipeExtraction: the lean shape the LLM returns (Stage 2's
    with_structured_output target). No Field(description=...) on any field —
    lab3 found models echo field descriptions back as values when the model
    isn't confident, so the cheapest guard is giving it no text to echo.
  - Recipe: the flat, stored shape used for search/filtering. Code builds
    this from a RecipeExtraction plus the ingredient table — the LLM never
    produces ingredient_id, allergens, or needs_check directly.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ExtractedIngredient(BaseModel):
    """One ingredient line as the LLM read it. `quantity` is kept as stated
    text (e.g. "2-3", "1", or null for "to taste") — parsing it into a
    min/max Quantity is a code step, not an LLM one."""

    name: str | None = None
    quantity: str | None = None
    unit: str | None = None
    raw_text: str


class RecipeExtraction(BaseModel):
    title: str | None = None
    description: str | None = None
    servings: int | None = None
    total_time_minutes: int | None = None
    tags: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    equipment: list[str] = Field(default_factory=list)
    ingredients: list[ExtractedIngredient] = Field(default_factory=list)


class Quantity(BaseModel):
    """Exact amounts use min == max; a stated range uses both. "To taste"
    etc. is represented by the ingredient's `quantity` being null entirely,
    not by this model."""

    min: float
    max: float


class StoredIngredient(BaseModel):
    """ingredient_id is null when the extracted name didn't match the
    ingredient table — see recipes.ingredients.resolve_ingredient_id."""

    ingredient_id: str | None
    quantity: Quantity | None = None
    unit: str | None = None
    raw_text: str


class Recipe(BaseModel):
    id: str
    title: str | None = None
    description: str | None = None
    servings: int | None = None
    total_time_minutes: int | None = None
    tags: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    equipment: list[str] = Field(default_factory=list)
    ingredients: list[StoredIngredient] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    reviewed: bool = False
    needs_check: list[str] = Field(default_factory=list)
