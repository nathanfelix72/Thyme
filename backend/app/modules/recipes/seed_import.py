"""Bulk-import the bundled recipes_cleaned.csv (the starter dataset) into a
user's library, running every ingredient line through the same resolver
normalize.py uses for live ingest — so imported recipes get real
ingredient_ids/allergens, not just free text.

With resolve_with_ai=True, names the deterministic matcher can't place are
first run through the ingredients module's AI agent (once per distinct
unmatched name, not once per line/recipe) so a synonym gets merged as an
alias onto an existing entry instead of becoming a duplicate — see
ingredients/service.py:resolve_with_agent.
"""

from __future__ import annotations

import csv
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.modules.recipes.ingredients import extract_core_name, is_valid_candidate
from app.modules.recipes.normalize import (
    _ingredient_table_and_patterns,
    _match_ingredient_text,
    _resolve_ingredient_lines,
)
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


def _presolve_unmatched_names(rows: list[dict], llm: Any, *, on_progress: ProgressFn = None) -> None:
    """One AI resolution per distinct unmatched core name across the whole
    CSV, not per line/recipe — keeps this bounded regardless of how many
    rows mention it."""
    from app.modules.ingredients import service as ingredients_service

    table, _ = _ingredient_table_and_patterns()
    counts: Counter[str] = Counter()
    for row in rows:
        for line in _split_lines(row.get("ingredients")):
            if _match_ingredient_text(line, table):
                continue
            core = extract_core_name(line)
            if is_valid_candidate(core):
                counts[core] += 1

    for name, _n in counts.most_common():
        entry, created, _matched = ingredients_service.resolve_with_agent(name, llm)
        if on_progress:
            verb = "drafted new" if created else "matched existing"
            on_progress(
                {
                    "stage": "resolve_ingredients",
                    "message": f'{verb} ingredient "{name}" → {entry.id}',
                }
            )


def import_seed_catalog(
    user_id: str,
    *,
    resolve_with_ai: bool = False,
    llm: Any = None,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
) -> list[Recipe]:
    store = store or get_recipe_store()
    rows = list(csv.DictReader(CSV_PATH.read_text(encoding="utf-8").splitlines()))

    if resolve_with_ai:
        if llm is None:
            raise ValueError("resolve_with_ai=True requires an llm")
        if on_progress:
            on_progress({"stage": "resolve_ingredients", "message": "Resolving unmatched ingredient names…"})
        _presolve_unmatched_names(rows, llm, on_progress=on_progress)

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

    store.put_many(recipes)
    _index_many(user_id, recipes)
    return recipes
