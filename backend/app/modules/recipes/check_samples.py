"""Validates the sample recipes against the ingredient table.

Run after editing samples/ or data/ingredients.json. Exits non-zero if
anything's wrong — a stale hand-filled allergens[] union is exactly the kind
of bug that stays invisible until someone with an allergy trusts it.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.ingredients import (
    derive_allergens,
    find_duplicate_keys,
    load_ingredient_entries,
    load_ingredient_table,
    normalize_unit,
)
from app.modules.recipes.preview_schemas import PreviewRecipe as Recipe

SAMPLES_DIR = Path(__file__).resolve().parent / "samples"


def load_samples() -> list[Recipe]:
    return [
        Recipe.model_validate(json.loads(path.read_text(encoding="utf-8")))
        for path in sorted(SAMPLES_DIR.glob("*.json"))
    ]


def check_recipe(recipe: Recipe, table: dict[str, dict]) -> list[str]:
    """Problems found in one recipe, empty if it's clean.

    Re-derives ids/allergens/needs_check by feeding the recipe's own stored
    ingredient_ids back through derive_allergens — a stored id is exactly the
    string resolve_ingredient_id should match against the table — rather than
    recomputing the union by hand, so this is actually exercising the code
    Stage 2 will call, not a second copy of its logic.
    """
    problems: list[str] = []
    stored_ids = [ingredient.ingredient_id for ingredient in recipe.ingredients]
    resolved_ids, allergens, needs_check = derive_allergens(stored_ids, table)

    if resolved_ids != stored_ids:
        problems.append(f"re-resolved ids {resolved_ids} != stored {stored_ids}")
    if sorted(allergens) != sorted(recipe.allergens):
        problems.append(f"allergens {sorted(allergens)} != stored {sorted(recipe.allergens)}")
    if needs_check != recipe.needs_check:
        problems.append(f"needs_check {needs_check} != stored {recipe.needs_check}")

    implied_allergens: set[str] = set()
    for ingredient in recipe.ingredients:
        implied_allergens.update(find_allergens(ingredient.raw_text))
    missing = implied_allergens - set(recipe.allergens)
    if missing:
        problems.append(f"raw_text implies allergen(s) {sorted(missing)} not present in stored allergens {sorted(recipe.allergens)}")

    for index, ingredient in enumerate(recipe.ingredients):
        tag = f"ingredients[{index}]"

        if ingredient.quantity is not None and ingredient.quantity.min > ingredient.quantity.max:
            problems.append(f"{tag}: quantity.min ({ingredient.quantity.min}) > quantity.max ({ingredient.quantity.max})")

        if ingredient.unit is not None and normalize_unit(ingredient.unit) != ingredient.unit:
            problems.append(
                f"{tag}: unit '{ingredient.unit}' is not normalized (expected '{normalize_unit(ingredient.unit)}')"
            )

    return problems


def main() -> None:
    entries = load_ingredient_entries()
    table = load_ingredient_table()
    recipes = load_samples()
    total_problems = 0

    table_problems = find_duplicate_keys(entries)
    total_problems += len(table_problems)
    print(f"ingredients.json: {len(entries)} entries — {'OK' if not table_problems else f'{len(table_problems)} problem(s)'}")
    for problem in table_problems:
        print(f"  - {problem}")

    for recipe in recipes:
        problems = check_recipe(recipe, table)
        total_problems += len(problems)
        status = "OK" if not problems else f"{len(problems)} problem(s)"
        print(
            f"{recipe.id}: {len(recipe.ingredients)} ingredients, "
            f"{len(recipe.allergens)} allergens, {len(recipe.needs_check)} needs_check — {status}"
        )
        for problem in problems:
            print(f"  - {problem}")

    print(f"\n{len(recipes)} recipes checked, {total_problems} problem(s) total.")
    if total_problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
