
"""
Thyme CSV Recipe Importer

Converts CSV recipes into Thyme's existing recipe format,
saves them to the user's library, and indexes them in ChromaDB.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
from pathlib import Path

from app.modules.recipes.schemas import Recipe
from app.modules.recipes.store import get_recipe_store
from app.modules.rag.index import index_recipes
from app.modules.shared import config


# ==================================================
# DATA CLEANING HELPERS
# ==================================================

def positive_int(value: str | None) -> int | None:
    """Convert numeric values without inventing missing data."""

    try:
        number = float(value or "")

        if number > 0 and number.is_integer():
            return int(number)

        return None

    except (ValueError, TypeError):
        return None


def split_values(value: str | None) -> list[str]:
    """Convert semicolon-separated values into lists."""

    return list(dict.fromkeys(
        item.strip()
        for item in (value or "").split(";")
        if item.strip()
    ))


# ==================================================
# CONVERT CSV ROW TO THYME RECIPE
# ==================================================

def convert_recipe(
    row: dict[str, str],
    user_id: str,
) -> Recipe | None:

    title = row.get("name", "").strip()
    source_url = row.get("source_url", "").strip()

    if not title or not source_url:
        return None

    ingredients = split_values(row.get("ingredients"))
    total_time = positive_int(row.get("total_time"))
    servings = positive_int(row.get("servings"))

    # Preserve meal classifications.
    tags = list(dict.fromkeys(
        split_values(row.get("meal_type"))
        + split_values(row.get("category"))
        + split_values(row.get("tags"))
    ))

    # Generate stable IDs to prevent duplicate imports.
    recipe_id = "csv_" + hashlib.sha256(
        source_url.encode("utf-8")
    ).hexdigest()[:32]

    # Build recipe text for semantic search.
    raw_parts = [title]

    description = row.get("description", "").strip()

    if description:
        raw_parts.append(description)

    if ingredients:
        raw_parts.append(
            "Ingredients:\n" + "\n".join(ingredients)
        )

    if total_time is not None:
        raw_parts.append(
            f"Total time: {total_time} minutes"
        )

    if servings is not None:
        raw_parts.append(f"Servings: {servings}")

    if tags:
        raw_parts.append(
            "Meal type: " + ", ".join(tags)
        )

    source_name = row.get("source_name", "").strip()

    raw_parts.append(
        f"Source: {source_name}\n{source_url}"
    )

    raw_parts.append(
        "Cooking instructions are available at the original source."
    )

    # Use Thyme's existing recipe schema.
    return Recipe(
        user_id=user_id,
        recipe_id=recipe_id,
        source="web",
        title=title,
        raw_text="\n\n".join(raw_parts),
        total_time_minutes=total_time,
        servings=servings,
        cuisine=row.get("cuisine", "").strip() or None,
        tags=tags,
        ingredient_keywords=ingredients,
        source_url=source_url,
        ingredients=[],
        steps=[],
    )


# ==================================================
# IMPORT AND INDEX RECIPES
# ==================================================

def import_recipes(
    csv_path: Path,
    user_id: str,
    apply: bool,
) -> None:

    # Prevent accidental production database imports.
    if config.THYME_ENV == "aws":
        raise RuntimeError(
            "This importer is intended for local development only."
        )

    store = get_recipe_store()

    existing_recipes = store.list_for_user(user_id)

    existing_ids = {
        recipe.recipe_id for recipe in existing_recipes
    }

    recipes = []
    skipped = 0
    seen_ids = set(existing_ids)

    # Read and convert the CSV recipes.
    with csv_path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as file:

        reader = csv.DictReader(file)

        required_columns = {
            "name",
            "source_url",
            "ingredients",
            "total_time",
        }

        if not required_columns.issubset(
            set(reader.fieldnames or [])
        ):
            raise ValueError(
                "CSV is missing required recipe columns."
            )

        for row in reader:

            recipe = convert_recipe(row, user_id)

            if recipe is None:
                skipped += 1
                continue

            if recipe.recipe_id in seen_ids:
                skipped += 1
                continue

            seen_ids.add(recipe.recipe_id)
            recipes.append(recipe)

    # Report what will be imported.
    timed_recipes = sum(
        recipe.total_time_minutes is not None
        for recipe in recipes
    )

    print("\nTHYME RECIPE IMPORT")
    print("=" * 50)
    print(f"Existing recipes: {len(existing_recipes)}")
    print(f"New recipes: {len(recipes)}")
    print(f"Skipped recipes: {skipped}")
    print(f"Recipes with cooking times: {timed_recipes}")
    print(
        f"Recipes without cooking times: "
        f"{len(recipes) - timed_recipes}"
    )

    # Do not save anything during a dry run.
    if not apply:
        print("\nDRY RUN: No recipes saved or indexed.")
        print("Use --apply to complete the import.")
        return

    # Save recipes using the existing recipe store.
    if recipes:
        store.put_many(recipes)

    print(f"\nSaved {len(recipes)} new recipes.")

    # Index CSV recipes for semantic search.
    # Re-indexing also allows recovery after an interrupted import.
    stored_recipes = store.list_for_user(user_id)

    csv_recipes = [
        recipe
        for recipe in stored_recipes
        if recipe.recipe_id.startswith("csv_")
    ]

    indexed = index_recipes(user_id, csv_recipes)

    print(f"Indexed {indexed} CSV recipes.")
    print("\nImport complete!")


# ==================================================
# COMMAND LINE INTERFACE
# ==================================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(
        description="Import CSV recipes into Thyme."
    )

    parser.add_argument(
        "--csv",
        required=True,
        type=Path,
        help="Path to the recipe CSV file.",
    )

    parser.add_argument(
        "--user-id",
        required=True,
        help="Thyme user ID for the recipe library.",
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Save and index recipes instead of a dry run.",
    )

    args = parser.parse_args()

    import_recipes(
        args.csv,
        args.user_id,
        args.apply,
    )
