"""Ratings, "I made this", and private notes: /api/recipes/marks.

Registered BEFORE the recipes router so /marks is not read as a recipe_id.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.modules.recipes import marks
from app.modules.recipes.marks import NOTES_MAX_CHARS, RatingResult, RecipeMark, RecipeOwner
from app.modules.recipes.ids import is_shared_id
from app.modules.recipes.service import get_recipe
from app.modules.recipes.shared_library import get_shared_recipe
from app.modules.shared.auth import get_current_user_id

router = APIRouter(prefix="/api/recipes/marks", tags=["recipe-marks"])


class RatingBody(BaseModel):
    rating: int | None = Field(default=None, ge=0, le=5)  # null clears; 0 = not for me


class NotesBody(BaseModel):
    notes: str = Field(default="", max_length=NOTES_MAX_CHARS)


class SavedBody(BaseModel):
    saved: bool


class SavedRecipe(BaseModel):
    recipe_owner: RecipeOwner
    recipe_id: str
    saved_at: datetime | None = None


class SavedResponse(BaseModel):
    saved: list[SavedRecipe]


class MarksResponse(BaseModel):
    marks: list[RecipeMark]


def _require_recipe(user_id: str, owner: RecipeOwner, recipe_id: str) -> None:
    if owner == "shared":
        found = get_shared_recipe(recipe_id) is not None
    else:
        found = not is_shared_id(recipe_id) and get_recipe(user_id, recipe_id) is not None
    if not found:
        raise HTTPException(status_code=404, detail="Recipe not found")


@router.get("", response_model=MarksResponse)
def list_marks(user_id: str = Depends(get_current_user_id)) -> MarksResponse:
    return MarksResponse(marks=list(marks.get_recipe_mark_store().list_for_user(user_id).values()))


@router.get("/saved", response_model=SavedResponse)
def list_saved(user_id: str = Depends(get_current_user_id)) -> SavedResponse:
    """The recipes saved for later, newest first."""
    return SavedResponse(saved=[SavedRecipe(recipe_owner=m.recipe_owner, recipe_id=m.recipe_id, saved_at=m.saved_at) for m in marks.saved_marks(user_id)])


@router.put("/{owner}/{recipe_id}/saved", response_model=RecipeMark)
def put_saved(
    owner: RecipeOwner,
    recipe_id: str,
    body: SavedBody,
    user_id: str = Depends(get_current_user_id),
) -> RecipeMark:
    if body.saved:  # removing a bookmark works even if the recipe has since gone
        _require_recipe(user_id, owner, recipe_id)
    return marks.set_saved(user_id, owner, recipe_id, body.saved)


@router.put("/{owner}/{recipe_id}/rating", response_model=RatingResult)
def put_rating(
    owner: RecipeOwner,
    recipe_id: str,
    body: RatingBody,
    user_id: str = Depends(get_current_user_id),
) -> RatingResult:
    _require_recipe(user_id, owner, recipe_id)
    return marks.set_rating(user_id, owner, recipe_id, body.rating)


@router.put("/{owner}/{recipe_id}/notes", response_model=RecipeMark)
def put_notes(
    owner: RecipeOwner,
    recipe_id: str,
    body: NotesBody,
    user_id: str = Depends(get_current_user_id),
) -> RecipeMark:
    _require_recipe(user_id, owner, recipe_id)
    return marks.set_notes(user_id, owner, recipe_id, body.notes)


@router.post("/{owner}/{recipe_id}/made-it", response_model=RecipeMark)
def post_made_it(
    owner: RecipeOwner,
    recipe_id: str,
    user_id: str = Depends(get_current_user_id),
) -> RecipeMark:
    _require_recipe(user_id, owner, recipe_id)
    return marks.mark_made(user_id, owner, recipe_id)


@router.post("/{owner}/{recipe_id}/made-it/undo", response_model=RecipeMark)
def post_undo_made_it(
    owner: RecipeOwner,
    recipe_id: str,
    user_id: str = Depends(get_current_user_id),
) -> RecipeMark:
    _require_recipe(user_id, owner, recipe_id)
    return marks.undo_made(user_id, owner, recipe_id)
