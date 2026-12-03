"""Calendar / Google Calendar API schemas."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Literal
from pydantic import BaseModel, Field, AwareDatetime
class GoogleStatus(BaseModel):
    configured: bool
    connected: bool
    email: str | None = None
    redirect_uri: str
    can_configure: bool = True


class GoogleAppCredentialsUpdate(BaseModel):
    client_id: str = Field(min_length=1)
    client_secret: str = Field(min_length=1)


class GoogleAuthUrl(BaseModel):
    url: str


class CalendarEvent(BaseModel):
    id: str
    title: str
    start: str
    end: str | None = None
    all_day: bool = False
    calendar_id: str | None = None
    calendar_name: str | None = None
    calendar_color: str | None = None
    meal_name: str | None = None
    recipe_id: str | None = None
    event_type: str | None = None
    serves_date: str | None = None


class WeekPlan(BaseModel):
    connected: bool
    start: str
    end: str
    email: str | None = None
    events: list[CalendarEvent] = Field(default_factory=list)


# ==================================================
# MEAL PLANNING AVAILABILITY SCHEMAS
# ==================================================

# Define the preferences used when requesting
# a user's cooking availability.

class AvailabilityRequest(BaseModel):
    start_date: date
    timezone_name: str
    cooking_start: time = time(16, 0)
    meal_time: time = time(18, 0)
    # Dinner time is a target: also look later (and a bit earlier) for the free slot nearest to it.
    flexible: bool = False
    days: int = Field(default=7, ge=1, le=31)
    buffer_minutes: int = Field(default=15, ge=0, le=120)
    minimum_minutes: int = Field(default=1, ge=1, le=1440)
    recipe_duration_minutes: int | None = Field(
        default=None, ge=1, le=1440
    )


# Represent an individual uninterrupted cooking window.

class CookingWindow(BaseModel):
    start: datetime
    end: datetime
    duration_minutes: int


# Represent all available cooking windows for one day,
# including a suggested slot if a recipe duration is provided.

class DailyAvailability(BaseModel):
    date: date
    available_windows: list[CookingWindow] = Field(
        default_factory=list
    )
    total_available_minutes: int = 0
    longest_available_minutes: int = 0
    suggested_slot: CookingWindow | None = None


# Return availability for the entire requested period.

class AvailabilityResponse(BaseModel):
    connected: bool
    start_date: date
    end_date: date
    timezone_name: str
    cooking_start: time
    meal_time: time
    buffer_minutes: int
    recipe_duration_minutes: int | None = None
    availability: list[DailyAvailability] = Field(
        default_factory=list
    )


# ==================================================
# COOKING EVENT SCHEMAS
# ==================================================

# Define the information required to schedule
# a cooking session on Google Calendar.

class CookingEventRequest(BaseModel):
    meal_name: str = Field(min_length=1, max_length=200)
    start: AwareDatetime
    end: AwareDatetime
    description: str = Field(default="", max_length=5000)
    buffer_minutes: int = Field(default=15, ge=0, le=120)
    confirmed: bool = False
    # The recipe this meal is (stored on the event so Budget can price it); optional for older callers.
    recipe_id: str | None = Field(default=None, max_length=200, pattern=r"^[\w.#:-]+$")
    # Busy-day steps: a custom title ("Prep Chili (20 min)"), whether this is the day's meal ("cooking") or a
    # step before it ("prep", which doesn't count as a meal), the dinner it serves, and a double batch.
    title: str | None = Field(default=None, max_length=200)
    event_type: Literal["cooking", "prep"] = "cooking"
    serves_date: date | None = None
    batch: Literal["double"] | None = None


# Represent a cooking event that has been
# successfully created on Google Calendar.

class ScheduledCookingEvent(BaseModel):
    event_id: str
    meal_name: str
    title: str
    start: datetime
    end: datetime
    duration_minutes: int
    calendar_id: str
    html_link: str | None = None


# Return the result of a cooking event
# scheduling request.

class CookingEventResponse(BaseModel):
    success: bool
    message: str
    event: ScheduledCookingEvent

# ==================================================
# CONVERSATIONAL MEAL PLANNING SCHEMAS
# ==================================================

from typing import Any, Literal


class AgentChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=12000)


class FixedMeal(BaseModel):
    date: date
    recipe_id: str = Field(min_length=1, max_length=200)


class PlanSettings(BaseModel):
    """What the Plan page fixes by code (calendar/plan_settings.py): the days, household, budget and the
    Customize panel's choices."""

    dates: list[date] = Field(min_length=1, max_length=14)
    servings: int | None = Field(default=None, ge=1, le=24)
    budget: float | None = Field(default=None, gt=0, lt=100000, allow_inf_nan=False)
    max_minutes: int | None = Field(default=None, ge=5, le=1440)
    leftovers: bool = True
    lunches: bool = False
    busy_style: Literal["auto", "slow_make_ahead", "leftovers", "quick"] | None = None
    no_time: bool = False  # "I have no time to cook": every night is a busy night
    strict_budget: bool = False  # a typed budget: if it can't be met, plan the cheapest and say so
    fixed: list[FixedMeal] = Field(default_factory=list, max_length=14)  # recipes the person is making
    # "Aim for" chips; None = the usual (fit my calendar, stay under budget)
    aims: list[Literal["calendar", "budget", "variety", "favorites", "quick", "saved"]] | None = None


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12000)
    timezone_name: str = Field(
        default="America/Boise",
        max_length=100,
    )
    history: list[AgentChatMessage] = Field(
        default_factory=list,
        max_length=12,
    )
    settings: PlanSettings | None = None


class AgentChatResponse(BaseModel):
    message: str
    action: str
    decision: dict[str, Any]
    data: Any = None
    requires_confirmation: bool = False
    calendar_events_created: int = 0
    pantry_updates: list[dict[str, Any]] = Field(default_factory=list)
