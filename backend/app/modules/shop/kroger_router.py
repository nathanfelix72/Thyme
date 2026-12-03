"""Kroger account link and preferred store (the Kroger Connection settings tab)."""

from __future__ import annotations

import json
import time

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query

from app.modules.settings.store import UserSettings, _fernet, get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shop import kroger_client
from app.modules.shop.schemas import (
    KrogerAuthUrl,
    KrogerConnect,
    KrogerStatus,
    KrogerStore,
    KrogerStoreList,
    KrogerStoreSelect,
)

router = APIRouter(prefix="/api/shop/kroger", tags=["shop"])

_STATE_PURPOSE = "kroger-connect"
_STATE_TTL_SECONDS = 600


def _encode_state(user_id: str) -> str:
    payload = {
        "purpose": _STATE_PURPOSE,
        "user_id": user_id,
        "exp": int(time.time()) + _STATE_TTL_SECONDS,
    }
    return _fernet().encrypt(json.dumps(payload).encode()).decode()


def _state_valid(state: str, user_id: str) -> bool:
    """True only for an unexpired state issued to this same signed-in user."""
    try:
        payload = json.loads(_fernet().decrypt(state.encode()))
    except (InvalidToken, ValueError):
        return False
    return (
        isinstance(payload, dict)
        and payload.get("purpose") == _STATE_PURPOSE
        and payload.get("user_id") == user_id
        and isinstance(payload.get("exp"), int)
        and time.time() <= payload["exp"]
    )


def _require_configured() -> None:
    if not kroger_client.configured():
        raise HTTPException(
            status_code=501, detail="Kroger isn’t set up for this app yet."
        )


def _bad_gateway(exc: kroger_client.KrogerError) -> HTTPException:
    return HTTPException(status_code=502, detail=str(exc))


def _status(settings: UserSettings) -> KrogerStatus:
    store = settings.kroger_store
    return KrogerStatus(
        configured=kroger_client.configured(),
        connected=bool(settings.kroger_refresh_token),
        store=KrogerStore(**store) if store else None,
    )


@router.get("/status", response_model=KrogerStatus)
def status(user_id: str = Depends(get_current_user_id)) -> KrogerStatus:
    return _status(get_store().get(user_id))


@router.get("/auth-url", response_model=KrogerAuthUrl)
def auth_url(user_id: str = Depends(get_current_user_id)) -> KrogerAuthUrl:
    _require_configured()
    return KrogerAuthUrl(url=kroger_client.build_auth_url(_encode_state(user_id)))


@router.post("/connect", response_model=KrogerStatus)
def connect(
    body: KrogerConnect, user_id: str = Depends(get_current_user_id)
) -> KrogerStatus:
    """Finish the link. Authenticated, so a forged redirect can't link accounts."""
    _require_configured()
    if not _state_valid(body.state, user_id):
        raise HTTPException(
            status_code=400,
            detail="That Kroger sign-in expired or wasn’t started by this account.",
        )
    try:
        tokens = kroger_client.exchange_code(body.code)
    except kroger_client.KrogerError as exc:
        raise _bad_gateway(exc) from exc
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise HTTPException(
            status_code=502, detail="Kroger did not return a lasting sign-in."
        )
    store = get_store()
    settings = store.get(user_id)
    settings.kroger_refresh_token = str(refresh)
    return _status(store.save(settings))


@router.delete("", response_model=KrogerStatus)
def disconnect(user_id: str = Depends(get_current_user_id)) -> KrogerStatus:
    """Forget the account. The preferred store is kept."""
    store = get_store()
    settings = store.get(user_id)
    settings.kroger_refresh_token = None
    return _status(store.save(settings))


@router.get("/stores", response_model=KrogerStoreList)
def stores(
    zip_code: str = Query(alias="zip", pattern=r"^[0-9]{5}$"),
    user_id: str = Depends(get_current_user_id),
) -> KrogerStoreList:
    _require_configured()
    try:
        return KrogerStoreList(stores=kroger_client.search_stores(zip_code))
    except kroger_client.KrogerError as exc:
        raise _bad_gateway(exc) from exc


@router.put("/store", response_model=KrogerStatus)
def select_store(
    body: KrogerStoreSelect, user_id: str = Depends(get_current_user_id)
) -> KrogerStatus:
    _require_configured()
    try:
        details = kroger_client.get_store_details(body.location_id)
    except kroger_client.KrogerError as exc:
        raise _bad_gateway(exc) from exc
    if not details.zip_code and body.zip_code:
        details = details.model_copy(update={"zip_code": body.zip_code})
    store = get_store()
    settings = store.get(user_id)
    settings.kroger_store = details.model_dump()
    return _status(store.save(settings))
