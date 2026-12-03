"""Controlled-vocabulary ingredient entries — the table recipes/ingredients.py
resolves names against. Previously a static JSON file; now a live store
(see ingredients/store.py) so entries can be added/edited through the API.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Status = Literal["draft", "reviewed", "ai_normalized"]


class IngredientEntry(BaseModel):
    id: str
    aliases: list[str] = Field(default_factory=list)
    # Canonical display forms, picked between by quantity (see
    # recipes/ingredients.py:display_name). None on older/unreviewed rows —
    # fall back to id/aliases same as before these existed.
    name_singular: str | None = None
    name_plural: str | None = None
    allergens: list[str] = Field(default_factory=list)
    # Derived the same way as allergens — a deterministic keyword scanner
    # (diet_rules.classify_diet), never free-form. Missing/None on older
    # rows means "not yet classified"; treat as True (see ingredients/service.py).
    vegan: bool | None = None
    vegetarian: bool | None = None
    pantry_staple: bool = False
    # Ingredient IDs for known substitutes. Existing hand-entered names remain
    # readable; new AI-normalized links use canonical IDs.
    substitutes: list[str] = Field(default_factory=list)
    category: str | None = None
    # Missing/None on older rows means "reviewed" — see recipes/bootstrap.py.
    status: Status | None = None


class IngredientCreate(BaseModel):
    """Manual add. `id` is derived from the name if not given."""

    name: str
    aliases: list[str] = Field(default_factory=list)
    category: str | None = None
    pantry_staple: bool = False
    substitutes: list[str] = Field(default_factory=list)
    # Allergens are deliberately NOT accepted free-form here beyond what the
    # rule scanner derives from name/aliases — see allergen_rules.py. Correct
    # a wrong allergen call by editing the entry after creation, not by
    # trusting arbitrary input at creation time.


class IngredientUpdate(BaseModel):
    aliases: list[str] | None = None
    name_singular: str | None = None
    name_plural: str | None = None
    allergens: list[str] | None = None
    vegan: bool | None = None
    vegetarian: bool | None = None
    pantry_staple: bool | None = None
    substitutes: list[str] | None = None
    category: str | None = None
    status: Status | None = None


class IngredientListResponse(BaseModel):
    ingredients: list[IngredientEntry]


class ResolveIngredientRequest(BaseModel):
    name: str


class ResolveIngredientResponse(BaseModel):
    ingredient_id: str
    created: bool
    matched_existing: bool
    entry: IngredientEntry
    # Pulled out of the raw input text by plain parsing (no LLM) before
    # matching, so the recipe editor can fill quantity/unit/notes fields
    # instead of discarding that part of what was typed. None means nothing
    # recognizable was found — the editor should leave its own field as is.
    quantity: str | None = None
    unit: str | None = None
    preparation: str | None = None
