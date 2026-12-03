"""/api/plan: the Plan page's calendar layer (see calendar/week_plan.py). The planner itself is /api/shop/plan/*."""

from __future__ import annotations

from datetime import date
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.modules.calendar import week_plan
from app.modules.shared.auth import get_current_user_id

router = APIRouter(prefix="/api/plan", tags=["plan"])


def _zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid time zone.") from exc
    return name


@router.get("/week")
def get_week(
    start: date,
    timezone_name: str = Query(default="America/Boise", max_length=64),
    user_id: str = Depends(get_current_user_id),
) -> dict:
    """Each evening of the week (Open / Some time / Busy / Eating out), the prompt box's defaults, and whether
    an AI model is set up for planning. Always 200: a calendar that can't be read just has no busy info."""
    return week_plan.week_overview(user_id, start, _zone(timezone_name))


class PlanMealIn(BaseModel):
    day: int = Field(ge=1, le=14)
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe_id: str = Field(min_length=1, max_length=200)
    title: str = Field(default="", max_length=200)
    batches: float = Field(default=1.0, ge=0, le=8)
    leftovers_from_day: int | None = Field(default=None, ge=1, le=14)


class ReviewIn(BaseModel):
    start_date: date
    timezone_name: str = Field(default="America/Boise", max_length=64)
    servings: int = Field(default=4, ge=1, le=24)
    budget: float | None = Field(default=None, gt=0, lt=100000)
    meals: list[PlanMealIn] = Field(min_length=1, max_length=42)


@router.post("/review")
def review_plan(body: ReviewIn, user_id: str = Depends(get_current_user_id)) -> dict:
    """The budget estimate, which dinners fit their night, and the calendar events "Add to calendar" would create."""
    return week_plan.review(
        user_id, first=body.start_date, timezone_name=_zone(body.timezone_name), servings=body.servings,
        budget=body.budget, meals=[m.model_dump() for m in body.meals],
    )
