"""Recipe photos: upload / remove on my own recipes, and the owner-only image route.

Registered BEFORE the recipes router so these paths are never read as a recipe_id.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.modules.recipes import images
from app.modules.recipes.ids import is_shared_id
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.store import get_recipe_store
from app.modules.shared.auth import get_current_user_id

router = APIRouter(tags=["recipe-images"])

_IMMUTABLE = "private, max-age=31536000, immutable"  # the key changes whenever the photo does


def _own_recipe(user_id: str, recipe_id: str) -> Recipe:
    if is_shared_id(recipe_id):
        raise HTTPException(
            status_code=403,
            detail='Thyme library recipes are read-only. Use "Make it my own" to add your own photo.',
        )
    recipe = get_recipe_store().get(user_id, recipe_id)  # keyed by user: someone else's recipe is just "not found"
    if recipe is None:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.post("/api/recipes/{recipe_id}/image", response_model=Recipe)
async def upload_photo(
    recipe_id: str,
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id),
) -> Recipe:
    recipe = _own_recipe(user_id, recipe_id)
    data = await file.read(images.MAX_UPLOAD_BYTES + 1)
    try:
        return await run_in_threadpool(images.set_photo, user_id, recipe, data, get_recipe_store())
    except images.ImageError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.delete("/api/recipes/{recipe_id}/image", response_model=Recipe)
async def remove_photo(recipe_id: str, user_id: str = Depends(get_current_user_id)) -> Recipe:
    recipe = _own_recipe(user_id, recipe_id)
    try:
        return await run_in_threadpool(images.clear_photo, user_id, recipe, get_recipe_store())
    except images.ImageError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/api/recipe-images/{owner}/{recipe}/{version}/{variant}")
async def get_photo(
    owner: str,
    recipe: str,
    version: str,
    variant: str,
    user_id: str = Depends(get_current_user_id),
) -> Response:
    key = f"{owner}/{recipe}/{version}"
    # Only the owner may read a photo; everyone else gets the same 404 as a missing one.
    if variant not in images.VARIANTS or not images.owns_key(user_id, key):
        raise HTTPException(status_code=404, detail="Image not found")
    try:
        data = await run_in_threadpool(lambda: images.get_image_store().get(key, variant))
    except images.ImageError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if data is None:
        raise HTTPException(status_code=404, detail="Image not found")
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": _IMMUTABLE, "X-Content-Type-Options": "nosniff"})
