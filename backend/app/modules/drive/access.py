"""Who can use Drive, and with which token.

Two places a Drive-capable token can live:
  * the user's Calendar token (settings.google_refresh_token) once Drive was granted on top, or
  * a Drive-only token in DriveLink (user connected Drive without Calendar).
Which scopes a token really has is read from Google's refresh response (cached briefly),
so nothing about scopes is stored and removing access in Google's UI is noticed.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.modules.calendar import google_client
from app.modules.drive import client as drive_client
from app.modules.drive.link_store import DriveLink, get_drive_link_store
from app.modules.settings.store import get_store

logger = logging.getLogger("thyme")

DRIVE = google_client.DRIVE_READONLY_SCOPE
CACHE_SECONDS = 300.0
_CACHE: dict[str, tuple[float, str, frozenset[str]]] = {}  # token hash -> (expires, access, scopes)


@dataclass
class DriveSession:
    mode: str  # "own" (Drive-only token) | "shared" (same token as Calendar)
    email: str | None
    refresh_token: str

    def access_token(self) -> str:
        return token_info(self.refresh_token)[0]


def _key(refresh_token: str) -> str:
    return hashlib.sha256(refresh_token.encode()).hexdigest()


def forget(refresh_token: str | None = None) -> None:
    if refresh_token:
        _CACHE.pop(_key(refresh_token), None)
    else:
        _CACHE.clear()


def token_info(refresh_token: str) -> tuple[str, frozenset[str]]:
    """(access_token, granted scopes) for a refresh token. Raises RuntimeError if Google refuses it."""
    key = _key(refresh_token)
    hit = _CACHE.get(key)
    if hit and hit[0] > time.monotonic():
        return hit[1], hit[2]
    data = google_client.token_response(refresh_token)
    scopes = frozenset(str(data.get("scope") or "").split())
    ttl = min(CACHE_SECONDS, max(30.0, float(data.get("expires_in") or 3600) - 60))
    _CACHE[key] = (time.monotonic() + ttl, str(data["access_token"]), scopes)
    return str(data["access_token"]), scopes


def _has_drive(refresh_token: str) -> bool:
    try:
        return DRIVE in token_info(refresh_token)[1]
    except Exception:  # noqa: BLE001 — revoked / expired / unreachable
        return False


def resolve(user_id: str) -> DriveSession | None:
    link = get_drive_link_store().get(user_id)
    if link and link.refresh_token and _has_drive(link.refresh_token):
        return DriveSession("own", link.email, link.refresh_token)
    if link and link.disabled:
        return None
    settings = get_store().get(user_id)
    token = settings.google_refresh_token
    if token and _has_drive(token):
        return DriveSession("shared", settings.google_calendar_email, token)
    return None


def needs_reconnect(user_id: str) -> bool:
    """A Drive-only token exists but Google no longer honours it (expired or revoked)."""
    link = get_drive_link_store().get(user_id)
    return bool(link and link.refresh_token and not _has_drive(link.refresh_token))


def drive_email(access_token: str) -> str | None:
    try:
        with httpx.Client(timeout=20.0, transport=drive_client._TRANSPORT) as client:
            resp = client.get(
                f"{drive_client.API}/about",
                params={"fields": "user(emailAddress)"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        return (resp.json().get("user") or {}).get("emailAddress") if resp.status_code < 400 else None
    except Exception:  # noqa: BLE001
        return None


# ---- hooks used by the Calendar OAuth callback / disconnect ----------------


def record_grant(user_id: str, tokens: dict[str, Any]) -> bool:
    """Called with the token response of every Google OAuth callback.

    Returns True when the grant was Drive-only and was stored here (the caller must NOT put
    it in the Calendar settings). For a combined grant it clears any "stopped using Drive"
    flag and returns False so the caller stores the token as usual."""
    granted = set(str(tokens.get("scope") or "").split())
    if DRIVE not in granted:
        return False
    store = get_drive_link_store()
    existing = store.get(user_id)
    if google_client.CALENDAR_READONLY_SCOPE in granted:
        if existing:  # the combined Calendar token now serves Drive too
            forget(existing.refresh_token)
            store.put(DriveLink(user_id=user_id, refresh_token=None, email=existing.email, disabled=False))
        return False
    refresh = tokens.get("refresh_token")
    if not refresh:
        return False
    email = drive_email(str(tokens.get("access_token") or "")) if tokens.get("access_token") else None
    store.put(DriveLink(user_id=user_id, refresh_token=str(refresh), email=email, disabled=False))
    forget()
    return True


def adopt_if_drive(user_id: str, calendar_refresh_token: str | None) -> None:
    """Before the Calendar token is dropped: if it also carries Drive, keep it for Drive."""
    if not calendar_refresh_token:
        return
    try:
        store = get_drive_link_store()
        link = store.get(user_id)
        if (link and link.disabled) or not _has_drive(calendar_refresh_token):
            return
        email = get_store().get(user_id).google_calendar_email
        store.put(DriveLink(user_id=user_id, refresh_token=calendar_refresh_token, email=email, disabled=False))
    except Exception:  # noqa: BLE001 — never block a Calendar disconnect
        logger.warning("could not preserve Drive access on Calendar disconnect", exc_info=True)


def disconnect(user_id: str) -> dict[str, Any]:
    """Stop using Drive. Revokes a Drive-only token; for a token shared with Calendar Google
    cannot drop one permission, so Thyme just stops using it (and says so)."""
    store = get_drive_link_store()
    link = store.get(user_id)
    if link and link.refresh_token:
        try:
            with httpx.Client(timeout=20.0, transport=drive_client._TRANSPORT) as client:
                client.post("https://oauth2.googleapis.com/revoke", data={"token": link.refresh_token})
        except Exception:  # noqa: BLE001 — still forget it locally
            logger.warning("Google token revoke failed", exc_info=True)
        forget(link.refresh_token)
        store.delete(user_id)
        return {"mode": "own", "message": "Google Drive disconnected and its access revoked. Calendar is unaffected."}
    settings = get_store().get(user_id)
    if settings.google_refresh_token and _has_drive(settings.google_refresh_token):
        store.put(DriveLink(user_id=user_id, refresh_token=None, email=link.email if link else None, disabled=True))
        return {
            "mode": "shared",
            "message": (
                "Thyme has stopped using Google Drive. Google can't remove just one permission from a "
                "connection that Calendar also uses, so the permission stays on your Google account until "
                "you remove Thyme in Google Account → Security → Third-party access (that also disconnects "
                "Calendar; you can reconnect it afterwards)."
            ),
        }
    return {"mode": None, "message": "Google Drive wasn't connected."}
