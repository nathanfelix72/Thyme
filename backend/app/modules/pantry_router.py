from __future__ import annotations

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


class PantryItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    quantity: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=60)


class PantryList(BaseModel):
    items: list[PantryItem]


@router.get("", response_model=PantryList)
def get_pantry(user_id: str = Depends(get_current_user_id)) -> PantryList:
    return PantryList(items=pantry.list_items(user_id))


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
