"""Comments on Thyme library recipes: /api/recipes/shared/{id}/comments, plus the admin's reported-comments list."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from app.modules.admin.router import ADMINS_GROUP
from app.modules.recipes import comments as store_module
from app.modules.recipes.comments import Comment, CommentError, RateLimited, get_comment_store
from app.modules.recipes.shared_library import get_shared_recipe
from app.modules.settings.store import get_store
from app.modules.shared.auth import AuthUser, get_current_user

router = APIRouter(prefix="/api/recipes/shared", tags=["comments"])
admin_router = APIRouter(prefix="/api/admin", tags=["comments"])


class CommentOut(BaseModel):
    comment_id: str
    recipe_id: str
    author: str
    text: str  # plain text: the browser renders it as text, never as HTML
    created_at: str
    mine: bool = False
    can_delete: bool = False
    reports: int | None = None  # only shown to admins


class CommentList(BaseModel):
    comments: list[CommentOut]
    next: str | None = None


class CommentIn(BaseModel):
    text: str


def _is_admin(user: AuthUser) -> bool:
    return ADMINS_GROUP in user.groups


def _out(comment: Comment, user: AuthUser, *, admin_view: bool = False) -> CommentOut:
    mine = comment.user_id == user.user_id
    return CommentOut(
        comment_id=comment.comment_id, recipe_id=comment.recipe_id, author=comment.author, text=comment.text,
        created_at=comment.created_at, mine=mine, can_delete=mine or _is_admin(user),
        reports=len(comment.reported_by) if admin_view else None,
    )


def _require_library_recipe(recipe_id: str) -> None:
    if get_shared_recipe(recipe_id) is None:
        raise HTTPException(status_code=404, detail="Recipe not found")


@router.get("/{recipe_id}/comments", response_model=CommentList)
def list_comments(
    recipe_id: str,
    limit: int = Query(default=store_module.PAGE_SIZE, ge=1, le=store_module.MAX_PAGE_SIZE),
    before: str | None = Query(default=None, max_length=120),
    user: AuthUser = Depends(get_current_user),
) -> CommentList:
    _require_library_recipe(recipe_id)
    page, next_cursor = store_module.list_comments(get_comment_store(), recipe_id, user.user_id, limit=limit, before=before)
    return CommentList(comments=[_out(c, user) for c in page], next=next_cursor)


@router.post("/{recipe_id}/comments", response_model=CommentOut, status_code=201)
def post_comment(recipe_id: str, body: CommentIn, response: Response, user: AuthUser = Depends(get_current_user)) -> CommentOut:
    _require_library_recipe(recipe_id)
    author = get_store().get(user.user_id).display_name  # a snapshot: later name changes don't rewrite old comments
    try:
        comment = store_module.post_comment(get_comment_store(), recipe_id=recipe_id, user_id=user.user_id, author=author, text=body.text)
    except CommentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RateLimited as exc:
        raise HTTPException(status_code=429, detail=str(exc), headers={"Retry-After": str(exc.retry_after)}) from exc
    return _out(comment, user)


@router.delete("/{recipe_id}/comments/{comment_id}")
def delete_comment(recipe_id: str, comment_id: str, user: AuthUser = Depends(get_current_user)) -> dict:
    store = get_comment_store()
    comment = store.get(recipe_id, comment_id)
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if comment.user_id != user.user_id and not _is_admin(user):
        raise HTTPException(status_code=403, detail="You can only delete your own comments.")
    store.delete(recipe_id, comment_id)
    return {"deleted": True}


@router.post("/{recipe_id}/comments/{comment_id}/report")
def report_comment(recipe_id: str, comment_id: str, user: AuthUser = Depends(get_current_user)) -> dict:
    """Hide a comment for the reporter and flag it for the admins."""
    store = get_comment_store()
    comment = store.get(recipe_id, comment_id)
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")
    if comment.user_id == user.user_id:
        raise HTTPException(status_code=400, detail="That's your own comment: you can delete it instead.")
    store.report(recipe_id, comment_id, user.user_id)
    return {"reported": True}


def _require_admin(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Admin group required")
    return user


@admin_router.get("/comment-reports", response_model=CommentList)
def reported_comments(user: AuthUser = Depends(_require_admin)) -> CommentList:
    return CommentList(comments=[_out(c, user, admin_view=True) for c in get_comment_store().flagged()])


@admin_router.post("/comment-reports/{recipe_id}/{comment_id}/dismiss")
def dismiss_reports(recipe_id: str, comment_id: str, _user: AuthUser = Depends(_require_admin)) -> dict:
    """Keep the comment: clear its reports (it shows again for the people who hid it)."""
    if not get_comment_store().clear_reports(recipe_id, comment_id):
        raise HTTPException(status_code=404, detail="Comment not found")
    return {"dismissed": True}
