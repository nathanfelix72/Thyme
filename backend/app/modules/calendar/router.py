"""Calendar / meal-plan API — Google Calendar connect + week events."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse

from app.modules.calendar import google_client

from app.modules.calendar.availability import (
    TimeWindow,
    weekly_availability,
    choose_cooking_slot,
)

from app.modules.calendar.app_credentials import (
    clear_stored_credentials,
    save_stored_credentials,
)
from app.modules.calendar.oauth_state import (
    DEFAULT_RETURN_TO,
    RETURN_TARGETS,
    decode_oauth_payload,
    encode_oauth_state,
    normalize_return_to,
)
from app.modules.calendar.schemas import (
    CalendarEvent,
    GoogleAppCredentialsUpdate,
    GoogleAuthUrl,
    GoogleStatus,
    WeekPlan,
    AvailabilityRequest,
    AvailabilityResponse,
    DailyAvailability,
    CookingWindow,
    CookingEventRequest,
    ScheduledCookingEvent,
    CookingEventResponse
)
from app.modules.shared import config
from app.modules.shared.auth import get_current_user_id
from app.modules.settings.store import get_store

router = APIRouter(prefix="/api/calendar", tags=["calendar"])


def _require_google_configured() -> None:
    if not google_client.google_configured():
        raise HTTPException(
            status_code=501,
            detail=(
                "Google Calendar isn’t set up for this app yet. "
                "Use the setup form on the Plan page (one-time)."
            ),
        )


def _status_for(user_id: str) -> GoogleStatus:
    settings = get_store().get(user_id)
    return GoogleStatus(
        configured=google_client.google_configured(),
        connected=bool(settings.google_refresh_token),
        email=settings.google_calendar_email,
        redirect_uri=google_client.redirect_uri(),
        can_configure=True,
    )


@router.get("/google/status", response_model=GoogleStatus)
def google_status(user_id: str = Depends(get_current_user_id)) -> GoogleStatus:
    return _status_for(user_id)


@router.put("/google/app-credentials", response_model=GoogleStatus)
def save_google_app_credentials(
    body: GoogleAppCredentialsUpdate,
    user_id: str = Depends(get_current_user_id),
) -> GoogleStatus:
    """One-time app setup: store Google OAuth Web client id/secret."""
    try:
        save_stored_credentials(body.client_id, body.client_secret)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _status_for(user_id)


@router.delete("/google/app-credentials", response_model=GoogleStatus)
def delete_google_app_credentials(
    user_id: str = Depends(get_current_user_id),
) -> GoogleStatus:
    """Remove UI-saved app credentials (env vars still apply if set)."""
    clear_stored_credentials()
    return _status_for(user_id)


@router.get("/google/auth-url", response_model=GoogleAuthUrl)
def google_auth_url(
    return_to: str | None = Query(
        default=None,
        description="Where the callback sends the browser afterwards: 'plan' (default) or 'setup'.",
    ),
    user_id: str = Depends(get_current_user_id),
) -> GoogleAuthUrl:
    _require_google_configured()
    state = encode_oauth_state(user_id, normalize_return_to(return_to))
    return GoogleAuthUrl(url=google_client.build_auth_url(state))


@router.get("/google/callback")
def google_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Browser redirect from Google — no Cognito header; user_id is in state."""
    frontend = f"{config.FRONTEND_ORIGIN}{RETURN_TARGETS[DEFAULT_RETURN_TO]}"

    if error:
        qs = urlencode({"google": "error", "detail": error})
        return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)

    if not code or not state:
        qs = urlencode({"google": "error", "detail": "missing_code_or_state"})
        return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)

    try:
        payload = decode_oauth_payload(state)
    except ValueError:
        qs = urlencode({"google": "error", "detail": "invalid_state"})
        return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)

    user_id = payload["user_id"]
    # The state is signed, so its return_to is trusted; every outcome from here
    # on (success or failure) goes back to where the user started the flow.
    frontend = f"{config.FRONTEND_ORIGIN}{RETURN_TARGETS[payload['return_to']]}"

    if not google_client.google_configured():
        qs = urlencode({"google": "error", "detail": "not_configured"})
        return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)

    try:
        tokens = google_client.exchange_code(code)
    except Exception:  # noqa: BLE001 — surface as redirect, not JSON 500
        qs = urlencode({"google": "error", "detail": "token_exchange_failed"})
        return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)

    # A Drive-only grant (no Calendar scope) is kept out of the Calendar settings so Plan
    # doesn't look connected; a combined grant falls through and is stored as usual.
    from app.modules.drive import access as drive_access

    if drive_access.record_grant(user_id, tokens):
        return RedirectResponse(url=f"{frontend}?{urlencode({'google': 'connected'})}", status_code=302)

    refresh = tokens.get("refresh_token")
    access = tokens.get("access_token")
    if not refresh:
        store = get_store()
        existing = store.get(user_id)
        refresh = existing.google_refresh_token
    if not refresh:
        qs = urlencode({"google": "error", "detail": "no_refresh_token"})
        return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)

    email: str | None = None
    if access:
        try:
            email = google_client.fetch_user_email(str(access))
        except Exception:  # noqa: BLE001
            email = None

    store = get_store()
    settings = store.get(user_id)
    settings.google_refresh_token = str(refresh)
    if email:
        settings.google_calendar_email = email
    store.save(settings)

    qs = urlencode({"google": "connected"})
    return RedirectResponse(url=f"{frontend}?{qs}", status_code=302)


