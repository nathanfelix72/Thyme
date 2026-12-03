"""Budget API: saved budget, per-recipe cost estimates, and the weekly view of confirmed meals."""

from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.modules.budget import service, spending, timesaved, week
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
    summary = week.week_summary(user_id, start, timezone_name)
    summary["time_saved"] = timesaved.week_summary(user_id, summary["week_start"])  # None until a plan is approved for the week
    return summary


@router.get("/spent")
def budget_spent(
    start: date | None = None,
    timezone_name: str = "America/Boise",
    user_id: str = Depends(get_current_user_id),
) -> dict:
    """Carts marked as ordered in the week containing `start` (default: this week),
    their actual totals, and what's left of the weekly budget."""
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid time zone.") from exc
    return spending.week_spending(user_id, start, timezone_name)


class PlanningSessionBody(BaseModel):
    client_id: str = Field(min_length=8, max_length=64, pattern=r"^[\w-]+$")  # one per plan, so a retry doesn't double-count
    meals_planned: int = Field(ge=1, le=31)
    seconds_taken: float = Field(ge=0, le=timesaved.MAX_SECONDS, allow_inf_nan=False)
    first_meal_date: date
    approved_on: date  # the browser's local date
    priced: bool = False  # the plan had prices (a price check was part of what Thyme did)


@router.post("/planning-sessions", status_code=201)
def log_planning_session(body: PlanningSessionBody, user_id: str = Depends(get_current_user_id)) -> dict:
    """Record an approved plan: how long it took, and the estimated time saved. Idempotent per client_id."""
    session = timesaved.new_session(
        body.client_id, meals_planned=body.meals_planned, seconds_taken=body.seconds_taken, priced=body.priced,
        first_meal_date=body.first_meal_date, approved_on=body.approved_on,
    )
    timesaved.get_planning_session_store().add(user_id, session)
    return {
        "session_id": session.session_id,
        "meals_planned": session.meals_planned,
        "minutes_planned": session.minutes_planned,
        "baseline_minutes": session.baseline_minutes,
        "minutes_saved": session.minutes_saved,
        "assumptions": timesaved.ASSUMPTIONS,
    }


@router.get("/time-saved")
def time_saved(month: str | None = None, user_id: str = Depends(get_current_user_id)) -> dict:
    """Totals for a month ("YYYY-MM", default: the current one)."""
    if month is not None and not (len(month) == 7 and month[4] == "-" and month[:4].isdigit() and month[5:].isdigit()):
        raise HTTPException(status_code=400, detail="month must look like 2030-03.")
    return timesaved.month_summary(user_id, month or date.today().strftime("%Y-%m"))
