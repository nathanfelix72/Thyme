"""Per-user recipe marks: star rating, "I made this" history, private notes.

One record per (user, recipe). recipe_owner is "me" (the user's own recipe) or
"shared" (the Thyme library, stage 2); the storage key is "<owner>#<recipe_id>"
so ids can never collide across owners.

Local: JSON under backend/data/recipe_marks/, or MongoDB when MONGO_URI is set.
AWS: DynamoDB thyme-recipe-marks (user_id PK, recipe_ref SK, GSI on recipe_ref).
Same selection order as recipes/store.py.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from app.modules.shared import config

RecipeOwner = Literal["me", "shared"]
NOTES_MAX_CHARS = 4000


def recipe_ref(owner: str, recipe_id: str) -> str:
    return f"{owner}#{recipe_id}"


class RecipeMark(BaseModel):
    user_id: str
    recipe_id: str
    recipe_owner: RecipeOwner = "me"
    rating: int | None = Field(default=None, ge=0, le=5)  # None = unrated, 0 = not for me
    made_count: int = 0
    last_made_at: str | None = None
    prev_last_made_at: str | None = None  # lets "undo" restore the previous date
    notes: str = ""
    saved: bool = False  # "Save for later": bookmarked to try
    saved_at: datetime | None = None

    @property
    def ref(self) -> str:
        return recipe_ref(self.recipe_owner, self.recipe_id)


class RatingResult(RecipeMark):
    removed_from_saved: bool = False  # rating it took it out of "Saved"


class RecipeMarkStore(Protocol):
    def get(self, user_id: str, ref: str) -> RecipeMark | None: ...

    def put(self, mark: RecipeMark) -> RecipeMark: ...

    def list_for_user(self, user_id: str) -> dict[str, RecipeMark]: ...

    def shared_rating_summary(self) -> dict[str, tuple[float, int]]:
        """Shared-recipe id -> (average stars, number of ratings). 1-5 star ratings only;
        0 ("not for me") and unrated are not part of the average."""
        ...


def _summarize(ratings: dict[str, list[int]]) -> dict[str, tuple[float, int]]:
    return {rid: (round(sum(r) / len(r), 2), len(r)) for rid, r in ratings.items() if r}


class LocalRecipeMarkStore:
    """Laptop store — one JSON file per user."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (config.DATA_DIR / "recipe_marks")
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, user_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
        return self.root / f"{safe}.json"

    def _read(self, user_id: str) -> dict[str, Any]:
        path = self._path(user_id)
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8") or "{}")

    def get(self, user_id: str, ref: str) -> RecipeMark | None:
        raw = self._read(user_id).get(ref)
        return RecipeMark.model_validate(raw) if raw else None

    def put(self, mark: RecipeMark) -> RecipeMark:
        data = self._read(mark.user_id)
        data[mark.ref] = mark.model_dump(mode="json")
        self._path(mark.user_id).write_text(json.dumps(data, indent=2), encoding="utf-8")
        return mark

    def list_for_user(self, user_id: str) -> dict[str, RecipeMark]:
        return {ref: RecipeMark.model_validate(raw) for ref, raw in self._read(user_id).items()}


    def shared_rating_summary(self) -> dict[str, tuple[float, int]]:
        ratings: dict[str, list[int]] = {}
        for path in self.root.glob("*.json"):
            for ref, raw in json.loads(path.read_text(encoding="utf-8") or "{}").items():
                rating = raw.get("rating")
                if ref.startswith("shared#") and rating:
                    ratings.setdefault(ref.removeprefix("shared#"), []).append(int(rating))
        return _summarize(ratings)


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    client = MongoClient(config.MONGO_URI)
    collection = client[config.MONGO_DB_NAME]["recipe_marks"]
    collection.create_index("user_id")
    collection.create_index("recipe_ref")
    return collection


class MongoRecipeMarkStore:
    """Local MongoDB store. Document _id = "<user_id>|<recipe_ref>"."""

    def __init__(self) -> None:
        self._collection = _mongo_collection()

    @staticmethod
    def _id(user_id: str, ref: str) -> str:
        return f"{user_id}|{ref}"

    def get(self, user_id: str, ref: str) -> RecipeMark | None:
        doc = self._collection.find_one({"_id": self._id(user_id, ref)})
        if not doc:
            return None
        return RecipeMark.model_validate(doc)

    def put(self, mark: RecipeMark) -> RecipeMark:
        doc = {**mark.model_dump(mode="json"), "_id": self._id(mark.user_id, mark.ref), "recipe_ref": mark.ref}
        self._collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return mark

    def list_for_user(self, user_id: str) -> dict[str, RecipeMark]:
        result: dict[str, RecipeMark] = {}
        for doc in self._collection.find({"user_id": user_id}):
            mark = RecipeMark.model_validate(doc)
            result[mark.ref] = mark
        return result


    def shared_rating_summary(self) -> dict[str, tuple[float, int]]:
        ratings: dict[str, list[int]] = {}
        for doc in self._collection.find({"recipe_ref": {"$regex": "^shared#"}, "rating": {"$gte": 1}}):
            ratings.setdefault(doc["recipe_ref"].removeprefix("shared#"), []).append(int(doc["rating"]))
        return _summarize(ratings)


