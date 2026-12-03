"""Public comments on Thyme library (shared) recipes.

Anyone signed in can read and post. Comments are plain text (rendered as text, never HTML), 1-1000
characters after trimming, with control characters rejected, and each user is rate limited. Authors can
delete their own comments; admins (the Cognito `admins` group) can delete any. A reader can report a
comment: it disappears for them and shows up for admins on the Admin page.

Storage follows the other stores: Local JSON, MongoDB, or DynamoDB (table thyme-recipe-comments:
PK recipe_id, SK "<created_at>#<comment_id>", GSI user_id + created_at for the rate limit).
"""

from __future__ import annotations

import json
import threading
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.modules.shared import config

MIN_CHARS = 1
MAX_CHARS = 1000
PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
RATE_LIMIT_PER_MINUTE = 3
RATE_LIMIT_PER_DAY = 30
ANONYMOUS_AUTHOR = "A Thyme cook"  # shown when the user has no display name (never their email)
MAX_AUTHOR_CHARS = 60
ALLOWED_FORMAT_CHARS = frozenset("\u200c\u200d")  # joiners used by emoji
MAX_REPORT_FETCH_ROUNDS = 5  # when hiding reported comments, how many extra pages we'll look through to fill one


class CommentError(ValueError):
    """The comment can't be posted as written."""


class RateLimited(Exception):
    def __init__(self, message: str, retry_after: int):
        super().__init__(message)
        self.retry_after = retry_after


class Comment(BaseModel):
    recipe_id: str
    comment_id: str
    user_id: str
    author: str  # the display name at the time of posting (a snapshot)
    text: str
    created_at: str  # UTC, fixed width: "2030-03-05T12:00:00.123456Z" (sorts as text)
    reported_by: list[str] = Field(default_factory=list)

    @property
    def sk(self) -> str:
        return f"{self.created_at}#{self.comment_id}"


def new_comment_id(now: datetime) -> str:
    return f"{now.strftime('%Y%m%dT%H%M%S%f')}Z-{uuid.uuid4().hex[:8]}"


def created_at_of(comment_id: str) -> str | None:
    """A comment id starts with its creation time, so its sort key can be rebuilt from the id alone."""
    try:
        stamp = comment_id.split("-", 1)[0]
        return datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except (ValueError, IndexError):
        return None


def iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def clean_text(raw: object) -> str:
    """Trim, keep line breaks, reject control characters (and invisible direction overrides). 1-1000 characters."""
    if not isinstance(raw, str):
        raise CommentError("Write a comment.")
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    for char in text:
        category = unicodedata.category(char)
        # Control characters, direction overrides, zero-width spaces, line/paragraph separators, private-use and unassigned code points are out;
        # the zero-width joiners that emoji sequences (family, flags) need are fine.
        if (category == "Cc" and char != "\n") or (category == "Cf" and char not in ALLOWED_FORMAT_CHARS) or category in ("Cs", "Co", "Cn", "Zl", "Zp"):
            raise CommentError("Comments can only contain plain text.")
    if len(text) < MIN_CHARS:
        raise CommentError("Write a comment.")
    if len(text) > MAX_CHARS:
        raise CommentError(f"Comments can be up to {MAX_CHARS} characters ({len(text)} given).")
    return text


def clean_author(name: str | None) -> str:
    text = " ".join((name or "").split())[:MAX_AUTHOR_CHARS]
    return text or ANONYMOUS_AUTHOR


# ---- stores ---------------------------------------------------------------------------------------------


class CommentStore(Protocol):
    def add(self, comment: Comment) -> None: ...

    def page(self, recipe_id: str, *, limit: int, before: str | None = None) -> list[Comment]:
        """Newest first; `before` is a sort key: only comments older than it."""

    def get(self, recipe_id: str, comment_id: str) -> Comment | None: ...

    def delete(self, recipe_id: str, comment_id: str) -> bool: ...

    def count_since(self, user_id: str, since: str) -> int: ...

    def report(self, recipe_id: str, comment_id: str, reporter: str) -> bool: ...

    def clear_reports(self, recipe_id: str, comment_id: str) -> bool: ...

    def flagged(self) -> list[Comment]: ...


