"""Google Calendar OAuth + events helpers."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx

from app.modules.calendar.app_credentials import (
    GoogleAppCredentials,
    resolve_credentials,
)
from app.modules.shared import config
from app.modules.calendar.availability import TimeWindow

# Google Calendar permissions for reading calendars
# and managing events on calendars the user owns.
CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
CALENDAR_WRITE_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"

GOOGLE_CALENDAR_SCOPES = (
    f"{CALENDAR_READONLY_SCOPE} {CALENDAR_WRITE_SCOPE}"
)
# Requested only when a user clicks "Connect Google Drive" (Smart import); never with Calendar.
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_LIST_URL = (
    "https://www.googleapis.com/calendar/v3/users/me/calendarList"
)
GOOGLE_PRIMARY_CAL_URL = "https://www.googleapis.com/calendar/v3/calendars/primary"
GOOGLE_FREEBUSY_URL = "https://www.googleapis.com/calendar/v3/freeBusy"

def get_credentials() -> GoogleAppCredentials | None:
    return resolve_credentials()


def google_configured() -> bool:
    return get_credentials() is not None


def redirect_uri() -> str:
    return config.GOOGLE_REDIRECT_URI


def build_auth_url(state: str, scopes: str | None = None) -> str:
    """scopes defaults to the Calendar scopes. include_granted_scopes=true makes Google
    return everything the user already granted too, so connecting one feature never
    drops another."""
    creds = get_credentials()
    if not creds:
        raise RuntimeError("Google OAuth is not configured")
    params = {
        "client_id": creds.client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": scopes or GOOGLE_CALENDAR_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str) -> dict[str, Any]:
    """Exchange authorization code for tokens. Returns token response dict."""
    creds = get_credentials()
    if not creds:
        raise RuntimeError("Google OAuth is not configured")
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "redirect_uri": redirect_uri(),
                "grant_type": "authorization_code",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google token exchange failed: {resp.text}")
        return resp.json()


def token_response(refresh_token: str) -> dict[str, Any]:
    """Refresh grant. The response carries `scope`: what this token can actually do."""
    creds = get_credentials()
    if not creds:
        raise RuntimeError("Google OAuth is not configured")
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google token refresh failed: {resp.text}")
        data = resp.json()
        if not data.get("access_token"):
            raise RuntimeError("Google token refresh returned no access_token")
        return data


# Loading a page reads the calendar several times. An access token lasts an
# hour and a calendar's id never changes, so they're kept instead of asked
# for on every read; the list of calendars is kept for a minute. In memory
# only; forget_cached() clears them.
_TOKEN_MARGIN_SECONDS = 300  # get a new token this long before it expires
_CALENDARS_SECONDS = 60
_KEEP = 500  # entries per cache, at most
_cache_lock = threading.Lock()
_tokens: dict[str, tuple[str, float]] = {}  # refresh token -> (access token, use until)
_primary: dict[str, str] = {}  # access token -> primary calendar id
_calendars: dict[str, tuple[list[dict[str, Any]], float]] = {}  # access token -> (calendars, until)


def _keep(cache: dict[str, Any], key: str, value: Any) -> None:
    """Lock held."""
    if len(cache) >= _KEEP:
        cache.clear()
    cache[key] = value


def forget_cached() -> None:
    """Drop every kept token, calendar id and calendar list (tests, disconnecting)."""
    with _cache_lock:
        _tokens.clear()
        _primary.clear()
        _calendars.clear()


def refresh_access_token(refresh_token: str) -> str:
    """An access token for this refresh token: the kept one until shortly
    before it expires, then a new one from Google."""
    with _cache_lock:
        kept = _tokens.get(refresh_token)
    if kept is not None and monotonic() < kept[1]:
        return kept[0]
    data = token_response(refresh_token)
    token = str(data["access_token"])
    life = float(data.get("expires_in") or 0) - _TOKEN_MARGIN_SECONDS
    if life > 0:
        with _cache_lock:
            _keep(_tokens, refresh_token, (token, monotonic() + life))
    return token


def fetch_user_email(access_token: str) -> str | None:
    """Primary calendar id is usually the account email."""
    with _cache_lock:
        kept = _primary.get(access_token)
    if kept is not None:
        return kept
    found = _fetch_user_email(access_token)
    if found:
        with _cache_lock:
            _keep(_primary, access_token, found)
    return found


def _fetch_user_email(access_token: str) -> str | None:
    with httpx.Client(timeout=20.0) as client:
        resp = client.get(
            GOOGLE_PRIMARY_CAL_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if resp.status_code >= 400:
            return None
        cal_id = resp.json().get("id")
        return str(cal_id) if cal_id else None


def week_bounds(start: date | None = None) -> tuple[date, date]:
    """Return [week_start, week_end) as dates. Weeks run Monday to Sunday."""
    anchor = start or date.today()
    week_start = anchor - timedelta(days=anchor.weekday())  # Mon=0
    week_end = week_start + timedelta(days=7)
    return week_start, week_end


def _events_url(calendar_id: str) -> str:
    return (
        "https://www.googleapis.com/calendar/v3/calendars/"
        f"{quote(calendar_id, safe='')}/events"
    )


def _list_calendars(client: httpx.Client, access_token: str) -> list[dict[str, Any]]:
    """The calendars the person can read, kept for a minute."""
    with _cache_lock:
        kept = _calendars.get(access_token)
    if kept is not None and monotonic() < kept[1]:
        return [dict(c) for c in kept[0]]
    found = _read_calendars(client, access_token)
    with _cache_lock:
        _keep(_calendars, access_token, (found, monotonic() + _CALENDARS_SECONDS))
    return [dict(c) for c in found]


def _read_calendars(client: httpx.Client, access_token: str) -> list[dict[str, Any]]:
    calendars: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, str] = {"maxResults": "250", "minAccessRole": "reader"}
        if page_token:
            params["pageToken"] = page_token
        resp = client.get(
            GOOGLE_CALENDAR_LIST_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Google calendarList.list failed: {resp.text}")
        data = resp.json()
        for item in data.get("items") or []:
            # Match Google Calendar UI: only calendars the user has selected/visible.
            if item.get("selected") is False:
                continue
            cal_id = item.get("id")
            if not cal_id:
                continue
            calendars.append(
                {
                    "id": str(cal_id),
                    "summary": str(
                        item.get("summaryOverride")
                        or item.get("summary")
                        or cal_id
                    ),
                    "color": item.get("backgroundColor") or item.get("colorId"),
                    "primary": bool(item.get("primary")),
                }
            )
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    if not calendars:
        calendars.append(
            {
                "id": "primary",
                "summary": "Primary",
                "color": None,
                "primary": True,
            }
        )
    return calendars


def _parse_event(
    item: dict[str, Any],
    *,
    calendar_id: str,
    calendar_name: str,
    calendar_color: str | None,
) -> dict[str, Any] | None:
    event_id = item.get("id")
    if not event_id:
        return None
    start_obj = item.get("start") or {}
    end_obj = item.get("end") or {}
    private = ((item.get("extendedProperties") or {}).get("private") or {})
    base = {
        "id": f"{calendar_id}:{event_id}",
        "title": str(item.get("summary") or "(No title)"),
        "calendar_id": calendar_id,
        "calendar_name": calendar_name,
        "calendar_color": calendar_color,
        "meal_name": private.get("thyme_meal_name"),
        "recipe_id": private.get("thyme_recipe_id"),
        "event_type": private.get("event_type"),
        "serves_date": private.get("thyme_serves_date"),
    }
    if "dateTime" in start_obj:
        return {
            **base,
            "start": str(start_obj["dateTime"]),
            "end": str(end_obj.get("dateTime")) if end_obj.get("dateTime") else None,
            "all_day": False,
        }
    if "date" in start_obj:
        return {
            **base,
            "start": str(start_obj["date"]),
            "end": str(end_obj.get("date")) if end_obj.get("date") else None,
            "all_day": True,
        }
    return None


def _list_calendar_events(
    client: httpx.Client,
    access_token: str,
    calendar: dict[str, Any],
    *,
    time_min: str,
    time_max: str,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, str] = {
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "250",
        }
        if page_token:
            params["pageToken"] = page_token
        resp = client.get(
            _events_url(str(calendar["id"])),
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
        )
        if resp.status_code >= 400:
            # Skip calendars the token can't read rather than failing the week.
            break
        data = resp.json()
        for item in data.get("items") or []:
            parsed = _parse_event(
                item,
                calendar_id=str(calendar["id"]),
                calendar_name=str(calendar["summary"]),
                calendar_color=calendar.get("color"),
            )
            if parsed:
                events.append(parsed)
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return events


def list_week_events(
    refresh_token: str,
    *,
    start: date | None = None,
) -> tuple[date, date, list[dict[str, Any]]]:
    week_start, week_end = week_bounds(start)
    access_token = refresh_access_token(refresh_token)

    time_min = datetime(
        week_start.year, week_start.month, week_start.day, tzinfo=timezone.utc
    ).isoformat()
    time_max = datetime(
        week_end.year, week_end.month, week_end.day, tzinfo=timezone.utc
    ).isoformat()

    events: list[dict[str, Any]] = []
    with httpx.Client(timeout=45.0) as client:
        calendars = _list_calendars(client, access_token)
        for calendar in calendars:
            events.extend(
                _list_calendar_events(
                    client,
                    access_token,
                    calendar,
                    time_min=time_min,
                    time_max=time_max,
                )
            )

    events.sort(key=lambda e: (e.get("start") or "", e.get("title") or ""))
    return week_start, week_end, events


# ==================================================
# CALENDAR AVAILABILITY
# ==================================================
# Retrieve occupied time intervals from Google Calendar.
# Unlike retrieving individual events, this does not
# require appointment titles or descriptions.

def _timed_events(client: httpx.Client, access_token: str, calendar_id: str, window: TimeWindow) -> list[tuple[str, TimeWindow, bool]]:
    """(title, time, all_day) for what free/busy would count on one calendar, minus the events Thyme made.
    Raises on errors."""
    found: list[tuple[str, TimeWindow, bool]] = []
    page = None
    while True:
        params = {
            "timeMin": window.start.astimezone(timezone.utc).isoformat(),
            "timeMax": window.end.astimezone(timezone.utc).isoformat(),
            "singleEvents": "true", "showDeleted": "false", "maxResults": "250",
        }
        if page:
            params["pageToken"] = page
        response = client.get(_events_url(calendar_id), headers={"Authorization": f"Bearer {access_token}"}, params=params)
        if response.status_code >= 400:
            raise RuntimeError(f"Unable to read your calendar ({response.status_code}).")
        data = response.json()
        zone = ZoneInfo(data.get("timeZone") or "UTC")
        for item in data.get("items", []):
            if item.get("status") == "cancelled" or item.get("transparency") == "transparent":
                continue
            if ((item.get("extendedProperties") or {}).get("private") or {}).get("source") == "thyme":
                continue
            if any(a.get("self") and a.get("responseStatus") == "declined" for a in item.get("attendees") or []):
                continue
            ends = []
            all_day = False
            for edge in (item.get("start") or {}, item.get("end") or {}):
                if edge.get("dateTime"):
                    ends.append(datetime.fromisoformat(edge["dateTime"].replace("Z", "+00:00")))
                elif edge.get("date"):  # an all-day event that shows as busy
                    all_day = True
                    ends.append(datetime.combine(date.fromisoformat(edge["date"]), time.min, tzinfo=zone))
            if len(ends) == 2 and ends[1] > ends[0]:
                found.append((str(item.get("summary") or ""), TimeWindow(ends[0], ends[1]), all_day))
        page = data.get("nextPageToken")
        if not page:
            return found


def list_event_titles(
    refresh_token: str, *, start: datetime, end: datetime, inactive_calendar_ids: list[str] | None = None,
) -> list[tuple[str, TimeWindow]]:
    """The timed events on the active calendars with their titles (not Thyme's own). A calendar that only
    shares free/busy is skipped."""
    window = TimeWindow(start, end)
    access_token = refresh_access_token(refresh_token)
    inactive = set(inactive_calendar_ids or [])
    with httpx.Client(timeout=30.0) as client:
        ids = [c["id"] for c in _list_calendars(client, access_token)
               if c["id"] not in inactive and not c["id"].lower().endswith("#holiday@group.v.calendar.google.com")]

        def read(calendar_id: str) -> list[tuple[str, TimeWindow]]:
            try:
                return [(title, when) for title, when, all_day
                        in _timed_events(client, access_token, calendar_id, window) if not all_day]
            except RuntimeError:
                return []

        # Each calendar is its own request: ask them all at once.
        with ThreadPoolExecutor(max_workers=max(1, min(8, len(ids)))) as pool:
            return [event for found in pool.map(read, ids) for event in found]


def list_busy_windows(
    refresh_token: str,
    *,
    start: datetime,
    end: datetime,
    inactive_calendar_ids: list[str] | None = None,
    include_primary: bool = False,
    ignore_thyme: bool = False,
) -> list[TimeWindow]:
    """Busy intervals on the active calendars. ignore_thyme leaves out Thyme's own meal and prep events (on the
    primary calendar, which free/busy can't filter, so that one is read event by event)."""

    # Make sure the requested period includes time zones
    # and represents a valid interval.
    query_window = TimeWindow(start, end)

    # Reuse the existing Google authentication function.
    access_token = refresh_access_token(refresh_token)

    busy_windows: list[TimeWindow] = []

    with httpx.Client(timeout=45.0) as client:

        # Retrieve the calendars visible to the user.
        # This reuses existing calendar function.
        calendars = _list_calendars(client, access_token)


        # Retrieve the user's inactive calendar preferences.
        inactive_ids = set(inactive_calendar_ids or [])

        # Exclude inactive calendars and informational
        # Google holiday calendars from availability.
        calendar_ids = list(dict.fromkeys(
            calendar["id"]
            for calendar in calendars
            if calendar["id"] not in inactive_ids
            and not calendar["id"].lower().endswith(
                "#holiday@group.v.calendar.google.com"
            )
        ))

                # Always check the destination calendar when
        # preparing to create a new cooking event.
        if include_primary:
            primary_id = fetch_user_email(access_token)

            if not primary_id:
                raise RuntimeError(
                    "Unable to identify the primary calendar."
                )

            if primary_id not in calendar_ids:
                calendar_ids.append(primary_id)

        # Prevent false availability when no calendars
        # are eligible to be checked.
        if not calendar_ids:
            raise ValueError(
                "No active calendars available. "
                "Activate at least one calendar on the Plan page."
            )

        # The primary calendar is read event by event, alongside free/busy
        # for the rest (two requests at once).
        reading = ThreadPoolExecutor(max_workers=1)
        primary_events = None
        if ignore_thyme:
            primary_id = fetch_user_email(access_token)
            if primary_id in calendar_ids:
                calendar_ids.remove(primary_id)
                primary_events = reading.submit(_timed_events, client, access_token, "primary", query_window)
        reading.shutdown(wait=False)

        # Google allows up to 50 calendars per FreeBusy
        # request, so divide larger lists into batches.
        for offset in range(0, len(calendar_ids), 50):

            batch = calendar_ids[offset:offset + 50]

            # Request busy intervals for the specified dates.
            response = client.post(
                GOOGLE_FREEBUSY_URL,
                headers={
                    "Authorization": f"Bearer {access_token}"
                },
                json={
                    "timeMin": query_window.start.astimezone(
                        timezone.utc
                    ).isoformat(),
                    "timeMax": query_window.end.astimezone(
                        timezone.utc
                    ).isoformat(),
                    "timeZone": "UTC",
                    "items": [
                        {"id": calendar_id}
                        for calendar_id in batch
                    ],
                    "calendarExpansionMax": 50,
                },
            )

            # Do not assume the user is available if
            # Google fails to retrieve their calendar.
            if response.status_code >= 400:
                raise RuntimeError(
                    "Google Calendar availability request failed "
                    f"({response.status_code})."
                )

            data = response.json()
            calendar_results = data.get("calendars", {})

            # Extract occupied time intervals from each calendar.
            for calendar_id in batch:

                result = calendar_results.get(calendar_id)

                if result is None or result.get("errors"):
                    raise RuntimeError(
                        "Unable to retrieve availability "
                        "for one of the user's calendars."
                    )

                if not isinstance(result.get("busy"), list):
                    raise RuntimeError(
                        "Google returned incomplete availability data."
                    )

                for interval in result["busy"]:

                    # Convert Google's timestamps into Python
                    # datetime objects with time zone information.
                    busy_start = datetime.fromisoformat(
                        interval["start"].replace("Z", "+00:00")
                    )

                    busy_end = datetime.fromisoformat(
                        interval["end"].replace("Z", "+00:00")
                    )

                    # Use the TimeWindow structure from
                    # our availability calculator.
                    busy_windows.append(
                        TimeWindow(
                            start=busy_start,
                            end=busy_end
                        )
                    )

        # The primary calendar's own events (read alongside, above).
        if primary_events is not None:
            busy_windows.extend(w for _, w, _ in primary_events.result())

    # Sort occupied intervals chronologically.
    busy_windows.sort(
        key=lambda window: window.start.astimezone(timezone.utc)
    )

    return busy_windows


# ==================================================
# COOKING EVENT CREATION
# ==================================================
# Add a cooking session to the user's primary
# Google Calendar after the user approves it.

def create_cooking_event(
    refresh_token: str,
    *,
    meal_name: str,
    start: datetime,
    end: datetime,
    event_id: str,
    description: str = "",
    recipe_id: str | None = None,
    title: str | None = None,
    event_type: str = "cooking",
    serves_date: str | None = None,
    batch: str | None = None,
) -> dict[str, Any]:

    # Validate the requested cooking session.
    meal_name = meal_name.strip()

    if not meal_name:
        raise ValueError("Meal name cannot be empty.")

    window = TimeWindow(start, end)

    # Prevent scheduling cooking sessions in the past.
    if window.start.astimezone(timezone.utc) <= datetime.now(
        timezone.utc
    ):
        raise ValueError("Cannot schedule a meal in the past.")

    # Reuse the existing Google authentication system.
    access_token = refresh_access_token(refresh_token)

    # Build the Google Calendar event.
    event = {
        "id": event_id,
        # `title` is used as written (busy-day steps: "Prep X (20 min)", "Cook X (double batch)").
        "summary": (title or "").strip() or f"Cook: {meal_name}",
        "description": (
            f"Meal planned with Thyme.\n\n{description}"
        ).strip(),
        "start": {
            "dateTime": window.start.isoformat(),
        },
        "end": {
            "dateTime": window.end.isoformat(),
        },
        "transparency": "opaque",
        "extendedProperties": {
            "private": {
                "source": "thyme",
                # "cooking" = the meal itself (one per day); "prep" = a step before it (busy days), which
                # never counts as the day's meal. serves_date is the dinner a prep step is for.
                "event_type": event_type,
                "thyme_meal_name": meal_name,
                # Which recipe this meal is, so the Budget page can price it later.
                **({"thyme_recipe_id": recipe_id} if recipe_id else {}),
                **({"thyme_serves_date": serves_date} if serves_date else {}),
                **({"thyme_batch": batch} if batch else {}),
            }
        },
    }

    # Create the event on the user's primary calendar.
    with httpx.Client(timeout=30.0) as client:

        response = client.post(
            _events_url("primary"),
            headers={
                "Authorization": f"Bearer {access_token}"
            },
            json=event,
        )

        # Handle missing calendar write permissions.
        if response.status_code == 403:
            raise PermissionError(
                "Google Calendar write access was denied. "
                "Check your permissions or reconnect Google Calendar."
            )

        # The id is made from the meal and its time, and Google keeps the id of a deleted event: bring that
        # one back, or the same meal could never be added again.
        if response.status_code == 409:
            url = f"{_events_url('primary')}/{event_id}"
            headers = {"Authorization": f"Bearer {access_token}"}
            existing = client.get(url, headers=headers)
            if existing.status_code < 400 and existing.json().get("status") == "cancelled":
                response = client.put(url, headers=headers, json={**event, "status": "confirmed"})
        # Prevent silently creating duplicate events.
        if response.status_code == 409:
            raise FileExistsError(
                "This calendar event already exists."
            )

        # Handle other Google Calendar errors.
        if response.status_code >= 400:
            raise RuntimeError(
                "Google Calendar event creation failed "
                f"({response.status_code})."
            )

        return response.json()



def list_thyme_cooking_events(refresh_token: str, *, start: datetime, end: datetime, include_prep: bool = False) -> list[dict[str, Any]]:
    """Read tagged cooking events from the primary calendar; fail closed on errors.
    Prep steps (busy days) are left out unless include_prep, so "one meal per day" checks ignore them."""
    window = TimeWindow(start, end)
    token = refresh_access_token(refresh_token)
    events = []
    page = None
    with httpx.Client(timeout=30.0) as client:
        while True:
            params = {
                'timeMin': window.start.astimezone(timezone.utc).isoformat(),
                'timeMax': window.end.astimezone(timezone.utc).isoformat(),
                'singleEvents': 'true', 'showDeleted': 'false', 'maxResults': '250',
                'privateExtendedProperty': ['source=thyme'] if include_prep else ['source=thyme', 'event_type=cooking'],
            }
            if page:
                params['pageToken'] = page
            response = client.get(_events_url('primary'), headers={'Authorization': f'Bearer {token}'}, params=params)
            if response.status_code >= 400:
                raise RuntimeError(f'Unable to check existing Thyme meals ({response.status_code}).')
            data = response.json()
            for item in data.get('items', []):
                private = (item.get('extendedProperties') or {}).get('private') or {}
                kind = private.get('event_type')
                if item.get('status') == 'cancelled' or private.get('source') != 'thyme' or kind not in (('cooking', 'prep') if include_prep else ('cooking',)):
                    continue
                title = str(item.get('summary') or 'Cooking session')
                raw_start = (item.get('start') or {}).get('dateTime')
                raw_end = (item.get('end') or {}).get('dateTime')
                if not raw_start or not raw_end:
                    raise RuntimeError('A Thyme cooking event has no valid timed interval. Check Google Calendar.')
                event_window = TimeWindow(datetime.fromisoformat(raw_start.replace('Z', '+00:00')), datetime.fromisoformat(raw_end.replace('Z', '+00:00')))
                events.append({'meal_name': private.get('thyme_meal_name') or title.removeprefix('Cook: '), 'start': event_window.start.isoformat(), 'end': event_window.end.isoformat(),
                               'event_id': item.get('id'), 'recipe_id': private.get('thyme_recipe_id') or None,
                               'event_type': kind, 'serves_date': private.get('thyme_serves_date') or None, 'batch': private.get('thyme_batch') or None,
                               'title': title})
            page = data.get('nextPageToken')
            if not page:
                break
    return sorted(events, key=lambda e: datetime.fromisoformat(e['start']).timestamp())


def delete_cooking_event(refresh_token: str, event_id: str) -> None:
    """Remove one event from the primary calendar. Already gone counts as done."""
    token = refresh_access_token(refresh_token)
    with httpx.Client(timeout=30.0) as client:
        response = client.delete(f"{_events_url('primary')}/{quote(event_id, safe='')}", headers={'Authorization': f'Bearer {token}'})
    if response.status_code >= 400 and response.status_code not in (404, 410):
        raise RuntimeError(f'Google Calendar could not delete the event ({response.status_code}).')