@router.delete("/google", response_model=GoogleStatus)
def google_disconnect(user_id: str = Depends(get_current_user_id)) -> GoogleStatus:
    store = get_store()
    settings = store.get(user_id)
    # If this token also carries Drive, keep Drive working on its own.
    from app.modules.drive import access as drive_access

    drive_access.adopt_if_drive(user_id, settings.google_refresh_token)
    settings.google_refresh_token = None
    settings.google_calendar_email = None
    store.save(settings)
    google_client.forget_cached()  # no kept token outlives the connection
    return _status_for(user_id)


@router.get("/week", response_model=WeekPlan)
def week_plan(
    start: str | None = Query(
        default=None,
        description="Week start date YYYY-MM-DD (defaults to Monday of current week).",
    ),
    user_id: str = Depends(get_current_user_id),
) -> WeekPlan:
    settings = get_store().get(user_id)
    if not settings.google_refresh_token:
        week_start, week_end = google_client.week_bounds(_parse_start(start))
        return WeekPlan(
            connected=False,
            start=week_start.isoformat(),
            end=week_end.isoformat(),
            email=None,
            events=[],
        )

    _require_google_configured()

    try:
        week_start, week_end, raw_events = google_client.list_week_events(
            settings.google_refresh_token,
            start=_parse_start(start),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return WeekPlan(
        connected=True,
        start=week_start.isoformat(),
        end=week_end.isoformat(),
        email=settings.google_calendar_email,
        events=[CalendarEvent(**ev) for ev in raw_events],
    )


def _parse_start(start: str | None) -> date | None:
    if not start:
        return None
    try:
        return date.fromisoformat(start)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail="start must be YYYY-MM-DD"
        ) from exc


# ==================================================
# MEAL PLANNING AVAILABILITY
# ==================================================

# Convert internal time windows into API response objects.

def _to_cooking_window(window: TimeWindow) -> CookingWindow:
    return CookingWindow(
        start=window.start,
        end=window.end,
        duration_minutes=window.duration_minutes,
    )


