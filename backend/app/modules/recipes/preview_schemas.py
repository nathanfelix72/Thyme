"""Types for the standalone /extract-preview demo pipeline (extract_preview.py,
quantities.py). Kept separate from recipes/schemas.py: that module is the
production Recipe contract used by the real ingest/store/search pipeline, and
this prototype's shapes (min/max Quantity, StoredIngredient, etc.) predate and
don't match it.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class Quantity(BaseModel):
    """Exact amounts use min == max; a stated range uses both. "To taste"
    etc. is represented by the ingredient's `quantity` being null entirely,
    not by this model."""

    min: float
    max: float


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


class StoredIngredient(BaseModel):
    """ingredient_id is null when the extracted name didn't match the
    ingredient table — see recipes.ingredients.resolve_ingredient_id."""

    ingredient_id: str | None
    quantity: Quantity | None = None
    unit: str | None = None
    raw_text: str


class PreviewRecipe(BaseModel):
    """The demo endpoint's code-built record — not the production Recipe
    shape (see recipes/schemas.py), just enough to show the UI what the
    ingredient-matching/allergen/quantity steps produced."""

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
