"""Signed OAuth state binding a Cognito user_id to the Google callback."""

from __future__ import annotations

import json
import time
import uuid

from cryptography.fernet import InvalidToken

from app.modules.settings.store import _fernet

_STATE_TTL_SECONDS = 600

# Where the callback may send the browser afterwards. The state carries only a
# key from this allow-list (never a URL), so it can't be turned into an open
# redirect. Unknown values fall back to the default.
RETURN_TARGETS: dict[str, str] = {"plan": "/plan", "setup": "/setup", "upload": "/upload"}
DEFAULT_RETURN_TO = "plan"


def normalize_return_to(value: str | None) -> str:
    return value if value in RETURN_TARGETS else DEFAULT_RETURN_TO


def encode_oauth_state(user_id: str, return_to: str | None = None) -> str:
    payload = {
        "user_id": user_id,
        "return_to": normalize_return_to(return_to),
        "exp": int(time.time()) + _STATE_TTL_SECONDS,
        "nonce": uuid.uuid4().hex,
    }
    return _fernet().encrypt(json.dumps(payload).encode()).decode()


def decode_oauth_state(state: str) -> str:
    """Return user_id or raise ValueError if invalid/expired."""
    return str(decode_oauth_payload(state)["user_id"])


def decode_oauth_payload(state: str) -> dict:
    """Return ``{"user_id", "return_to"}`` or raise ValueError if invalid/expired."""
    try:
        raw = _fernet().decrypt(state.encode()).decode()
        payload = json.loads(raw)
    except (InvalidToken, json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Invalid OAuth state") from exc

    user_id = payload.get("user_id")
    exp = payload.get("exp")
    if not user_id or not isinstance(exp, int):
        raise ValueError("Invalid OAuth state payload")
    if int(time.time()) > exp:
        raise ValueError("OAuth state expired")
    return {
        "user_id": str(user_id),
        "return_to": normalize_return_to(payload.get("return_to")),
    }