@router.post("/availability", response_model=AvailabilityResponse)
def get_cooking_availability(
    body: AvailabilityRequest,
    user_id: str = Depends(get_current_user_id),
) -> AvailabilityResponse:
    """Calculate cooking availability using Google Calendar."""

    # Retrieve calendar credentials for the authenticated user.
    settings = get_store().get(user_id)

    if not settings.google_refresh_token:
        raise HTTPException(
            status_code=400,
            detail="Connect Google Calendar before requesting availability.",
        )

    _require_google_configured()

    # Validate the user's time zone and cooking preferences.
    try:
        zone = ZoneInfo(body.timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid time zone.",
        ) from exc

    if (
        body.cooking_start.tzinfo is not None
        or body.meal_time.tzinfo is not None
    ):
        raise HTTPException(
            status_code=400,
            detail="Cooking and meal times must be local clock times.",
        )

    if body.cooking_start >= body.meal_time:
        raise HTTPException(
            status_code=400,
            detail="Cooking must start before the preferred meal time.",
        )

    # Determine the requested date range.
    # The end date is exclusive.
    end_date = body.start_date + timedelta(days=body.days)

    query_start = datetime.combine(
        body.start_date,
        body.cooking_start,
        tzinfo=zone,
    )

    query_end = datetime.combine(
        end_date - timedelta(days=1),
        body.meal_time,
        tzinfo=zone,
    )

    # Expand the calendar query to include transition buffers.
    # This ensures events just outside the cooking window
    # are still considered when calculating availability.
    buffer = timedelta(minutes=body.buffer_minutes)

    query_start = query_start.astimezone(timezone.utc) - buffer
    query_end = query_end.astimezone(timezone.utc) + buffer

    # Retrieve actual busy intervals while respecting
    # the user's saved calendar preferences.
    try:
        busy_windows = google_client.list_busy_windows(
            settings.google_refresh_token,
            start=query_start,
            end=query_end,
            inactive_calendar_ids=settings.inactive_calendar_ids,
        )
    # Report invalid calendar selections to the user.
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
    # Handle failures communicating with Google Calendar.
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=(
                "Unable to retrieve Google Calendar availability. "
                "Check your calendar connection and try again."
            ),
        ) from exc

    # Calculate uninterrupted cooking windows for each day.
    availability = weekly_availability(
        start_date=body.start_date,
        busy_windows=busy_windows,
        timezone_name=body.timezone_name,
        cooking_start=body.cooking_start,
        meal_time=body.meal_time,
        days=body.days,
        buffer_minutes=body.buffer_minutes,
        minimum_minutes=body.minimum_minutes,
    )

    daily_results: list[DailyAvailability] = []

    # Build a structured availability summary for each day.
    for day, windows in availability.items():

        total_minutes = sum(
            window.duration_minutes for window in windows
        )

        longest_minutes = max(
            (window.duration_minutes for window in windows),
            default=0,
        )

        suggested_slot = None

        # If a recipe duration was provided, determine
        # whether the recipe fits the user's schedule.
        if body.recipe_duration_minutes is not None:

            slot = choose_cooking_slot(
                windows,
                body.recipe_duration_minutes,
            )

            if slot is not None:
                suggested_slot = _to_cooking_window(slot)

        daily_results.append(
            DailyAvailability(
                date=day,
                available_windows=[
                    _to_cooking_window(window)
                    for window in windows
                ],
                total_available_minutes=total_minutes,
                longest_available_minutes=longest_minutes,
                suggested_slot=suggested_slot,
            )
        )

    # Return the completed availability report.
    return AvailabilityResponse(
        connected=True,
        start_date=body.start_date,
        end_date=end_date,
        timezone_name=body.timezone_name,
        cooking_start=body.cooking_start,
        meal_time=body.meal_time,
        buffer_minutes=body.buffer_minutes,
        recipe_duration_minutes=body.recipe_duration_minutes,
        availability=daily_results,
    )


# ==================================================
# COOKING EVENT SCHEDULING
# ==================================================

