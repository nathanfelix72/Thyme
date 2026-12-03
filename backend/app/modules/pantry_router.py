from __future__ import annotations

from datetime import date, timedelta

from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException

from app.modules import pantry
from app.modules.shared.auth import get_current_user_id

router = APIRouter(prefix="/api/pantry", tags=["pantry"])


class PantryItem(BaseModel):
    id: str
    name: str
    quantity: str | None = None
    category: str | None = None
    # Leftovers only (kind == "leftover"):
    kind: str | None = None
    servings: int | None = None
    use_by: str | None = None
    available_on: str | None = None
    made_on: str | None = None
    recipe_id: str | None = None
    expired: bool = False
    expected: bool = False  # planned, but the meal's day hasn't come yet


class PantryItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    quantity: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=60)


class PantryList(BaseModel):
    items: list[PantryItem]


def _view(item: dict, today: date) -> PantryItem:
    return PantryItem(**item, **(pantry.leftover_state(item, today) if pantry.is_leftover(item) else {}))


@router.get("", response_model=PantryList)
def get_pantry(today: date | None = None, user_id: str = Depends(get_current_user_id)) -> PantryList:
    """Ingredients and leftovers. `today` is the browser's local date (for expired / expected flags)."""
    day = today or date.today()
    return PantryList(items=[_view(i, day) for i in pantry.list_items(user_id, include_leftovers=True)])


@router.post("", response_model=PantryItem)
def create_pantry_item(body: PantryItemCreate, user_id: str = Depends(get_current_user_id)) -> PantryItem:
    try:
        return PantryItem(**pantry.add_item(user_id, body.name, body.quantity, body.category))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{item_id}")
def delete_pantry_item(item_id: str, user_id: str = Depends(get_current_user_id)) -> dict[str, bool]:
    if not pantry.remove_item(user_id, item_id):
        raise HTTPException(status_code=404, detail="Pantry item not found")
    return {"deleted": True}


# ---- leftovers ------------------------------------------------------------------------------------


class LeftoverCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    servings: int = Field(ge=1, le=pantry.MAX_LEFTOVER_SERVINGS)
    recipe_id: str | None = Field(default=None, max_length=200)
    made_on: date | None = None
    use_by: date | None = None  # default: made_on + LEFTOVER_USE_BY_DAYS


class LeftoverExpected(BaseModel):
    recipe_id: str = Field(max_length=200)
    meal_date: date


class LeftoverUpdate(BaseModel):
    servings: int | None = Field(default=None, ge=1, le=pantry.MAX_LEFTOVER_SERVINGS)
    use_by: date | None = None


class LeftoverUse(BaseModel):
    servings: int | None = Field(default=None, ge=1, le=pantry.MAX_LEFTOVER_SERVINGS)  # default: the household's size


@router.post("/leftovers", response_model=PantryItem)
def create_leftover(body: LeftoverCreate, user_id: str = Depends(get_current_user_id)) -> PantryItem:
    """After "I made this": save what's left, with a use-by date (default 3 days out)."""
    try:
        item = pantry.add_leftover(user_id, title=body.title, servings=body.servings, recipe_id=body.recipe_id, made_on=body.made_on, use_by=body.use_by)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _view(item, body.made_on or date.today())


@router.post("/leftovers/expected")
def expect_leftover(body: LeftoverExpected, user_id: str = Depends(get_current_user_id)) -> dict:
    """An approved plan includes a recipe that makes more than the household eats: record the extra servings
    as leftovers that become available on the meal's day. Does nothing when there is no extra."""
    from app.modules.recipes.service import get_recipe
    from app.modules.settings.store import get_store

    recipe = get_recipe(user_id, body.recipe_id)
    household = int(get_store().get(user_id).default_servings or 0) or None
    if recipe is None or not recipe.servings or not household or not recipe.servings_are_people or recipe.servings <= household:
        return {"created": False, "item": None}
    item = pantry.add_leftover(
        user_id, title=recipe.title, servings=recipe.servings - household, recipe_id=recipe.recipe_id,
        made_on=body.meal_date, use_by=body.meal_date + timedelta(days=pantry.LEFTOVER_USE_BY_DAYS), available_on=body.meal_date,
    )
    return {"created": True, "item": _view(item, date.today()).model_dump()}


@router.patch("/{item_id}", response_model=PantryItem)
def update_leftover(item_id: str, body: LeftoverUpdate, user_id: str = Depends(get_current_user_id)) -> PantryItem:
    try:
        item = pantry.update_leftover(user_id, item_id, servings=body.servings, use_by=body.use_by)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Leftover not found.")
    return _view(item, date.today())


@router.post("/leftovers/{item_id}/use")
def use_leftover(item_id: str, body: LeftoverUse, user_id: str = Depends(get_current_user_id)) -> dict:
    """A leftovers night was approved: take the household's servings out (the item goes when nothing is left)."""
    from app.modules.settings.store import get_store

    servings = body.servings or int(get_store().get(user_id).default_servings or 1)
    left = pantry.use_leftover(user_id, item_id, servings)
    return {"remaining": _view(left, date.today()).model_dump() if left else None}
