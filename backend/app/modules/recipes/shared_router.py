"""Thyme library (shared catalog) + starter-copy cleanup.

Registered BEFORE the recipes router so /shared and /starter-copies are not
read as a recipe_id.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.modules.recipes import recommendations, shared_library
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.shared_library import SharedRecipeSummary, StarterCopyReport
from app.modules.shared.auth import get_current_user_id

router = APIRouter(prefix="/api/recipes", tags=["thyme-library"])


class SharedListResponse(BaseModel):
    recipes: list[SharedRecipeSummary]


class RemoveCopiesRequest(BaseModel):
    confirm: bool = False
    expected_count: int


class RemoveCopiesResponse(BaseModel):
    removed: int


@router.get("/shared", response_model=SharedListResponse)
def list_shared(_user_id: str = Depends(get_current_user_id)) -> SharedListResponse:
    return SharedListResponse(recipes=shared_library.list_shared_summaries())


@router.get("/shared/recommendations", response_model=recommendations.Recommendations)
def shared_recommendations(user_id: str = Depends(get_current_user_id)) -> recommendations.Recommendations:
    """Home's "You might like" (or "Popular in the Thyme library" with nothing rated 4-5 stars yet)."""
    return recommendations.recommend(user_id)


@router.get("/shared/{recipe_id}", response_model=Recipe)
def get_shared(recipe_id: str, _user_id: str = Depends(get_current_user_id)) -> Recipe:
    recipe = shared_library.get_shared_recipe(recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.post("/shared/{recipe_id}/make-my-own", response_model=Recipe)
def make_my_own(recipe_id: str, user_id: str = Depends(get_current_user_id)) -> Recipe:
    recipe = shared_library.make_my_own(user_id, recipe_id)
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.get("/starter-copies", response_model=StarterCopyReport)
def starter_copies(user_id: str = Depends(get_current_user_id)) -> StarterCopyReport:
    """What 'Remove my copied starter recipes' would do. Changes nothing."""
    return shared_library.starter_copy_report(user_id)


@router.post("/starter-copies/remove", response_model=RemoveCopiesResponse)
async def remove_starter_copies(
    body: RemoveCopiesRequest,
    user_id: str = Depends(get_current_user_id),
) -> RemoveCopiesResponse:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirmation required.")
    try:
        removed = await run_in_threadpool(
            shared_library.remove_starter_copies, user_id, body.expected_count
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RemoveCopiesResponse(removed=removed)