@router.post(
    "/cooking-events",
    response_model=CookingEventResponse,
    status_code=201,
)
def schedule_cooking_event(
    body: CookingEventRequest,
    user_id: str = Depends(get_current_user_id),
    timezone_name: str | None = None,
) -> CookingEventResponse:
    """Schedule an approved cooking session on Google Calendar."""

    # Require confirmation before creating an event.
    if not body.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Confirm the cooking session before scheduling.",
        )

    # Retrieve the authenticated user's calendar connection.
    settings = get_store().get(user_id)

    if not settings.google_refresh_token:
        raise HTTPException(
            status_code=400,
            detail="Connect Google Calendar before scheduling meals.",
        )

    _require_google_configured()

    # Validate the meal name and requested cooking period.
    meal_name = body.meal_name.strip()

    if not meal_name:
        raise HTTPException(
            status_code=400,
            detail="Meal name cannot be empty.",
        )

    try:
        window = TimeWindow(body.start, body.end)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    start_utc = window.start.astimezone(timezone.utc)
    end_utc = window.end.astimezone(timezone.utc)

    # Prevent invalid or unreasonable scheduling requests.
    if start_utc <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=400,
            detail="Cannot schedule a meal in the past.",
        )

    if window.duration_minutes < 1:
        raise HTTPException(
            status_code=400,
            detail="Cooking sessions must be at least one minute.",
        )

    if end_utc - start_utc > timedelta(hours=24):
        raise HTTPException(
            status_code=400,
            detail="Cooking sessions cannot exceed 24 hours.",
        )

    # Generate a consistent event ID for identical requests.
    # This helps prevent duplicate events when retrying.
    event_key = (
        f"{user_id}|"
        f"{meal_name.casefold()}|"
        f"{start_utc.isoformat()}|"
        f"{end_utc.isoformat()}"
    )

    event_id = hashlib.sha256(
        event_key.encode("utf-8")
    ).hexdigest()

    # This exact event already there (a retry, or a second "Add to calendar") is a success, not a conflict
    # with itself.
    try:
        same = next((e for e in google_client.list_thyme_cooking_events(
            settings.google_refresh_token, start=window.start, end=window.end, include_prep=True,
        ) if e.get("event_id") == event_id), None)
    except Exception:  # noqa: BLE001 - the checks below still run, and report their own errors
        same = None
    if same:
        return CookingEventResponse(
            success=True,
            message=f"{meal_name} is already on your Google Calendar.",
            event=ScheduledCookingEvent(
                event_id=event_id, meal_name=meal_name, title=same.get("title") or f"Cook: {meal_name}",
                start=window.start, end=window.end, duration_minutes=window.duration_minutes,
                calendar_id="primary", html_link=None,
            ),
        )

    # Recheck live availability immediately before scheduling.
    buffer = timedelta(minutes=body.buffer_minutes)

    try:
        busy_windows = google_client.list_busy_windows(
            settings.google_refresh_token,
            start=start_utc - buffer,
            end=end_utc + buffer,
            inactive_calendar_ids=settings.inactive_calendar_ids,
            include_primary=True,
        )

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to verify calendar availability.",
        ) from exc

    # Reject cooking sessions that overlap existing events
    # or their requested transition buffers.
    for busy_window in busy_windows:

        busy_start = busy_window.start.astimezone(
            timezone.utc
        ) - buffer

        busy_end = busy_window.end.astimezone(
            timezone.utc
        ) + buffer

        if start_utc < busy_end and end_utc > busy_start:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This cooking time conflicts with an "
                    "existing calendar event. "
                    "Please choose another time."
                ),
            )

    # Recheck the entire local cooking date immediately before creating an event.
    # The browser supplies the same IANA zone used to generate the proposal.
    # Older callers fall back to the offset supplied with the cooking start.
    try:
        zone = ZoneInfo(timezone_name) if timezone_name else window.start.tzinfo
        local_date = window.start.astimezone(zone).date()
        day_start = datetime.combine(local_date, datetime.min.time(), tzinfo=zone)
        day_end = datetime.combine(local_date + timedelta(days=1), datetime.min.time(), tzinfo=zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid cooking time zone.") from exc

    try:
        existing_meals = google_client.list_thyme_cooking_events(
            settings.google_refresh_token, start=day_start, end=day_end,
        )
        already_scheduled = [
            event for event in existing_meals
            if datetime.fromisoformat(event["start"]).astimezone(zone).date() == local_date
        ]
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to verify whether a meal is already scheduled. No new event was created.",
        ) from exc

    if already_scheduled and body.event_type == "cooking":  # prep steps aren't a day's meal
        raise HTTPException(
            status_code=409,
            detail="A Thyme meal is already scheduled for this day. Change it in Google Calendar first.",
        )

    # Create the approved event on Google Calendar.
    try:
        created_event = google_client.create_cooking_event(
            settings.google_refresh_token,
            meal_name=meal_name,
            start=window.start,
            end=window.end,
            event_id=event_id,
            description=body.description,
            **({"recipe_id": body.recipe_id} if body.recipe_id else {}),
            **({"title": body.title} if body.title else {}),
            **({"event_type": body.event_type} if body.event_type != "cooking" else {}),
            **({"serves_date": body.serves_date.isoformat()} if body.serves_date else {}),
            **({"batch": body.batch} if body.batch else {}),
        )

    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail=str(exc),
        ) from exc

    except FileExistsError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to create the Google Calendar event.",
        ) from exc

    # Return the successfully scheduled cooking session.
    return CookingEventResponse(
        success=True,
        message=f"{meal_name} was added to your Google Calendar.",
        event=ScheduledCookingEvent(
            event_id=created_event["id"],
            meal_name=meal_name,
            title=created_event.get(
                "summary",
                f"Cook: {meal_name}",
            ),
            start=window.start,
            end=window.end,
            duration_minutes=window.duration_minutes,
            calendar_id="primary",
            html_link=created_event.get("htmlLink"),
        ),
    )

