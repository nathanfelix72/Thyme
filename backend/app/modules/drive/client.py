"""Read-only Google Drive v3 client. It can only issue GET requests; it never writes to Drive."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.modules.recipes.smart_import import SourceLoadError

logger = logging.getLogger("thyme")

API = "https://www.googleapis.com/drive/v3"
RETRY_STATUSES = {429, 500, 502, 503, 504}
RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "sharingRateLimitExceeded"}
MAX_ATTEMPTS = 5
_DETAIL_CHARS = 200

# Tests inject a MockTransport here; None means the real network.
_TRANSPORT: httpx.BaseTransport | None = None
# Backoff sleeper, replaceable in tests.
sleep: Callable[[float], None] = time.sleep


class DriveError(SourceLoadError):
    """A Drive problem with a message that is safe to show. `code` lets callers branch.

    google_status / reason / google_message carry what Google itself said (when it said
    anything), for logs and tests; `status` is the HTTP status Thyme should answer with."""

    def __init__(
        self,
        message: str,
        code: str = "error",
        status: int = 400,
        *,
        google_status: int | None = None,
        reason: str = "",
        google_message: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.google_status = google_status
        self.reason = reason
        self.google_message = google_message


@dataclass
class _Reply:
    """A finished response: status, headers and the ALREADY-DECODED body.

    Deliberately not an httpx.Response. httpx decodes the body once while it is read; building
    a new Response around those bytes with the original Content-Encoding header would make it
    decode (gunzip) them a second time and raise DecodingError."""

    status: int
    headers: httpx.Headers
    content: bytes

    def json(self) -> Any:
        return json.loads(self.content or b"{}")


def _google_error(reply: _Reply) -> tuple[str, str]:
    """(reason, message) from Google's JSON error body; empty strings if it isn't JSON."""
    try:
        error = (reply.json() or {}).get("error") or {}
        if not isinstance(error, dict):
            return "", str(error)[:_DETAIL_CHARS]
        errors = error.get("errors") or []
        reason = str(errors[0].get("reason") or "") if errors and isinstance(errors[0], dict) else ""
        return reason or str(error.get("status") or ""), str(error.get("message") or "")[:_DETAIL_CHARS]
    except (ValueError, AttributeError, TypeError):
        return "", ""


class DriveClient:
    def __init__(self, token_getter: Callable[[], str]) -> None:
        self._token = token_getter  # called per request: long jobs outlive one access token

    def _request(self, path: str, params: dict[str, Any], *, max_bytes: int | None = None) -> _Reply:
        url = path if path.startswith("http") else f"{API}{path}"
        last: _Reply | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                with httpx.Client(timeout=60.0, transport=_TRANSPORT) as client:
                    with client.stream(
                        "GET", url, params=params, headers={"Authorization": f"Bearer {self._token()}"}
                    ) as resp:
                        if resp.status_code < 400:
                            body = bytearray()
                            for chunk in resp.iter_bytes():  # decoded (gunzipped) bytes
                                body.extend(chunk)
                                if max_bytes is not None and len(body) > max_bytes:
                                    raise DriveError("file is larger than the 10 MB limit", code="too_large")
                            return _Reply(resp.status_code, resp.headers, bytes(body))
                        resp.read()
                        last = _Reply(resp.status_code, resp.headers, resp.content)
            except httpx.HTTPError as exc:
                logger.warning("Google Drive request failed to complete (%s)", type(exc).__name__)
                if attempt < MAX_ATTEMPTS - 1:
                    sleep(float(2**attempt))
                    continue
                raise DriveError(
                    "Couldn't reach Google Drive. Check your connection and try again.",
                    code="unreachable",
                    status=400,
                ) from exc
            reason, _message = _google_error(last)
            if last.status in RETRY_STATUSES or (last.status == 403 and reason in RATE_REASONS):
                if attempt < MAX_ATTEMPTS - 1:
                    wait = float(last.headers.get("Retry-After") or 0) or float(2**attempt)
                    sleep(min(wait, 30.0))
                    continue
                if last.status == 429 or last.status == 403:
                    raise DriveError(
                        "Google is limiting requests right now. Wait a few minutes and try again.",
                        code="rate_limited",
                        status=429,
                        google_status=last.status,
                        reason=reason,
                        google_message=_message,
                    )
                # A 5xx that outlived every retry falls through to _raise ("Google had a problem").
            break
        assert last is not None
        self._raise(last, path)
        raise DriveError("Unexpected response from Google Drive.")  # pragma: no cover

    @staticmethod
    def _raise(reply: _Reply, path: str = "") -> None:
        """Turn a non-2xx Google reply into a DriveError, and log what Google said (no tokens)."""
        reason, message = _google_error(reply)
        logger.warning("Google Drive error: HTTP %s reason=%r message=%r path=%s", reply.status, reason, message, path.split("?")[0])
        extra = {"google_status": reply.status, "reason": reason, "google_message": message}
        detail = f" ({reason}: {message})" if reason and message else (f" ({reason or message})" if reason or message else "")
        if reply.status == 401:
            raise DriveError("Google Drive access expired. Reconnect Google Drive.", code="reconnect", status=401, **extra)
        if reply.status == 404:
            raise DriveError(
                "Folder or file not found, or your Google account doesn't have access to it.",
                code="not_found",
                status=404,
                **extra,
            )
        if reply.status == 403:
            if "export" in reason.lower():
                raise DriveError("too large for Google to export (10 MB limit)", code="export_too_large", **extra)
            if reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT") or "scope" in reason.lower():
                raise DriveError("Thyme doesn't have Drive permission. Reconnect Google Drive.", code="reconnect", status=403, **extra)
            if reason == "fileNotDownloadable":
                raise DriveError("the owner has disabled downloading this file", code="not_downloadable", **extra)
            if reason in ("accessNotConfigured", "SERVICE_DISABLED") or "has not been used" in message:
                raise DriveError(
                    "The Google Drive API isn't enabled for this app's Google Cloud project. "
                    "Enable it, wait a minute, and try again." + detail,
                    code="api_disabled",
                    status=403,
                    **extra,
                )
            raise DriveError(f"Google denied access to that item{detail}.", code="forbidden", status=403, **extra)
        if 400 <= reply.status < 500:
            raise DriveError(f"Google Drive couldn't read that request{detail}.", code="bad_request", status=400, **extra)
        # Google-side failure that outlived the retries: still a clean message, never a crash.
        raise DriveError(
            f"Google Drive had a problem (HTTP {reply.status}). Try again in a few minutes.",
            code="upstream",
            status=400,
            **extra,
        )

    # --- the only operations: all GET ---------------------------------------

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        reply = self._request(path, {"supportsAllDrives": "true", **(params or {})})
        try:
            data = reply.json()
        except ValueError as exc:
            logger.warning("Google Drive returned a non-JSON body for %s", path.split("?")[0])
            raise DriveError("Google Drive sent a reply Thyme couldn't read.", code="bad_reply") from exc
        return data if isinstance(data, dict) else {}

    def get_bytes(self, path: str, params: dict[str, Any], *, max_bytes: int) -> bytes:
        return self._request(path, {"supportsAllDrives": "true", **params}, max_bytes=max_bytes).content
