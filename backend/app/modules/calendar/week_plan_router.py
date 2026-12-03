"""/api/plan: the Plan page's week strip (see calendar/week_plan.py). The planner itself is /api/calendar/chat."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.modules.calendar import eating_out, extras, slots, upcoming, warmup, week_plan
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
    """Each evening of the week (Open / Some time / Busy / Eating out), the prompt box's defaults.
    Always 200: a calendar that can't be read just has no busy info."""
    return week_plan.week_overview(user_id, start, _zone(timezone_name))


@router.post("/warmup", status_code=202)
def warm_up(background: BackgroundTasks, user_id: str = Depends(get_current_user_id)) -> dict:
    """Called when the Plan page opens: load the local model and search weights in the background."""
    background.add_task(warmup.warm, user_id)
    return {"warming": True}


class ClearBody(BaseModel):
    timezone_name: str = Field(default="America/Boise", max_length=64)
    event_ids: list[str] = Field(min_length=1, max_length=500)


def _calendar_call(work):
    try:
        return work()
    except upcoming.CalendarNotConnected as exc:
        raise HTTPException(status_code=400, detail="Connect Google Calendar first.") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail="Couldn't read your calendar. Nothing was deleted.") from exc


@router.get("/upcoming")
def get_upcoming(
    timezone_name: str = Query(default="America/Boise", max_length=64),
    user_id: str = Depends(get_current_user_id),
) -> dict:
    """The Thyme meals and prep steps that haven't started: what "Clear upcoming plans" would delete."""
    zone = _zone(timezone_name)
    return {"events": _calendar_call(lambda: upcoming.upcoming(user_id, zone))}


@router.post("/upcoming/clear")
def clear_upcoming(body: ClearBody, user_id: str = Depends(get_current_user_id)) -> dict:
    zone = _zone(body.timezone_name)
    return _calendar_call(lambda: upcoming.clear(user_id, zone, body.event_ids))


class ExtrasClearBody(BaseModel):
    timezone_name: str = Field(default="America/Boise", max_length=64)


@router.post("/extras/clear")
def clear_extras(body: ExtrasClearBody, user_id: str = Depends(get_current_user_id)) -> dict:
    """"Clear upcoming plans" also forgets kept lunches and no-cook dinners from today on."""
    return {"removed": extras.clear_from(user_id, datetime.now(ZoneInfo(_zone(body.timezone_name))).date())}


class SlotBody(BaseModel):
    date: date
    timezone_name: str = Field(default="America/Boise", max_length=64)
    recipe_id: str | None = Field(default=None, max_length=200)  # None = suggest a different dinner
    exclude: list[str] = Field(default_factory=list, max_length=100)


@router.post("/slot")
def post_slot(body: SlotBody, user_id: str = Depends(get_current_user_id)) -> dict:
    """A time for one dinner on one day, for "Edit week"."""
    zone = _zone(body.timezone_name)
    try:
        return slots.slot(user_id, body.date, zone, recipe_id=body.recipe_id, exclude=body.exclude)
    except slots.NoSuggestion as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ExtraMeal(BaseModel):
    date: date
    slot: Literal["lunch", "dinner"]
    title: str = Field(min_length=1, max_length=200)
    recipe_id: str | None = Field(default=None, max_length=200)
    leftovers: bool = False


class ExtrasBody(BaseModel):
    items: list[ExtraMeal] = Field(min_length=1, max_length=42)


@router.post("/extras")
def post_extras(body: ExtrasBody, user_id: str = Depends(get_current_user_id)) -> dict:
    """Lunches and no-cook dinners of an accepted plan: kept by Thyme, not put on the calendar."""
    extras.save(user_id, [item.model_dump(mode="json") for item in body.items])
    return {"saved": len(body.items)}


class EatingOutBody(BaseModel):
    date: date
    eating_out: bool


@router.post("/eating-out")
def post_eating_out(body: EatingOutBody, user_id: str = Depends(get_current_user_id)) -> dict:
    """"Mark as eating out" / "Undo" on a day card. Kept by Thyme; nothing goes on the calendar."""
    eating_out.mark(user_id, body.date, body.eating_out)
    return {"date": body.date.isoformat(), "eating_out": body.eating_out}
