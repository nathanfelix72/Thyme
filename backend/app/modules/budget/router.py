"""Budget API: saved budget, per-recipe cost estimates, and the weekly view of confirmed meals."""

from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException

from app.modules.budget import service, week
from app.modules.budget.schemas import (
    BudgetSettings,
    BudgetSettingsUpdate,
    RecipeCostResponse,
)
from app.modules.budget.store import get_budget_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.schemas import StubStatus

router = APIRouter(prefix="/api/budget", tags=["budget"])


@router.get("", response_model=StubStatus)
def budget_root() -> StubStatus:
    return StubStatus(module="budget", detail="Budget settings, recipe costs and weekly meal costs.")


@router.get("/settings", response_model=BudgetSettings)
def get_budget_settings(user_id: str = Depends(get_current_user_id)) -> BudgetSettings:
    """The saved budget; `amount` is null until one has been saved."""
    return get_budget_store().get(user_id)


@router.put("/settings", response_model=BudgetSettings)
def put_budget_settings(
    body: BudgetSettingsUpdate,
    user_id: str = Depends(get_current_user_id),
) -> BudgetSettings:
    return get_budget_store().put(
        user_id, BudgetSettings(amount=body.amount, period=body.period)
    )


@router.get("/recipe/{recipe_id}/cost", response_model=RecipeCostResponse)
def recipe_cost(
    recipe_id: str,
    user_id: str = Depends(get_current_user_id),
) -> RecipeCostResponse:
    """Estimated cost of a recipe's ingredients at the user's Kroger store.

    Returns 200 with status "unavailable" (and a message) when Kroger isn't
    configured or no store is selected."""
    try:
        return service.estimate_recipe_cost(user_id, recipe_id)
    except service.RecipeNotFound as exc:
        raise HTTPException(status_code=404, detail="Recipe not found") from exc


@router.get("/week")
def budget_week(
    start: date | None = None,
    timezone_name: str = "America/Boise",
    user_id: str = Depends(get_current_user_id),
) -> dict:
    """Confirmed Thyme meals for the week containing `start` (default: this week), with
    costs, the meter numbers and the combined grocery list. Always 200; `budget.status`
    is "unavailable" (with a message) when prices or the calendar can't be reached."""
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid time zone.") from exc
    return week.week_summary(user_id, start, timezone_name)
