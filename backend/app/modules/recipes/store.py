"""Per-user recipe persistence.

Local: JSON under backend/data/recipes/, or MongoDB when MONGO_URI is set
(see docker-compose.yml at the repo root).
AWS: DynamoDB thyme-recipes (user_id PK, recipe_id SK).
"""

from __future__ import annotations

import json
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from app.modules.recipes.schemas import DERIVED_FIELDS, Recipe
from app.modules.shared import config


class RecipeStore(Protocol):
    def put(self, recipe: Recipe) -> Recipe: ...

    def get(self, user_id: str, recipe_id: str) -> Recipe | None: ...

    def list_for_user(self, user_id: str) -> list[Recipe]: ...

    def put_many(self, recipes: list[Recipe]) -> list[Recipe]: ...

    def delete(self, user_id: str, recipe_id: str) -> bool: ...

    def delete_many(self, user_id: str, recipe_ids: list[str]) -> int: ...


class LocalRecipeStore:
    """Laptop store — one JSON file per user."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (config.DATA_DIR / "recipes")
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, user_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
        return self.root / f"{safe}.json"

    def _read(self, user_id: str) -> dict[str, Any]:
        path = self._path(user_id)
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8") or "{}")

    def _write(self, user_id: str, data: dict[str, Any]) -> None:
        self._path(user_id).write_text(
            json.dumps(data, indent=2),
            encoding="utf-8",
        )

    def put(self, recipe: Recipe) -> Recipe:
        data = self._read(recipe.user_id)
        data[recipe.recipe_id] = recipe.model_dump(exclude=DERIVED_FIELDS)
        self._write(recipe.user_id, data)
        return recipe

    def put_many(self, recipes: list[Recipe]) -> list[Recipe]:
        if not recipes:
            return []
        user_id = recipes[0].user_id
        data = self._read(user_id)
        for recipe in recipes:
            data[recipe.recipe_id] = recipe.model_dump(exclude=DERIVED_FIELDS)
        self._write(user_id, data)
        return recipes

    def get(self, user_id: str, recipe_id: str) -> Recipe | None:
        raw = self._read(user_id).get(recipe_id)
        return Recipe.model_validate(raw) if raw else None

    def list_for_user(self, user_id: str) -> list[Recipe]:
        return [
            Recipe.model_validate(raw)
            for raw in self._read(user_id).values()
        ]

    def delete(self, user_id: str, recipe_id: str) -> bool:
        data = self._read(user_id)
        if recipe_id not in data:
            return False
        del data[recipe_id]
        self._write(user_id, data)
        return True

    def delete_many(self, user_id: str, recipe_ids: list[str]) -> int:
        data = self._read(user_id)
        existing = [recipe_id for recipe_id in recipe_ids if recipe_id in data]
        if not existing:
            return 0
        for recipe_id in existing:
            del data[recipe_id]
        self._write(user_id, data)
        return len(existing)


def _to_dynamo(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamo(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_to_dynamo(v) for v in value]
    return value


def _from_dynamo(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value % 1 == 0:
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    return value


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    client = MongoClient(config.MONGO_URI)
    collection = client[config.MONGO_DB_NAME]["recipes"]
    collection.create_index("user_id")
    return collection


class MongoRecipeStore:
    """Local store backed by MongoDB (docker-compose.yml at the repo root).

    Used automatically instead of LocalRecipeStore when MONGO_URI is set.
    Documents are keyed by Mongo's _id = recipe_id (already a UUID from
    service.py, so globally unique — no need for a compound key here).
    """

    def __init__(self) -> None:
        self._collection = _mongo_collection()

    def put(self, recipe: Recipe) -> Recipe:
        doc = recipe.model_dump(exclude=DERIVED_FIELDS)
        doc["_id"] = doc["recipe_id"]
        self._collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return recipe

    def put_many(self, recipes: list[Recipe]) -> list[Recipe]:
        for recipe in recipes:
            self.put(recipe)
        return recipes

    def get(self, user_id: str, recipe_id: str) -> Recipe | None:
        doc = self._collection.find_one({"_id": recipe_id, "user_id": user_id})
        if not doc:
            return None
        doc.pop("_id", None)
        return Recipe.model_validate(doc)

    def list_for_user(self, user_id: str) -> list[Recipe]:
        recipes = []
        for doc in self._collection.find({"user_id": user_id}):
            doc.pop("_id", None)
            recipes.append(Recipe.model_validate(doc))
        return recipes

    def delete(self, user_id: str, recipe_id: str) -> bool:
        result = self._collection.delete_one({"_id": recipe_id, "user_id": user_id})
        return result.deleted_count > 0

    def delete_many(self, user_id: str, recipe_ids: list[str]) -> int:
        if not recipe_ids:
            return 0
        result = self._collection.delete_many(
            {"_id": {"$in": recipe_ids}, "user_id": user_id}
        )
        return int(result.deleted_count)


class DynamoRecipeStore:
    """AWS store — DynamoDB table thyme-recipes."""

    def __init__(self, table_name: str | None = None, region: str | None = None) -> None:
        import boto3

        self.table_name = table_name or config.RECIPES_TABLE
        self.region = region or config.AWS_REGION
        self._table = boto3.resource("dynamodb", region_name=self.region).Table(
            self.table_name
        )

    def put(self, recipe: Recipe) -> Recipe:
        item = _to_dynamo(recipe.model_dump(exclude=DERIVED_FIELDS))
        self._table.put_item(Item=item)
        return recipe

    def put_many(self, recipes: list[Recipe]) -> list[Recipe]:
        for recipe in recipes:
            self.put(recipe)
        return recipes

    def get(self, user_id: str, recipe_id: str) -> Recipe | None:
        resp = self._table.get_item(Key={"user_id": user_id, "recipe_id": recipe_id})
        item = resp.get("Item")
        if not item:
            return None
        return Recipe.model_validate(_from_dynamo(item))

    def list_for_user(self, user_id: str) -> list[Recipe]:
        # Paginate: a query returns at most 1 MB, which the ~300-recipe shared
        # library exceeds.
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "user_id = :uid",
            "ExpressionAttributeValues": {":uid": user_id},
        }
        recipes: list[Recipe] = []
        while True:
            resp = self._table.query(**kwargs)
            recipes.extend(
                Recipe.model_validate(_from_dynamo(item)) for item in resp.get("Items", [])
            )
            last = resp.get("LastEvaluatedKey")
            if not last:
                return recipes
            kwargs["ExclusiveStartKey"] = last

    def delete(self, user_id: str, recipe_id: str) -> bool:
        existing = self.get(user_id, recipe_id)
        if not existing:
            return False
        self._table.delete_item(Key={"user_id": user_id, "recipe_id": recipe_id})
        return True

    def delete_many(self, user_id: str, recipe_ids: list[str]) -> int:
        deleted = 0
        for recipe_id in recipe_ids:
            deleted += int(self.delete(user_id, recipe_id))
        return deleted


def get_recipe_store() -> RecipeStore:
    if config.THYME_ENV == "aws":
        return DynamoRecipeStore()
    if config.MONGO_URI:
        return MongoRecipeStore()
    return LocalRecipeStore()
