"""Bulk-import the bundled thyme_library.json (the starter dataset) into a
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
from app.modules.recipes import catalog_instructions, prep_style
from app.modules.recipes import servings as servings_mod
from app.modules.recipes.ids import shared_recipe_id
from app.modules.recipes.ingredients import (
    load_ingredient_table,
    normalize_quantity,
    resolve_ingredient_id,
)
from app.modules.recipes.normalize import _resolve_ingredient_lines
from app.modules.recipes.schemas import Ingredient, IngredientAlternative, Recipe, clean_image_url
from app.modules.recipes.ids import SEED_SOURCE_DOC
from app.modules.recipes.service import _index_many
from app.modules.recipes.structured import parse_servings
from app.modules.recipes.store import RecipeStore, get_recipe_store

# The starter library is maintained as JSON. Keep CSV_PATH as the public compatibility path for
# catalog tooling and callers that inspect the source CSV; tests and local tooling can still point
# CSV_PATH at a temporary CSV to exercise imports.
_DATA_PATH = Path(__file__).resolve().parent / "data"
CSV_PATH = _DATA_PATH / "recipes_cleaned.csv"
LIBRARY_PATH = _DATA_PATH / "thyme_library.json"
_DEFAULT_CSV_PATH = CSV_PATH


def catalog_path() -> Path:
    """Use a caller-supplied CSV when CSV_PATH was redirected, otherwise the curated JSON catalog."""
    return CSV_PATH if CSV_PATH != _DEFAULT_CSV_PATH else LIBRARY_PATH


def load_rows(path: Path | None = None) -> list[dict[str, str]]:
    """Library rows as the importer reads them: every value a string, lists joined with "; ".

    JSON keeps ingredients and meal types as lists (easier to edit); joining them here means
    the rest of the importer sees exactly what it saw from the CSV.
    """
    path = path or catalog_path()
    if path.suffix.lower() != ".json":
        return list(csv.DictReader(path.read_text(encoding="utf-8").splitlines()))
    rows = []
    for item in json.loads(path.read_text(encoding="utf-8")):
        rows.append({
            key: value if key == "ingredient_overrides"  # structured per-recipe fixes stay a list of dicts
            else "; ".join(str(v) for v in value) if isinstance(value, list)
            else ("" if value is None else str(value))
            for key, value in item.items()
        })
    return rows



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
    rows = load_rows()
    out = {}
    for row in rows:
        tags = seed_meal_tags(row.get("meal_type"))
        if tags:
            out[" ".join((row.get("name") or "").casefold().split())] = tags
    return out


ProgressFn = Callable[[dict[str, Any]], None] | None

# Bump this whenever the catalog's SHAPE changes (new tags, images, fields). On startup the
# shared library reseeds itself if what is stored is older (see shared_library.ensure_shared_catalog).
# Ids are deterministic, so ratings, marks and "Make it my own" links survive a reseed.
#   1 = original catalog (recipes stored before this field existed count as 0)
#   2 = meal_type/category become tags; image_url is read from the CSV
#   3 = instructions are merged in from the local catalog_instructions.json when it exists
#       (see catalog_instructions.py), so every library reseeds once to pick them up
#   4 = source_name is stored on each recipe (attribution in the drawer)
#   5 = prep_styles / hands_on_minutes are derived for busy-day planning (see prep_style.py)
#   6 = missing servings are filled from each page's recipeYield (local catalog_instructions.json)
#   7 = yield_text keeps the yield's wording, so "24 cookies" isn't mistaken for 24 people (servings.py)
#   8 = source_doc is "thyme_library.json" (was "recipes_cleaned.csv")
CATALOG_VERSION = 8


def _split_lines(raw: str) -> list[str]:
    return [p.strip() for p in (raw or "").split(";") if p.strip()]


def _parse_int(text: str | None) -> int | None:
    text = (text or "").strip()
    match = re.search(r"\d+", text)
    return int(match.group()) if match else None


def _catalog_tags(row: dict[str, str]) -> list[str]:
    """CSV tags, plus the catalog's meal_type and category values, lowercased and de-duplicated
    ("Appetizer; Main Course" -> "appetizer", "main course"). The UI uses these first to pick a
    placeholder picture."""
    tags: list[str] = []
    for column in ("tags", "meal_type", "category"):
        for part in (row.get(column) or "").split(";"):
            tag = re.sub(r"\s+", " ", part).strip().lower()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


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
    overrides: list[dict],
    ingredients: list[Ingredient],
    ingredient_ids: list[str],
    allergens: list[str],
    needs_check: list[str],
) -> tuple[list[Ingredient], list[str], list[str], list[str]]:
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
        # Ingredient IDs are useful for curated catalog overrides where the
        # same display alias appears on more than one table row. Name-only
        # overrides remain supported for older entries.
        ingredient_id = str(override.get("ingredient_id") or "").strip()
        if ingredient_id not in table:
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
            alt_id = str(raw_alt.get("ingredient_id") or "").strip()
            if alt_id not in table:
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
    shared: bool = False,
) -> list[Recipe]:
    """Import the starter catalog into user_id's library.

    shared=True stores it once under the reserved shared owner with deterministic
    "thyme-<catalog id>" recipe ids (idempotent; ratings survive a reseed).
    """
    store = store or get_recipe_store()
    rows = load_rows()
    # Instructions scraped from each recipe's own page live in a LOCAL, gitignored file (never in the
    # CSV). Only the shared library uses them; recipes without an entry stay exactly as they are.
    scraped_steps = catalog_instructions.load_steps() if shared else {}
    # The same local file may carry each page's recipeYield. It only fills in servings the CSV doesn't have.
    scraped_yields = catalog_instructions.load_yields() if shared else {}

    stamp = datetime.now(timezone.utc).isoformat()
    recipes: list[Recipe] = []
    for row in rows:
        lines = _split_lines(row.get("ingredients"))
        if not lines:
            continue
        ingredients, ingredient_ids, allergens, needs_check = _resolve_ingredient_lines(lines)
        ingredients, ingredient_ids, allergens, needs_check = _apply_seed_overrides(
            row.get("recipe_id", ""), row.get("ingredient_overrides") or [],
            ingredients, ingredient_ids, allergens, needs_check,
        )
        title = (row.get("name") or "").strip() or "Untitled recipe"
        instructions = (row.get("instructions") or "").strip()
        merged_steps = None if instructions else scraped_steps.get((row.get("recipe_id") or "").strip())
        if merged_steps:
            instructions = catalog_instructions.render_steps(merged_steps)
        tags = _catalog_tags(row)
        tags += [t for t in seed_meal_tags(row.get("meal_type")) if t not in tags]  # the meal tags Choose recipes reads
        # Servings: the CSV's own column; else its yield column ("24; 24 squares"); else the page's recipeYield.
        # When it comes from a yield, keep the wording: "24 cookies" is not 24 people (see servings.py).
        scraped_yield = scraped_yields.get((row.get("recipe_id") or "").strip())
        if _parse_int(row.get("servings")):
            servings, yield_text = _parse_int(row.get("servings")), None
        elif _parse_int(row.get("yield")):
            servings, yield_text = _parse_int(row.get("yield")), servings_mod.csv_yield_text(row.get("yield"))
        else:
            servings = parse_servings(scraped_yield)
            yield_text = str(scraped_yield).strip()[: servings_mod.MAX_YIELD_CHARS] if servings and scraped_yield else None
        prep = prep_style.derive(
            title=title, tags=tags, text=instructions,
            prep_minutes=_parse_int(row.get("prep_time")), cook_minutes=_parse_int(row.get("cook_time")),
            total_minutes=_parse_int(row.get("total_time")),
        )

        recipe = Recipe(
            user_id=user_id,
            recipe_id=shared_recipe_id(row["recipe_id"]) if shared else str(uuid.uuid4()),
            source="upload",
            title=title,
            raw_text=_build_raw_text(title, (row.get("description") or "").strip(), lines, instructions),
            total_time_minutes=_parse_int(row.get("total_time")),
            servings=servings,
            yield_text=yield_text,
            cuisine=(row.get("cuisine") or "").strip() or None,
            tags=tags,
            ingredient_keywords=[ing.name.lower() for ing in ingredients[:12]],
            ingredients=ingredients,
            ingredient_ids=ingredient_ids,
            allergens=allergens,
            needs_check=needs_check,
            steps=merged_steps or ([instructions] if instructions else []),
            source_doc=SEED_SOURCE_DOC,
            source_url=(row.get("source_url") or "").strip() or None,
            source_name=(row.get("source_name") or "").strip() or None,
            image_url=clean_image_url(row.get("image_url")),
            prep_styles=prep.prep_styles,
            hands_on_minutes=prep.hands_on_minutes,
            catalog_version=CATALOG_VERSION if shared else None,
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
