"""Per-user Google Drive link state, kept outside the settings module.

Holds (a) a Drive-only refresh token when the user connected Drive without Calendar, and
(b) a "Thyme stopped using Drive" flag for users whose Drive permission lives on the shared
Calendar token (Google can't remove one scope from a token). Refresh tokens are encrypted
with the same Fernet key as other user secrets.

Local: JSON under backend/data/google_drive/, or MongoDB when MONGO_URI is set.
AWS: DynamoDB thyme-google-drive (user_id PK).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from app.modules.shared import config


class DriveLink(BaseModel):
    user_id: str
    refresh_token: str | None = None  # Drive-only token (plaintext in memory, encrypted at rest)
    email: str | None = None
    disabled: bool = False


class DriveLinkStore(Protocol):
    def get(self, user_id: str) -> DriveLink | None: ...

    def put(self, link: DriveLink) -> DriveLink: ...

    def delete(self, user_id: str) -> None: ...


def _seal(link: DriveLink) -> dict[str, Any]:
    from app.modules.settings.store import _fernet

    data = link.model_dump()
    token = data.pop("refresh_token")
    data["refresh_token_enc"] = _fernet().encrypt(token.encode()).decode() if token else None
    return data


def _open(raw: dict[str, Any]) -> DriveLink:
    from app.modules.settings.store import _fernet

    enc = raw.get("refresh_token_enc")
    token = _fernet().decrypt(enc.encode()).decode() if enc else None
    return DriveLink(
        user_id=raw["user_id"],
        refresh_token=token,
        email=raw.get("email"),
        disabled=bool(raw.get("disabled")),
    )


class LocalDriveLinkStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (config.DATA_DIR / "google_drive")
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, user_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
        return self.root / f"{safe}.json"

    def get(self, user_id: str) -> DriveLink | None:
        path = self._path(user_id)
        return _open(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None

    def put(self, link: DriveLink) -> DriveLink:
        self._path(link.user_id).write_text(json.dumps(_seal(link)), encoding="utf-8")
        return link

    def delete(self, user_id: str) -> None:
        self._path(user_id).unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    return MongoClient(config.MONGO_URI)[config.MONGO_DB_NAME]["google_drive"]


class MongoDriveLinkStore:
    def __init__(self) -> None:
        self._collection = _mongo_collection()

    def get(self, user_id: str) -> DriveLink | None:
        doc = self._collection.find_one({"_id": user_id})
        return _open(doc) if doc else None

    def put(self, link: DriveLink) -> DriveLink:
        self._collection.replace_one({"_id": link.user_id}, {**_seal(link), "_id": link.user_id}, upsert=True)
        return link

    def delete(self, user_id: str) -> None:
        self._collection.delete_one({"_id": user_id})


class DynamoDriveLinkStore:
    def __init__(self, table_name: str | None = None, region: str | None = None) -> None:
        import boto3

        self._table = boto3.resource("dynamodb", region_name=region or config.AWS_REGION).Table(
            table_name or config.GOOGLE_DRIVE_TABLE
        )

    def get(self, user_id: str) -> DriveLink | None:
        item = self._table.get_item(Key={"user_id": user_id}).get("Item")
        return _open(item) if item else None

    def put(self, link: DriveLink) -> DriveLink:
        self._table.put_item(Item={k: v for k, v in _seal(link).items() if v is not None})
        return link

    def delete(self, user_id: str) -> None:
        self._table.delete_item(Key={"user_id": user_id})


def get_drive_link_store() -> DriveLinkStore:
    if config.THYME_ENV == "aws":
        return DynamoDriveLinkStore()
    if config.MONGO_URI:
        return MongoDriveLinkStore()
    return LocalDriveLinkStore()
