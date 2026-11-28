"""Calendar / Google Calendar API schemas."""

from __future__ import annotations

from datetime import date, datetime, time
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