class LocalCommentStore:
    """Laptop store: one JSON file per recipe."""

    _lock = threading.Lock()

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (config.DATA_DIR / "recipe_comments")
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, recipe_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in recipe_id)
        return self.root / f"{safe}.json"

    def _read(self, recipe_id: str) -> list[Comment]:
        path = self._path(recipe_id)
        if not path.exists():
            return []
        try:
            return [Comment.model_validate(c) for c in json.loads(path.read_text(encoding="utf-8") or "[]")]
        except (ValueError, TypeError):
            return []

    def _write(self, recipe_id: str, comments: list[Comment]) -> None:
        self._path(recipe_id).write_text(json.dumps([c.model_dump() for c in comments], indent=1), encoding="utf-8")

    def add(self, comment: Comment) -> None:
        with self._lock:
            items = self._read(comment.recipe_id)
            items.append(comment)
            self._write(comment.recipe_id, items)

    def page(self, recipe_id: str, *, limit: int, before: str | None = None) -> list[Comment]:
        items = sorted(self._read(recipe_id), key=lambda c: c.sk, reverse=True)
        return [c for c in items if before is None or c.sk < before][:limit]

    def get(self, recipe_id: str, comment_id: str) -> Comment | None:
        return next((c for c in self._read(recipe_id) if c.comment_id == comment_id), None)

    def delete(self, recipe_id: str, comment_id: str) -> bool:
        with self._lock:
            items = self._read(recipe_id)
            kept = [c for c in items if c.comment_id != comment_id]
            if len(kept) == len(items):
                return False
            self._write(recipe_id, kept)
            return True

    def count_since(self, user_id: str, since: str) -> int:
        return sum(1 for path in self.root.glob("*.json") for c in self._read(path.stem) if c.user_id == user_id and c.created_at >= since)

    def _all(self) -> list[Comment]:
        return [c for path in self.root.glob("*.json") for c in self._read(path.stem)]

    def report(self, recipe_id: str, comment_id: str, reporter: str) -> bool:
        with self._lock:
            items = self._read(recipe_id)
            found = next((c for c in items if c.comment_id == comment_id), None)
            if found is None:
                return False
            if reporter not in found.reported_by:
                found.reported_by.append(reporter)
            self._write(recipe_id, items)
            return True

    def clear_reports(self, recipe_id: str, comment_id: str) -> bool:
        with self._lock:
            items = self._read(recipe_id)
            found = next((c for c in items if c.comment_id == comment_id), None)
            if found is None:
                return False
            found.reported_by = []
            self._write(recipe_id, items)
            return True

    def flagged(self) -> list[Comment]:
        return sorted((c for c in self._all() if c.reported_by), key=lambda c: c.sk, reverse=True)


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    collection = MongoClient(config.MONGO_URI)[config.MONGO_DB_NAME]["recipe_comments"]
    collection.create_index([("recipe_id", 1), ("sk", -1)])
    collection.create_index([("user_id", 1), ("created_at", -1)])
    return collection


