"""Google Drive import for Smart import: /api/drive."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.modules.calendar import google_client
from app.modules.calendar.oauth_state import encode_oauth_state
from app.modules.drive import access, walker
from app.modules.drive.client import DriveClient, DriveError
from app.modules.drive.links import BadDriveLink, parse_drive_link
from app.modules.recipes import smart_import as si
from app.modules.recipes.smart_import_router import StartResponse, _skipped
from app.modules.shared.auth import get_current_user_id

logger = logging.getLogger("thyme")
router = APIRouter(prefix="/api/drive", tags=["drive"])


class DriveStatus(BaseModel):
    configured: bool
    connected: bool
    email: str | None = None
    mode: str | None = None  # "own" | "shared"
    needs_reconnect: bool = False
    can_revoke: bool = False  # True only when Drive has its own token Google can revoke


class AuthUrl(BaseModel):
    url: str


class DisconnectOut(BaseModel):
    mode: str | None
    message: str


class ImportIn(BaseModel):
    link: str


@router.get("/status", response_model=DriveStatus)
async def status(user_id: str = Depends(get_current_user_id)) -> DriveStatus:
    configured = google_client.google_configured()
    if not configured:
        return DriveStatus(configured=False, connected=False)

    def work() -> DriveStatus:
        session = access.resolve(user_id)
        if session is None:
            return DriveStatus(configured=True, connected=False, needs_reconnect=access.needs_reconnect(user_id))
        email = session.email or access.drive_email(session.access_token())
        return DriveStatus(
            configured=True, connected=True, email=email, mode=session.mode, can_revoke=session.mode == "own"
        )

    return await run_in_threadpool(work)


@router.get("/auth-url", response_model=AuthUrl)
def auth_url(user_id: str = Depends(get_current_user_id)) -> AuthUrl:
    if not google_client.google_configured():
        raise HTTPException(status_code=501, detail="Google isn't set up for this app yet. See the Plan page's one-time Google setup.")
    state = encode_oauth_state(user_id, "upload")
    return AuthUrl(url=google_client.build_auth_url(state, scopes=google_client.DRIVE_READONLY_SCOPE))


@router.delete("/connection", response_model=DisconnectOut)
async def disconnect(user_id: str = Depends(get_current_user_id)) -> DisconnectOut:
    return DisconnectOut(**await run_in_threadpool(access.disconnect, user_id))


@router.post("/import", response_model=StartResponse)
async def start_import(body: ImportIn, user_id: str = Depends(get_current_user_id)) -> StartResponse:
    try:
        file_id = parse_drive_link(body.link)
    except BadDriveLink as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def work() -> StartResponse:
        session = access.resolve(user_id)
        if session is None:
            raise DriveError("Connect Google Drive first.", code="reconnect", status=403)
        client = DriveClient(session.access_token)
        root = walker.get_item(client, file_id)
        sources, skipped, _name = walker.collect(client, root)
        job = si.start_job(user_id, sources, skipped)
        return StartResponse(job_id=job.id, files_total=job.files_total, skipped=_skipped(skipped))

    try:
        return await run_in_threadpool(work)
    except DriveError as exc:
        # Always a 4xx with a friendly message (never a 500), whatever Google answered.
        status = exc.status if 400 <= exc.status < 500 else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except si.SmartImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — a Drive hiccup must not become a stack trace
        logger.exception("Google Drive import failed unexpectedly")
        raise HTTPException(
            status_code=400,
            detail="Something went wrong reading Google Drive. Try again, and check the server log if it keeps happening.",
        ) from exc
