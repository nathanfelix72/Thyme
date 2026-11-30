"""Bulk-import the bundled recipes_cleaned.csv (the starter dataset) into a
user's library, running every ingredient line through the same resolver
normalize.py uses for live ingest — so imported recipes get real
ingredient_ids/allergens, not just free text.

Purely deterministic, no LLM call: the committed ingredients.json table
already carries what earlier AI-assisted resolution runs learned (aliases,
drafted entries), so a fresh import matches well against it without
needing to re-run the agent. If you grow the table further, re-export it
back to that file so the next import benefits too (see README).
"""

from __future__ import annotations

import csv
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.modules.recipes.normalize import _resolve_ingredient_lines
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.service import _index_many
from app.modules.recipes.store import RecipeStore, get_recipe_store

CSV_PATH = Path(__file__).resolve().parent / "data" / "recipes_cleaned.csv"

ProgressFn = Callable[[dict[str, Any]], None] | None


def _split_lines(raw: str) -> list[str]:
    return [p.strip() for p in (raw or "").split(";") if p.strip()]


def _parse_int(text: str | None) -> int | None:
    text = (text or "").strip()
    match = re.search(r"\d+", text)
    return int(match.group()) if match else None


def _build_raw_text(title: str, description: str, lines: list[str], instructions: str) -> str:
    parts = [title or "Untitled recipe"]
    if description:
        parts.append(description)
    parts.append("")
    parts.append("Ingredients")
    parts.extend(f"- {line}" for line in lines)
    if instructions:
        parts.append("")
        parts.append("Instructions")
        parts.append(instructions)
    return "\n".join(parts)


def import_seed_catalog(
    user_id: str,
    *,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
    replace_existing: bool = False,
) -> list[Recipe]:
    store = store or get_recipe_store()
    rows = list(csv.DictReader(CSV_PATH.read_text(encoding="utf-8").splitlines()))

    stamp = datetime.now(timezone.utc).isoformat()
    recipes: list[Recipe] = []
    for row in rows:
        lines = _split_lines(row.get("ingredients"))
        if not lines:
            continue
        ingredients, ingredient_ids, allergens, needs_check = _resolve_ingredient_lines(lines)
        title = (row.get("name") or "").strip() or "Untitled recipe"
        instructions = (row.get("instructions") or "").strip()
        tags = [t.strip() for t in (row.get("tags") or "").split(";") if t.strip()]

        recipe = Recipe(
            user_id=user_id,
            recipe_id=str(uuid.uuid4()),
            source="upload",
            title=title,
            raw_text=_build_raw_text(title, (row.get("description") or "").strip(), lines, instructions),
            total_time_minutes=_parse_int(row.get("total_time")),
            servings=_parse_int(row.get("servings")) or _parse_int(row.get("yield")),
            cuisine=(row.get("cuisine") or "").strip() or None,
            tags=tags,
            ingredient_keywords=[ing.name.lower() for ing in ingredients[:12]],
            ingredients=ingredients,
            ingredient_ids=ingredient_ids,
            allergens=allergens,
            needs_check=needs_check,
            steps=[instructions] if instructions else [],
            source_doc="recipes_cleaned.csv",
            source_url=(row.get("source_url") or "").strip() or None,
            created_at=stamp,
            updated_at=stamp,
        )
        recipes.append(recipe)
        if on_progress:
            on_progress(
                {
                    "stage": "import",
                    "message": f'Imported "{recipe.title}"',
                    "found": len(recipes),
                }
            )

    if replace_existing:
        existing = store.list_for_user(user_id)
        recipe_ids = [recipe.recipe_id for recipe in existing]
        delete_many = getattr(store, "delete_many", None)
        if callable(delete_many):
            delete_many(user_id, recipe_ids)
        else:
            for recipe_id in recipe_ids:
                store.delete(user_id, recipe_id)
        from app.modules.rag.index import delete_from_index_many

        delete_from_index_many(user_id, recipe_ids)
    store.put_many(recipes)
    _index_many(user_id, recipes)
    return recipes


def reseed_recipe_database(
    user_id: str,
    *,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
) -> list[Recipe]:
    """Replace this user's recipe library with the bundled starter catalog."""
    return import_seed_catalog(
        user_id,
        store=store,
        on_progress=on_progress,
        replace_existing=True,
    )
