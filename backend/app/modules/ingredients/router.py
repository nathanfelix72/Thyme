"""Ingredients table API — list/add/edit entries, and the AI-assisted
resolver for "is this just another word for something we already have?"
"""

from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.modules.ingredients import service
from app.modules.ingredients.schemas import (
    IngredientCreate,
    IngredientEntry,
    IngredientListResponse,
    IngredientUpdate,
    ResolveIngredientRequest,
    ResolveIngredientResponse,
)
from app.modules.recipes.allergen_rules import COMMON_ALLERGENS
from app.modules.settings.store import get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.llm import build_chat_model
from app.modules.shop import kroger
from app.modules.shop.schemas import IngredientPriceResponse, KrogerPriceMatch

router = APIRouter(prefix="/api/ingredients", tags=["ingredients"])


@router.get("", response_model=IngredientListResponse)
def list_ingredients(_user_id: str = Depends(get_current_user_id)) -> IngredientListResponse:
    return IngredientListResponse(ingredients=service.list_ingredients())


@router.get("/allergens")
def list_common_allergens(
    _user_id: str = Depends(get_current_user_id),
) -> list[dict[str, str]]:
    """The fixed checklist Settings renders — ids match ingredient/recipe
    `allergens` tags exactly, so a selection resolves straight to real
    ingredients instead of relying on free-text matching."""
    return list(COMMON_ALLERGENS)


@router.post("", response_model=IngredientEntry)
def create_ingredient(
    body: IngredientCreate,
    _user_id: str = Depends(get_current_user_id),
) -> IngredientEntry:
    try:
        return service.create_ingredient(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/{ingredient_id}", response_model=IngredientEntry)
def update_ingredient(
    ingredient_id: str,
    body: IngredientUpdate,
    _user_id: str = Depends(get_current_user_id),
) -> IngredientEntry:
    entry = service.update_ingredient(ingredient_id, body)
    if not entry:
        raise HTTPException(status_code=404, detail="Ingredient not found")
    return entry


@router.delete("/{ingredient_id}")
def delete_ingredient(
    ingredient_id: str,
    _user_id: str = Depends(get_current_user_id),
) -> dict[str, bool | str]:
    if not service.delete_ingredient(ingredient_id):
        raise HTTPException(status_code=404, detail="Ingredient not found")
    return {"deleted": True, "ingredient_id": ingredient_id}


@router.post("/resolve", response_model=ResolveIngredientResponse)
def resolve_ingredient(
    body: ResolveIngredientRequest,
    user_id: str = Depends(get_current_user_id),
) -> ResolveIngredientResponse:
    """Match a name against the table, or — if nothing fits — ask an LLM
    whether it's a synonym of an existing entry before creating a new
    AI-normalized catalog entry."""
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="Empty name")
    settings = get_store().get(user_id)
    try:
        llm = build_chat_model(
            settings.provider,
            openai_api_key=settings.openai_api_key,
            anthropic_api_key=settings.anthropic_api_key,
            ollama_model=settings.ollama_model,
        )
        entry, created, matched_existing = service.resolve_with_agent(body.name, llm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResolveIngredientResponse(
        ingredient_id=entry.id,
        created=created,
        matched_existing=matched_existing,
        entry=entry,
    )


@router.get("/{ingredient_id}/price", response_model=IngredientPriceResponse)
def ingredient_price(
    ingredient_id: str,
    user_id: str = Depends(get_current_user_id),
) -> IngredientPriceResponse:
    """Price this ingredient at the user's saved Kroger store."""
    if not kroger.is_configured():
        raise HTTPException(status_code=400, detail="Kroger API is not configured.")
    entry = service.get_ingredient(ingredient_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Ingredient not found")

    settings = get_store().get(user_id)
    if not settings.kroger_location_id:
        raise HTTPException(
            status_code=400,
            detail="No Kroger store selected yet — set one in Settings.",
        )

    term = entry.aliases[0] if entry.aliases else entry.id.replace("_", " ")
    try:
        matches = kroger.search_products(term, settings.kroger_location_id)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"Kroger API error: {exc}") from exc

    return IngredientPriceResponse(
        ingredient_id=entry.id,
        location_id=settings.kroger_location_id,
        location_name=settings.kroger_location_name,
        matches=[KrogerPriceMatch(**m) for m in matches],
    )
