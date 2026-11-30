"""Clear needs_check gaps on already-stored recipes, in two tiers:

1. Free — re-run the deterministic matcher (now modifier/plural aware, see
   normalize.py:_match_ingredient_text) on anything still unresolved. Picks
   up algorithm improvements without any LLM call.
2. AI — whatever's still unresolved after that gets exactly one LLM
   resolution per distinct name across the whole library (not per line),
   via ingredients/service.py:resolve_with_agent — merge onto an existing
   entry, or create a draft one. Same mechanism seed_import.py's
   resolve_with_ai uses for the bulk CSV import; this is the same thing
   for recipes already sitting in the library.
"""

from __future__ import annotations

from typing import Any, Callable

from app.modules.rag.index import index_recipes
from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.ingredients import is_valid_candidate
from app.modules.recipes.normalize import _ingredient_table_and_patterns, _match_ingredient_text
from app.modules.recipes.schemas import Ingredient, Recipe
from app.modules.recipes.store import RecipeStore, get_recipe_store

ProgressFn = Callable[[dict[str, Any]], None] | None


def _apply_match(
    ing: Ingredient, index: int, ingredient_id: str | None, table: dict[str, dict]
) -> tuple[Ingredient, str | None, set[str]]:
    # find_allergens runs on the name regardless of match, same as the
    # original resolver — a table allergen and a keyword-rule allergen are
    # independent sources, and this is a newly-resolved line so neither
    # has been unioned into recipe.allergens yet.
    rule_allergens = find_allergens(ing.name)
    if ingredient_id:
        entry = table.get(ingredient_id, {})
        return (
            ing.model_copy(update={"ingredient_id": ingredient_id, "category": entry.get("category")}),
            None,
            set(entry.get("allergens", [])) | rule_allergens,
        )
    return ing, f"ingredients[{index}]: {ing.name!r} did not match the ingredient table", rule_allergens


def _rebuild_recipe(recipe: Recipe, resolved: dict[int, str | None], table: dict[str, dict]) -> Recipe:
    # Start from the recipe's existing allergens (already covers every
    # already-resolved line's table + keyword-rule allergens) and only add
    # to it — never recompute from scratch, so a rule-based allergen that
    # doesn't correspond to any table id is never silently dropped.
    new_ingredients: list[Ingredient] = []
    allergens = set(recipe.allergens)
    needs_check: list[str] = []
    for index, ing in enumerate(recipe.ingredients):
        if ing.ingredient_id:
            new_ingredients.append(ing)
            continue
        new_ing, miss, ing_allergens = _apply_match(ing, index, resolved.get(index), table)
        new_ingredients.append(new_ing)
        allergens |= ing_allergens
        if miss:
            needs_check.append(miss)
    ingredient_ids = sorted({i.ingredient_id for i in new_ingredients if i.ingredient_id})
    return recipe.model_copy(
        update={
            "ingredients": new_ingredients,
            "ingredient_ids": ingredient_ids,
            "allergens": sorted(allergens),
            "needs_check": needs_check,
        }
    )


def rematch_library(user_id: str, *, store: RecipeStore | None = None) -> int:
    """Tier 1 (free). Returns the number of recipes updated."""
    store = store or get_recipe_store()
    table, _ = _ingredient_table_and_patterns()
    updated: list[Recipe] = []

    for recipe in store.list_for_user(user_id):
        resolved = {
            i: _match_ingredient_text(ing.name, table)
            for i, ing in enumerate(recipe.ingredients)
            if not ing.ingredient_id
        }
        if not any(resolved.values()):
            continue
        updated.append(_rebuild_recipe(recipe, resolved, table))

    for recipe in updated:
        store.put(recipe)
    if updated:
        index_recipes(user_id, updated)
    return len(updated)


def resolve_remaining_with_ai(
    user_id: str,
    llm: Any,
    *,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
) -> int:
    """Tier 2 (AI). Returns the number of recipes updated."""
    from app.modules.ingredients import service as ingredients_service

    store = store or get_recipe_store()
    recipes = store.list_for_user(user_id)

    distinct_names: list[str] = []
    seen: set[str] = set()
    for recipe in recipes:
        for ing in recipe.ingredients:
            if ing.ingredient_id:
                continue
            key = ing.name.strip().lower()
            # Skip bare prep/state words ("boneless" on its own isn't an
            # ingredient — see ingredients.py's is_valid_candidate) so the
            # agent is never asked to invent an entry for one; it stays in
            # needs_check instead, same as seed_import.py's AI path already does.
            if key and key not in seen and is_valid_candidate(key):
                seen.add(key)
                distinct_names.append(ing.name)

    if not distinct_names:
        return 0

    name_to_id: dict[str, str] = {}
    for name in distinct_names:
        entry, created, _matched = ingredients_service.resolve_with_agent(name, llm)
        name_to_id[name.strip().lower()] = entry.id
        if on_progress:
            verb = "drafted new" if created else "matched existing"
            on_progress(
                {
                    "stage": "resolve_ingredients",
                    "message": f'{verb} ingredient "{name}" → {entry.id}',
                }
            )

    table, _ = _ingredient_table_and_patterns()  # fresh — resolve_with_agent clears the cache on writes
    updated: list[Recipe] = []
    for recipe in recipes:
        resolved = {
            i: name_to_id.get(ing.name.strip().lower())
            for i, ing in enumerate(recipe.ingredients)
            if not ing.ingredient_id
        }
        if not any(resolved.values()):
            continue
        updated.append(_rebuild_recipe(recipe, resolved, table))

    for recipe in updated:
        store.put(recipe)
    if updated:
        index_recipes(user_id, updated)
    return len(updated)