class MongoCommentStore:
    """Local MongoDB store. Document _id = "<recipe_id>|<sk>"."""

    def __init__(self) -> None:
        self._c = _mongo_collection()

    @staticmethod
    def _doc(comment: Comment) -> dict[str, Any]:
        return {"_id": f"{comment.recipe_id}|{comment.sk}", "sk": comment.sk, **comment.model_dump()}

    @staticmethod
    def _comment(doc: dict[str, Any]) -> Comment:
        return Comment.model_validate({k: v for k, v in doc.items() if k not in ("_id", "sk")})

    def add(self, comment: Comment) -> None:
        self._c.replace_one({"_id": f"{comment.recipe_id}|{comment.sk}"}, self._doc(comment), upsert=True)

    def page(self, recipe_id: str, *, limit: int, before: str | None = None) -> list[Comment]:
        query: dict[str, Any] = {"recipe_id": recipe_id}
        if before:
            query["sk"] = {"$lt": before}
        return [self._comment(d) for d in self._c.find(query).sort("sk", -1).limit(limit)]

    def get(self, recipe_id: str, comment_id: str) -> Comment | None:
        created = created_at_of(comment_id)
        doc = self._c.find_one({"_id": f"{recipe_id}|{created}#{comment_id}"}) if created else None
        return self._comment(doc) if doc else None

    def delete(self, recipe_id: str, comment_id: str) -> bool:
        created = created_at_of(comment_id)
        return bool(created) and self._c.delete_one({"_id": f"{recipe_id}|{created}#{comment_id}"}).deleted_count == 1

    def count_since(self, user_id: str, since: str) -> int:
        return self._c.count_documents({"user_id": user_id, "created_at": {"$gte": since}})

    def report(self, recipe_id: str, comment_id: str, reporter: str) -> bool:
        created = created_at_of(comment_id)
        return bool(created) and self._c.update_one({"_id": f"{recipe_id}|{created}#{comment_id}"}, {"$addToSet": {"reported_by": reporter}}).matched_count == 1

    def clear_reports(self, recipe_id: str, comment_id: str) -> bool:
        created = created_at_of(comment_id)
        return bool(created) and self._c.update_one({"_id": f"{recipe_id}|{created}#{comment_id}"}, {"$set": {"reported_by": []}}).matched_count == 1

    def flagged(self) -> list[Comment]:
        return [self._comment(d) for d in self._c.find({"reported_by.0": {"$exists": True}}).sort("sk", -1)]


class DynamoCommentStore:
    """AWS store: DynamoDB table thyme-recipe-comments (recipe_id, sk), GSI user_id-created_at-index."""

    INDEX = "user_id-created_at-index"

    def __init__(self, table_name: str | None = None, region: str | None = None) -> None:
        import boto3

        self._table = boto3.resource("dynamodb", region_name=region or config.AWS_REGION).Table(table_name or config.RECIPE_COMMENTS_TABLE)

    @staticmethod
    def _item(comment: Comment) -> dict[str, Any]:
        item = {"sk": comment.sk, **comment.model_dump()}
        if not item["reported_by"]:
            item.pop("reported_by")  # keeps "flagged" a sparse attribute
        return item

    @staticmethod
    def _comment(item: dict[str, Any]) -> Comment:
        return Comment.model_validate({**{k: v for k, v in item.items() if k != "sk"}, "reported_by": list(item.get("reported_by") or [])})

    def add(self, comment: Comment) -> None:
        self._table.put_item(Item=self._item(comment))

    def page(self, recipe_id: str, *, limit: int, before: str | None = None) -> list[Comment]:
        from boto3.dynamodb.conditions import Key

        condition = Key("recipe_id").eq(recipe_id) & (Key("sk").lt(before) if before else Key("sk").gte(""))
        resp = self._table.query(KeyConditionExpression=condition, ScanIndexForward=False, Limit=limit)
        return [self._comment(i) for i in resp.get("Items", [])]

    def _key(self, recipe_id: str, comment_id: str) -> dict[str, str] | None:
        created = created_at_of(comment_id)
        return {"recipe_id": recipe_id, "sk": f"{created}#{comment_id}"} if created else None

    def get(self, recipe_id: str, comment_id: str) -> Comment | None:
        key = self._key(recipe_id, comment_id)
        item = self._table.get_item(Key=key).get("Item") if key else None
        return self._comment(item) if item else None

    def delete(self, recipe_id: str, comment_id: str) -> bool:
        key = self._key(recipe_id, comment_id)
        if not key or self.get(recipe_id, comment_id) is None:
            return False
        self._table.delete_item(Key=key)
        return True

    def count_since(self, user_id: str, since: str) -> int:
        from boto3.dynamodb.conditions import Key

        resp = self._table.query(
            IndexName=self.INDEX, KeyConditionExpression=Key("user_id").eq(user_id) & Key("created_at").gte(since), Select="COUNT",
        )
        return int(resp.get("Count", 0))

    def report(self, recipe_id: str, comment_id: str, reporter: str) -> bool:
        key = self._key(recipe_id, comment_id)
        if not key or self.get(recipe_id, comment_id) is None:
            return False
        self._table.update_item(
            Key=key, UpdateExpression="ADD reported_by :r", ExpressionAttributeValues={":r": {reporter}},
        )  # a string set, so reporting twice is harmless
        return True

    def clear_reports(self, recipe_id: str, comment_id: str) -> bool:
        key = self._key(recipe_id, comment_id)
        if not key or self.get(recipe_id, comment_id) is None:
            return False
        self._table.update_item(Key=key, UpdateExpression="REMOVE reported_by")
        return True

    def flagged(self) -> list[Comment]:
        # A filtered scan: fine for an admin page over a table of public comments; reports are rare.
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {"FilterExpression": "attribute_exists(reported_by)"}
        while True:
            resp = self._table.scan(**kwargs)
            items.extend(resp.get("Items", []))
            if not resp.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return sorted((self._comment(i) for i in items), key=lambda c: c.sk, reverse=True)


