"""Ingredients table API — list/add/edit entries, and the AI-assisted
resolver for "is this just another word for something we already have?"
"""

from __future__ import annotations

from urllib.parse import urlencode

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
from app.modules.recipes.ingredients import (
    extract_trailing_unit,
    split_quantity_unit_name,
    split_trailing_note,
)
from app.modules.settings.store import get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.kroger_terms import kroger_search_term
from app.modules.shared.llm import build_chat_model
from app.modules.shop import kroger_client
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
    AI-normalized catalog entry.

    `body.name` may be a full raw line typed into a single ingredient field
    (e.g. "1 clove garlic, minced", or "1 medium garlic clove (scored —
    surface cut a few times)") rather than just the ingredient itself — the
    recipe editor doesn't force quantity/unit/notes into their own fields
    before resolving. Quantity, unit (including a unit word like "clove"
    written after the ingredient rather than before it), and a trailing
    ", note" or "(note)" are all pulled out by plain parsing first so they
    come back to the editor instead of being silently absorbed into (and
    then discarded along with) whatever name match is found.
    """
    raw = body.name.strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty name")
    quantity, unit, rest = split_quantity_unit_name(raw)
    core_name, preparation = split_trailing_note(rest)
    core_name, unit = extract_trailing_unit(core_name, unit)
    settings = get_store().get(user_id)
    try:
        llm = build_chat_model(
            settings.provider,
            openai_api_key=settings.openai_api_key,
            anthropic_api_key=settings.anthropic_api_key,
            ollama_model=settings.ollama_model,
        )
        entry, created, matched_existing = service.resolve_with_agent(core_name, llm)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResolveIngredientResponse(
        ingredient_id=entry.id,
        created=created,
        matched_existing=matched_existing,
        entry=entry,
        quantity=quantity,
        unit=unit,
        preparation=preparation,
    )


@router.get("/{ingredient_id}/price", response_model=IngredientPriceResponse)
def ingredient_price(
    ingredient_id: str,
    user_id: str = Depends(get_current_user_id),
) -> IngredientPriceResponse:
    """Price this ingredient at the user's preferred Kroger store, the same
    store the shopping agent uses. Needs no Kroger sign-in."""
    if not kroger_client.configured():
        raise HTTPException(status_code=400, detail="Kroger isn’t set up for this app yet.")
    entry = service.get_ingredient(ingredient_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Ingredient not found")

    store = get_store().get(user_id).kroger_store
    if not store:
        raise HTTPException(
            status_code=400,
            detail="No Kroger store selected yet. Choose one on the Kroger "
            "Connection tab of your Profile.",
        )

    term = kroger_search_term(entry.id, entry.aliases)
    try:
        products = kroger_client.search_products(term, store["location_id"], limit=5)
    except kroger_client.KrogerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    search_link = f"https://www.kroger.com/search?{urlencode({'query': term})}"
    return IngredientPriceResponse(
        ingredient_id=entry.id,
        location_id=store["location_id"],
        location_name=store.get("name"),
        matches=[
            KrogerPriceMatch(
                product_id=p.upc,
                description=p.name,
                size=p.size or None,
                regular_price=p.regular_price,
                # Shown as a sale only when it beats the regular price.
                promo_price=p.price if p.price != p.regular_price else None,
                image_url=p.image_url,
                store_link=p.page_url or search_link,
            )
            for p in products
        ],
    )
