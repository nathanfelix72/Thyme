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
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.modules.ingredients.service import add_substitute_ids
from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.ingredients import (
    load_ingredient_table,
    normalize_quantity,
    resolve_ingredient_id,
)
from app.modules.recipes.normalize import _resolve_ingredient_lines
from app.modules.recipes.schemas import Ingredient, IngredientAlternative, Recipe
from app.modules.recipes.service import _index_many
from app.modules.recipes.store import RecipeStore, get_recipe_store

CSV_PATH = Path(__file__).resolve().parent / "data" / "recipes_cleaned.csv"
OVERRIDES_PATH = Path(__file__).resolve().parent / "data" / "recipe_ingredient_overrides.json"

# The seed's meal_type words -> the meal tags Choose recipes reads.
_SEED_MEALS: dict[str, tuple[str, ...]] = {
    "main course": ("dinner",),
    "dinner": ("dinner",),
    "pasta": ("dinner",),
    "lunch": ("lunch",),
    "breakfast": ("breakfast",),
    "soup": ("lunch", "dinner"),
    "salad": ("lunch", "side"),
    "side dish": ("side",),
    "bread": ("side",),
    "quick bread": ("side",),
    "vegetables": ("side",),
    "condiment": ("side",),
    "appetizer": ("snack",),
    "snack": ("snack",),
    "dessert": ("dessert",),
    "candy": ("dessert",),
    "decorations & frostings": ("dessert",),
}


def seed_meal_tags(meal_type: str | None) -> list[str]:
    """"Dinner; Main Course" -> ["dinner"]."""
    out: list[str] = []
    for word in (meal_type or "").split(";"):
        for tag in _SEED_MEALS.get(word.strip().casefold(), ()):
            if tag not in out:
                out.append(tag)
    return out


def seed_meal_types_by_title() -> dict[str, list[str]]:
    """Seed recipe title (casefolded) -> meal tags, for seed recipes saved
    before the import kept them."""
    rows = csv.DictReader(CSV_PATH.read_text(encoding="utf-8").splitlines())
    out = {}
    for row in rows:
        tags = seed_meal_tags(row.get("meal_type"))
        if tags:
            out[" ".join((row.get("name") or "").casefold().split())] = tags
    return out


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


def _apply_seed_overrides(
    seed_id: str,
    ingredients: list[Ingredient],
    ingredient_ids: list[str],
    allergens: list[str],
    needs_check: list[str],
) -> tuple[list[Ingredient], list[str], list[str], list[str]]:
    if not OVERRIDES_PATH.exists():
        return ingredients, ingredient_ids, allergens, needs_check
    overrides = json.loads(OVERRIDES_PATH.read_text(encoding="utf-8")).get(seed_id, [])
    if not overrides:
        return ingredients, ingredient_ids, allergens, needs_check

    table = load_ingredient_table()
    ids = set(ingredient_ids)
    allergy_set = set(allergens)
    checks = list(needs_check)
    result = list(ingredients)
    for override in overrides:
        index = int(override["index"])
        name = str(override["name"]).strip()
        ingredient_id = resolve_ingredient_id(name, table)
        if index >= len(result) or not ingredient_id:
            raise ValueError(f"Seed override for {seed_id} cannot resolve {name!r}.")
        entry = table[ingredient_id]
        previous_id = result[index].ingredient_id
        if previous_id and previous_id != ingredient_id and not any(
            item.ingredient_id == previous_id
            for other_index, item in enumerate(result)
            if other_index != index
        ):
            ids.discard(previous_id)
        alternatives = []
        alternative_ids = []
        for raw_alt in override.get("alternatives", []):
            alt_name = str(raw_alt["name"]).strip()
            alt_id = resolve_ingredient_id(alt_name, table)
            if not alt_id:
                raise ValueError(f"Seed alternative for {seed_id} cannot resolve {alt_name!r}.")
            alt_entry = table[alt_id]
            alternatives.append(
                IngredientAlternative(
                    name=alt_name,
                    quantity=normalize_quantity(raw_alt.get("quantity")),
                    unit=raw_alt.get("unit"),
                    ingredient_id=alt_id,
                )
            )
            alternative_ids.append(alt_id)
            ids.add(alt_id)
            allergy_set.update(alt_entry.get("allergens", []))
            allergy_set.update(find_allergens(alt_name))
        result[index] = Ingredient(
            name=name,
            quantity=normalize_quantity(override.get("quantity")),
            unit=override.get("unit"),
            alternate_quantity=normalize_quantity(override.get("alternate_quantity")),
            alternate_unit=override.get("alternate_unit"),
            preparation=override.get("preparation"),
            alternatives=alternatives,
            ingredient_id=ingredient_id,
            category=entry.get("category"),
        )
        ids.add(ingredient_id)
        allergy_set.update(entry.get("allergens", []))
        allergy_set.update(find_allergens(name))
        checks = [check for check in checks if not check.startswith(f"ingredients[{index}]:")]
        if alternative_ids:
            add_substitute_ids(ingredient_id, alternative_ids)
    return result, sorted(ids), sorted(allergy_set), checks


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
        ingredients, ingredient_ids, allergens, needs_check = _apply_seed_overrides(
            row.get("recipe_id", ""), ingredients, ingredient_ids, allergens, needs_check
        )
        title = (row.get("name") or "").strip() or "Untitled recipe"
        instructions = (row.get("instructions") or "").strip()
        tags = [t.strip() for t in (row.get("tags") or "").split(";") if t.strip()]
        tags += [t for t in seed_meal_tags(row.get("meal_type")) if t not in tags]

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