def get_comment_store() -> CommentStore:
    if config.THYME_ENV == "aws":
        return DynamoCommentStore()
    if config.MONGO_URI:
        return MongoCommentStore()
    return LocalCommentStore()


# ---- service ------------------------------------------------------------------------------------------------


def check_rate_limit(store: CommentStore, user_id: str, now: datetime) -> None:
    """3 a minute and 30 a day per user (rolling windows)."""
    if store.count_since(user_id, iso(now - timedelta(minutes=1))) >= RATE_LIMIT_PER_MINUTE:
        raise RateLimited(f"You're commenting too fast: at most {RATE_LIMIT_PER_MINUTE} a minute. Try again shortly.", 60)
    if store.count_since(user_id, iso(now - timedelta(days=1))) >= RATE_LIMIT_PER_DAY:
        raise RateLimited(f"That's the daily limit of {RATE_LIMIT_PER_DAY} comments. Try again tomorrow.", 3600)


def post_comment(store: CommentStore, *, recipe_id: str, user_id: str, author: str | None, text: object, now: datetime | None = None) -> Comment:
    now = now or datetime.now(timezone.utc)
    body = clean_text(text)
    check_rate_limit(store, user_id, now)
    comment = Comment(recipe_id=recipe_id, comment_id=new_comment_id(now), user_id=user_id, author=clean_author(author), text=body, created_at=iso(now))
    store.add(comment)
    return comment


def list_comments(store: CommentStore, recipe_id: str, viewer: str, *, limit: int = PAGE_SIZE, before: str | None = None) -> tuple[list[Comment], str | None]:
    """One page, newest first, without comments this viewer reported. Returns (comments, cursor for the next
    page, or None when there are no more). Pass the cursor back as `before`."""
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    visible: list[Comment] = []
    cursor = before
    exhausted = False
    for _ in range(MAX_REPORT_FETCH_ROUNDS):
        need = limit + 1 - len(visible)  # one extra tells us whether there is a next page
        batch = store.page(recipe_id, limit=need, before=cursor)
        for comment in batch:
            cursor = comment.sk
            if viewer not in comment.reported_by:
                visible.append(comment)
        if len(batch) < need:
            exhausted = True
            break
        if len(visible) >= limit + 1:
            break
    page = visible[:limit]
    has_more = len(visible) > limit or not exhausted
    return page, ((page[-1].sk if page else cursor) if has_more else None)
