"""A user's own Kroger access token, refreshed and saved when needed."""

from __future__ import annotations

import threading
import time

from app.modules.settings.store import get_store
from app.modules.shop import kroger_client
from app.modules.shop.kroger_client import KrogerAuthError, KrogerError

_EXPIRY_MARGIN = 60

# Kroger replaces the refresh token on use, so two refreshes must never overlap.
_lock = threading.Lock()
# user_id -> (refresh token it belongs to, access token, monotonic expiry)
_cache: dict[str, tuple[str, str, float]] = {}


def forget(user_id: str) -> None:
    """Drop a cached access token that Kroger has refused."""
    with _lock:
        _cache.pop(user_id, None)


def user_access_token(user_id: str) -> str:
    with _lock:
        refresh = get_store().get(user_id).kroger_refresh_token
        if not refresh:
            _cache.pop(user_id, None)
            raise KrogerAuthError("Connect your Kroger account on the Kroger Connection tab of your Profile.")

        cached = _cache.get(user_id)
        if cached and cached[0] == refresh and time.monotonic() < cached[2]:
            return cached[1]

        data = kroger_client.refresh_user_token(refresh)
        access = data.get("access_token")
        latest = str(data.get("refresh_token") or refresh)

        # Re-read so other settings saved meanwhile are not overwritten.
        store = get_store()
        settings = store.get(user_id)
        if settings.kroger_refresh_token != refresh:
            raise KrogerAuthError("Your Kroger connection changed. Try again.")
        if latest != refresh:
            settings.kroger_refresh_token = latest
            store.save(settings)

        if not access:
            raise KrogerError("Kroger did not return an access token.")
        try:
            lifetime = int(data.get("expires_in") or 0)
        except (TypeError, ValueError):
            lifetime = 0
        expiry = time.monotonic() + max(0, lifetime - _EXPIRY_MARGIN)
        _cache[user_id] = (latest, str(access), expiry)
        return str(access)