class DynamoRecipeMarkStore:
    """AWS store — DynamoDB table thyme-recipe-marks."""

    def __init__(self, table_name: str | None = None, region: str | None = None) -> None:
        import boto3

        self.table_name = table_name or config.RECIPE_MARKS_TABLE
        self.region = region or config.AWS_REGION
        self._table = boto3.resource("dynamodb", region_name=self.region).Table(self.table_name)

    @staticmethod
    def _from_item(item: dict[str, Any]) -> RecipeMark:
        data = {k: (int(v) if hasattr(v, "as_integer_ratio") and k in ("rating", "made_count") else v)
                for k, v in item.items() if k != "recipe_ref"}
        return RecipeMark.model_validate(data)

    def get(self, user_id: str, ref: str) -> RecipeMark | None:
        item = self._table.get_item(Key={"user_id": user_id, "recipe_ref": ref}).get("Item")
        return self._from_item(item) if item else None

    def put(self, mark: RecipeMark) -> RecipeMark:
        item = {k: v for k, v in mark.model_dump(mode="json").items() if v is not None}
        item["recipe_ref"] = mark.ref
        self._table.put_item(Item=item)
        return mark

    def list_for_user(self, user_id: str) -> dict[str, RecipeMark]:
        result: dict[str, RecipeMark] = {}
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "user_id = :uid",
            "ExpressionAttributeValues": {":uid": user_id},
        }
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items", []):
                mark = self._from_item(item)
                result[mark.ref] = mark
            last = resp.get("LastEvaluatedKey")
            if not last:
                return result
            kwargs["ExclusiveStartKey"] = last


    def shared_rating_summary(self) -> dict[str, tuple[float, int]]:
        # One filtered scan of the recipe_ref GSI (it projects only keys + rating).
        ratings: dict[str, list[int]] = {}
        kwargs: dict[str, Any] = {
            "IndexName": "recipe_ref-index",
            "FilterExpression": "begins_with(recipe_ref, :p)",
            "ExpressionAttributeValues": {":p": "shared#"},
        }
        while True:
            resp = self._table.scan(**kwargs)
            for item in resp.get("Items", []):
                rating = item.get("rating")
                if rating is not None and int(rating) >= 1:
                    ratings.setdefault(item["recipe_ref"].removeprefix("shared#"), []).append(int(rating))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return _summarize(ratings)
            kwargs["ExclusiveStartKey"] = last


def get_recipe_mark_store() -> RecipeMarkStore:
    if config.THYME_ENV == "aws":
        return DynamoRecipeMarkStore()
    if config.MONGO_URI:
        return MongoRecipeMarkStore()
    return LocalRecipeMarkStore()


# ---- operations -----------------------------------------------------------


def _blank(user_id: str, owner: RecipeOwner, recipe_id: str) -> RecipeMark:
    return RecipeMark(user_id=user_id, recipe_id=recipe_id, recipe_owner=owner)


def _load(store: RecipeMarkStore, user_id: str, owner: RecipeOwner, recipe_id: str) -> RecipeMark:
    return store.get(user_id, recipe_ref(owner, recipe_id)) or _blank(user_id, owner, recipe_id)


def set_rating(
    user_id: str,
    owner: RecipeOwner,
    recipe_id: str,
    rating: int | None,
    store: RecipeMarkStore | None = None,
) -> RecipeMark:
    store = store or get_recipe_mark_store()
    mark = _load(store, user_id, owner, recipe_id)
    mark.rating = rating
    # Rating a saved recipe means it's been tried: it leaves "Saved" (the page offers Undo).
    tried = mark.saved and rating is not None
    if tried:
        mark.saved, mark.saved_at = False, None
    return RatingResult(**store.put(mark).model_dump(), removed_from_saved=tried)


def set_saved(
    user_id: str,
    owner: RecipeOwner,
    recipe_id: str,
    saved: bool,
    store: RecipeMarkStore | None = None,
) -> RecipeMark:
    store = store or get_recipe_mark_store()
    mark = _load(store, user_id, owner, recipe_id)
    if saved and not mark.saved:
        mark.saved_at = datetime.now(timezone.utc)
    elif not saved:
        mark.saved_at = None
    mark.saved = saved
    return store.put(mark)


def saved_marks(user_id: str, store: RecipeMarkStore | None = None) -> list[RecipeMark]:
    """The saved recipes, newest saved first."""
    store = store or get_recipe_mark_store()
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    found = [mark for mark in store.list_for_user(user_id).values() if mark.saved]
    return sorted(found, key=lambda mark: mark.saved_at or oldest, reverse=True)


def set_notes(
    user_id: str,
    owner: RecipeOwner,
    recipe_id: str,
    notes: str,
    store: RecipeMarkStore | None = None,
) -> RecipeMark:
    store = store or get_recipe_mark_store()
    mark = _load(store, user_id, owner, recipe_id)
    mark.notes = notes.strip()
    return store.put(mark)


def mark_made(
    user_id: str,
    owner: RecipeOwner,
    recipe_id: str,
    store: RecipeMarkStore | None = None,
) -> RecipeMark:
    store = store or get_recipe_mark_store()
    mark = _load(store, user_id, owner, recipe_id)
    mark.prev_last_made_at = mark.last_made_at
    mark.made_count += 1
    mark.last_made_at = datetime.now(timezone.utc).isoformat()
    return store.put(mark)


def undo_made(
    user_id: str,
    owner: RecipeOwner,
    recipe_id: str,
    store: RecipeMarkStore | None = None,
) -> RecipeMark:
    store = store or get_recipe_mark_store()
    mark = _load(store, user_id, owner, recipe_id)
    if mark.made_count > 0:
        mark.made_count -= 1
        mark.last_made_at = mark.prev_last_made_at if mark.made_count else None
        mark.prev_last_made_at = None
    return store.put(mark)


def ratings_for_user(user_id: str, store: RecipeMarkStore | None = None) -> dict[str, int | None]:
    """ref -> rating, for ranking. Never raises: ranking just goes unadjusted."""
    try:
        store = store or get_recipe_mark_store()
        return {ref: m.rating for ref, m in store.list_for_user(user_id).items()}
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("thyme").warning("could not load recipe marks for ranking", exc_info=True)
        return {}
