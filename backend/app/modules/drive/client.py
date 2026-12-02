"""Read-only Google Drive v3 client. It can only issue GET requests; it never writes to Drive."""

from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from app.modules.recipes.smart_import import SourceLoadError

API = "https://www.googleapis.com/drive/v3"
RETRY_STATUSES = {429, 500, 502, 503, 504}
RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "sharingRateLimitExceeded"}
MAX_ATTEMPTS = 5

# Tests inject a MockTransport here; None means the real network.
_TRANSPORT: httpx.BaseTransport | None = None
# Backoff sleeper, replaceable in tests.
sleep: Callable[[float], None] = time.sleep


class DriveError(SourceLoadError):
    """A Drive problem with a message that is safe to show. `code` lets callers branch."""

    def __init__(self, message: str, code: str = "error", status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _reason(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        errors = (body.get("error") or {}).get("errors") or []
        return str(errors[0].get("reason")) if errors else str((body.get("error") or {}).get("status") or "")
    except Exception:  # noqa: BLE001
        return ""


class DriveClient:
    def __init__(self, token_getter: Callable[[], str]) -> None:
        self._token = token_getter  # called per request: long jobs outlive one access token

    def _request(self, path: str, params: dict[str, Any], *, max_bytes: int | None = None) -> httpx.Response:
        url = path if path.startswith("http") else f"{API}{path}"
        last: httpx.Response | None = None
        for attempt in range(MAX_ATTEMPTS):
            with httpx.Client(timeout=60.0, transport=_TRANSPORT) as client:
                with client.stream(
                    "GET", url, params=params, headers={"Authorization": f"Bearer {self._token()}"}
                ) as resp:
                    if resp.status_code < 400:
                        body = bytearray()
                        for chunk in resp.iter_bytes():
                            body.extend(chunk)
                            if max_bytes is not None and len(body) > max_bytes:
                                raise DriveError("file is larger than the 10 MB limit", code="too_large")
                        return httpx.Response(resp.status_code, content=bytes(body), headers=resp.headers)
                    resp.read()
                    last = httpx.Response(resp.status_code, content=resp.content, headers=resp.headers)
            reason = _reason(last)
            if last.status_code in RETRY_STATUSES or (last.status_code == 403 and reason in RATE_REASONS):
                if attempt < MAX_ATTEMPTS - 1:
                    wait = float(last.headers.get("Retry-After") or 0) or float(2**attempt)
                    sleep(min(wait, 30.0))
                    continue
                raise DriveError(
                    "Google is limiting requests right now. Wait a few minutes and try again.",
                    code="rate_limited",
                    status=429,
                )
            break
        assert last is not None
        self._raise(last)
        raise DriveError("Unexpected response from Google Drive.")  # pragma: no cover

    @staticmethod
    def _raise(resp: httpx.Response) -> None:
        reason = _reason(resp)
        if resp.status_code == 401:
            raise DriveError("Google Drive access expired. Reconnect Google Drive.", code="reconnect", status=401)
        if resp.status_code == 404:
            raise DriveError(
                "Folder or file not found, or your Google account doesn't have access to it.",
                code="not_found",
                status=404,
            )
        if resp.status_code == 403:
            if reason in ("exportSizeLimitExceeded",) or "export" in reason.lower():
                raise DriveError("too large for Google to export (10 MB limit)", code="export_too_large")
            if reason in ("insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT") or "scope" in reason.lower():
                raise DriveError("Thyme doesn't have Drive permission. Reconnect Google Drive.", code="reconnect", status=403)
            if reason == "fileNotDownloadable":
                raise DriveError("the owner has disabled downloading this file", code="not_downloadable")
            raise DriveError("Google denied access to that item.", code="forbidden", status=403)
        raise DriveError(f"Google Drive returned an error ({resp.status_code}).", code="error", status=502)

    # --- the only operations: all GET ---------------------------------------

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request(path, {"supportsAllDrives": "true", **(params or {})}).json()

    def get_bytes(self, path: str, params: dict[str, Any], *, max_bytes: int) -> bytes:
        return self._request(path, {"supportsAllDrives": "true", **params}, max_bytes=max_bytes).content