# ==================================================
# CONVERSATIONAL MEAL PLANNING ENDPOINT
# ==================================================

import logging
from zoneinfo import ZoneInfoNotFoundError

from app.modules.calendar import warmup
from app.modules.calendar.agent import (
    run_agent,
    ChatMessage,
)

from app.modules.calendar.schemas import (
    AgentChatRequest,
    AgentChatResponse,
)


@router.post("/chat", response_model=AgentChatResponse)
def calendar_chat(
    body: AgentChatRequest,
    user_id: str = Depends(get_current_user_id),
) -> AgentChatResponse:
    """Process a conversational meal planning request."""

    try:
        # Convert frontend conversation history.
        history = [
            ChatMessage(
                role=message.role,
                content=message.content,
            )
            for message in body.history
        ]

        # The Plan page (it sends its settings): the planner agent plans and changes the week.
        if body.settings is not None:
            from app.modules.calendar import agent_plan
            from app.modules.calendar.agent import current_editable_plan

            ZoneInfo(body.timezone_name)
            current = current_editable_plan(history, body.timezone_name)
            try:
                found = agent_plan.handle(user_id, body.message, body.timezone_name, current, body.settings)
            except agent_plan.PlanFailed as exc:
                found = {"message": str(exc), "action": "respond", "decision": {"action": "respond"}}
            return AgentChatResponse.model_validate(found)

        # Run the agent for the authenticated user.
        with warmup.planning():
            result = run_agent(
                user_id=user_id,
                message=body.message,
                timezone_name=body.timezone_name,
                history=history,
                settings=body.settings,
            )

        return AgentChatResponse.model_validate(result)

    except ZoneInfoNotFoundError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid timezone.",
        ) from exc

    except ValueError as exc:
        logging.getLogger(__name__).warning(
            "Meal planning request failed.",
            exc_info=True,
        )

        raise HTTPException(
            status_code=400,
            detail=(
                "Unable to process the meal planning request. "
                "Check your request and AI provider settings."
            ),
        ) from exc

    except Exception as exc:
        logging.getLogger(__name__).exception(
            "Calendar chat agent failed."
        )

        raise HTTPException(
            status_code=502,
            detail=(
                "Thyme could not complete your request. "
                "Check your AI provider and calendar connection."
            ),
        ) from exc