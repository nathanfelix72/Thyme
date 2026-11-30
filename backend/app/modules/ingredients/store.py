"""Ingredient table persistence.

Local: the bundled JSON at recipes/data/ingredients.json (read/write in
place — this is the file bootstrap.py and the old static table used).
MongoDB: when MONGO_URI is set (see docker-compose.yml at the repo root),
backed by a "ingredients" collection, auto-seeded once from that same
bundled file so switching backends never loses the curated table.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from app.modules.ingredients.schemas import IngredientEntry
from app.modules.recipes.ingredients import INGREDIENTS_PATH
from app.modules.shared import config


class IngredientStore(Protocol):
    def list_all(self) -> list[IngredientEntry]: ...

    def get(self, ingredient_id: str) -> IngredientEntry | None: ...

    def put(self, entry: IngredientEntry) -> IngredientEntry: ...

    def delete(self, ingredient_id: str) -> bool: ...


class LocalIngredientStore:
    """Reads/writes the bundled JSON file in place."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or INGREDIENTS_PATH

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8") or "[]")

    def _write(self, entries: list[dict[str, Any]]) -> None:
        self.path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")

    def list_all(self) -> list[IngredientEntry]:
        return [IngredientEntry.model_validate(e) for e in self._read()]

    def get(self, ingredient_id: str) -> IngredientEntry | None:
        for raw in self._read():
            if raw.get("id") == ingredient_id:
                return IngredientEntry.model_validate(raw)
        return None

    def put(self, entry: IngredientEntry) -> IngredientEntry:
        entries = self._read()
        for i, raw in enumerate(entries):
            if raw.get("id") == entry.id:
                entries[i] = entry.model_dump()
                break
        else:
            entries.append(entry.model_dump())
        self._write(entries)
        return entry

    def delete(self, ingredient_id: str) -> bool:
        entries = self._read()
        kept = [e for e in entries if e.get("id") != ingredient_id]
        if len(kept) == len(entries):
            return False
        self._write(kept)
        return True


@lru_cache(maxsize=1)
def _mongo_collection() -> Any:
    from pymongo import MongoClient

    client = MongoClient(config.MONGO_URI)
    collection = client[config.MONGO_DB_NAME]["ingredients"]
    if collection.count_documents({}) == 0:
        seed = LocalIngredientStore().list_all()
        if seed:
            collection.insert_many(
                [{**e.model_dump(), "_id": e.id} for e in seed]
            )
    seed_store = LocalIngredientStore()
    for seed_id in ("vitamin_c", "wheat_flour", "balsamic_vinegar"):
        seeded_entry = seed_store.get(seed_id)
        if not seeded_entry:
            continue
        collection.update_one(
            {"_id": seeded_entry.id},
            {"$setOnInsert": {**seeded_entry.model_dump(), "_id": seeded_entry.id}},
            upsert=True,
        )
        if seeded_entry.substitutes:
            collection.update_one(
                {"_id": seeded_entry.id},
                {"$addToSet": {"substitutes": {"$each": seeded_entry.substitutes}}},
            )
    # Repair known bad aliases from earlier resolver runs. Keep this
    # idempotent so existing Mongo-backed installs receive the same cleanup
    # as installs seeded from ingredients.json.
    collection.update_one(
        {
            "_id": "giant_baked_beans",
            "aliases": {"$in": [
                "Giant Baked Beans with Ham and Peanuts",
                "Giant Baked Beans, Giant Baked Beans, Giant Baked Beans with Ham and Peanuts",
            ]},
        },
        {"$set": {"aliases": ["Giant baked beans"], "allergens": []}},
    )
    collection.update_one(
        {
            "_id": "trader_joe_s_pico_de_gallo",
            "aliases": {"$in": [
                "southwestern chopped ingredients",
                "chopped salad with southwestern flavors and chopped ingredients with southwestern flavors and chopped ingredients",
            ]},
        },
        {"$set": {"aliases": [
            "Trader Joe's Pico de Gallo",
            "pico de gallo",
            "texas pico de gallo",
            "chopped pico de gallo",
            "southwestern pico de gallo",
            "mixed pico de gallo",
        ]}},
    )
    collection.update_one(
        {
            "_id": "southwestern_mixed_chopped_salad_2",
            "aliases": {"$in": [
                "Southwestern Mixed Chopped Ingredients and Flavors with Southwestern Flavors and Chopped Ingredients with Southwestern Flavors and Chopped Ingredients",
                "Chopped Salad with Southwestern Mixed Ingredients and Flavors with Southwestern Flavors and Chopped Ingredients with Southwestern Flavors and Chopped Ingredients",
            ]},
        },
        {"$set": {"aliases": [
            "Southwestern Mixed Chopped Salad",
            "Southwestern Mixed Salad",
            "Chopped Southwestern Salad",
            "Mixed Southwestern Salad",
            "Southwestern Salad",
            "Chopped Salad with Southwestern Flavors",
            "Southwestern Style Chopped Salad",
            "Southwestern Chopped Salad",
            "Mixed Southwestern Chopped Salad",
        ]}},
    )
    return collection


class MongoIngredientStore:
    """Backed by MongoDB, auto-seeded once from the bundled JSON file."""

    def __init__(self) -> None:
        self._collection = _mongo_collection()

    def list_all(self) -> list[IngredientEntry]:
        out = []
        for doc in self._collection.find({}):
            doc.pop("_id", None)
            out.append(IngredientEntry.model_validate(doc))
        return out

    def get(self, ingredient_id: str) -> IngredientEntry | None:
        doc = self._collection.find_one({"_id": ingredient_id})
        if not doc:
            return None
        doc.pop("_id", None)
        return IngredientEntry.model_validate(doc)

    def put(self, entry: IngredientEntry) -> IngredientEntry:
        doc = entry.model_dump()
        doc["_id"] = entry.id
        self._collection.replace_one({"_id": entry.id}, doc, upsert=True)
        return entry

    def delete(self, ingredient_id: str) -> bool:
        result = self._collection.delete_one({"_id": ingredient_id})
        return result.deleted_count > 0


def get_ingredient_store() -> IngredientStore:
    if config.MONGO_URI:
        return MongoIngredientStore()
    return LocalIngredientStore()
