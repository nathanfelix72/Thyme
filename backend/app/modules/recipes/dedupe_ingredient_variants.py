"""One-off: merge ingredient-table entries that are just a modifier away
from another entry (e.g. "warm_water"/"cold_water" vs. "water") into the
base entry, then remap any already-stored recipes that reference the
merged-away id.

These accumulated because bootstrap.py's draft tool counts unmatched core
names without stripping preparation/temperature words — "warm water" and
"water" looked like two different unmatched names at the time. The live
matcher now tries a modifier-stripped pass too (normalize.py:
_match_ingredient_text), which prevents new duplicates like this, but
can't fix ones that already exist and win the match directly via their
own (more specific) aliases.

Run once, from backend/: python -m app.modules.recipes.dedupe_ingredient_variants
"""

from __future__ import annotations

from app.modules.ingredients.schemas import IngredientEntry
from app.modules.ingredients.store import get_ingredient_store
from app.modules.recipes.ingredients import strip_modifiers
from app.modules.recipes.migrate_ingredient_quantities import _iter_all_recipes
from app.modules.recipes.normalize import clear_ingredient_cache
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.store import get_recipe_store
from app.modules.rag.index import index_recipes


def _base_id(entry_id: str) -> str:
    return "_".join(
        part for part in strip_modifiers(entry_id.replace("_", " ")).split()
    )


def find_duplicate_groups(entries: list[IngredientEntry]) -> dict[str, list[IngredientEntry]]:
    """canonical_id -> [duplicate entries that should merge into it]."""
    by_id = {e.id: e for e in entries}
    groups: dict[str, list[IngredientEntry]] = {}
    for entry in entries:
        base = _base_id(entry.id)
        if base == entry.id or base not in by_id:
            continue
        groups.setdefault(base, []).append(entry)
    return groups


def merge_entries(canonical: IngredientEntry, duplicate: IngredientEntry) -> IngredientEntry:
    aliases = list(canonical.aliases)
    for alias in [*duplicate.aliases, duplicate.id.replace("_", " ")]:
        if alias.lower() not in {a.lower() for a in aliases}:
            aliases.append(alias)
    allergens = sorted(set(canonical.allergens) | set(duplicate.allergens))
    substitutes = sorted(set(canonical.substitutes) | set(duplicate.substitutes))
    return canonical.model_copy(
        update={
            "aliases": aliases,
            "allergens": allergens,
            "substitutes": substitutes,
            "pantry_staple": canonical.pantry_staple or duplicate.pantry_staple,
        }
    )


def _remap_recipe(recipe: Recipe, remap: dict[str, str]) -> tuple[Recipe, bool]:
    changed = False
    new_ingredients = []
    for ing in recipe.ingredients:
        if ing.ingredient_id in remap:
            ing = ing.model_copy(update={"ingredient_id": remap[ing.ingredient_id]})
            changed = True
        new_ingredients.append(ing)
    if not changed:
        return recipe, False
    ingredient_ids = sorted({i.ingredient_id for i in new_ingredients if i.ingredient_id})
    return recipe.model_copy(update={"ingredients": new_ingredients, "ingredient_ids": ingredient_ids}), True


def main() -> None:
    ingredient_store = get_ingredient_store()
    entries = ingredient_store.list_all()
    groups = find_duplicate_groups(entries)

    if not groups:
        print("No modifier-duplicate ingredient entries found.")
        return

    remap: dict[str, str] = {}
    for canonical_id, duplicates in groups.items():
        canonical = ingredient_store.get(canonical_id)
        if not canonical:
            continue
        for dup in duplicates:
            canonical = merge_entries(canonical, dup)
            remap[dup.id] = canonical_id
            print(f'Merging "{dup.id}" into "{canonical_id}"')
        ingredient_store.put(canonical)
        for dup in duplicates:
            ingredient_store.delete(dup.id)
    clear_ingredient_cache()

    recipe_store = get_recipe_store()
    updated_recipes = 0
    by_user: dict[str, list[Recipe]] = {}
    for recipe in _iter_all_recipes(recipe_store):
        new_recipe, changed = _remap_recipe(recipe, remap)
        if not changed:
            continue
        recipe_store.put(new_recipe)
        updated_recipes += 1
        by_user.setdefault(new_recipe.user_id, []).append(new_recipe)

    for user_id, recipes in by_user.items():
        index_recipes(user_id, recipes)

    print(f"\nMerged {len(remap)} duplicate ingredient entr{'y' if len(remap) == 1 else 'ies'}.")
    print(f"Updated {updated_recipes} recipe(s) that referenced a merged-away id.")


if __name__ == "__main__":
    main()
