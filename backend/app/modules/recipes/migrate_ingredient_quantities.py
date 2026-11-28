"""One-off: re-split already-stored ingredient lines into quantity/unit/name.

Recipes imported before split_quantity_unit_name existed (recipes/ingredients.py)
had the whole raw line stuffed into Ingredient.name with quantity/unit left
null. This re-parses those in place — deterministic regex, no LLM/API call —
and leaves alone anything that already has a quantity or unit (new imports,
manually edited recipes, the web-clean LLM path).

Run once, from backend/: python -m app.modules.recipes.migrate_ingredient_quantities
"""

from __future__ import annotations

from collections.abc import Iterator

from app.modules.rag.index import index_recipes
from app.modules.recipes.ingredients import split_quantity_unit_name
from app.modules.recipes.schemas import Ingredient, Recipe
from app.modules.recipes.store import LocalRecipeStore, MongoRecipeStore, RecipeStore, get_recipe_store


def _iter_all_recipes(store: RecipeStore) -> Iterator[Recipe]:
    """Every stored recipe, across all users — RecipeStore only exposes
    per-user listing, so this reaches past the protocol for the two local
    backends. Add a case here if/when DynamoRecipeStore needs migrating too."""
    if isinstance(store, MongoRecipeStore):
        for doc in store._collection.find({}):
            doc.pop("_id", None)
            yield Recipe.model_validate(doc)
    elif isinstance(store, LocalRecipeStore):
        for path in store.root.glob("*.json"):
            yield from store.list_for_user(path.stem)
    else:
        raise NotImplementedError(f"Migration not implemented for {type(store).__name__}")


def _migrate_ingredient(ing: Ingredient) -> Ingredient:
    if ing.quantity or ing.unit:
        return ing  # already split — don't touch a value someone set on purpose
    quantity, unit, name = split_quantity_unit_name(ing.name)
    if quantity is None and unit is None:
        return ing  # nothing to extract (e.g. "salt to taste")
    return ing.model_copy(update={"name": name, "quantity": quantity, "unit": unit})


def migrate_recipe(recipe: Recipe) -> tuple[Recipe, bool]:
    new_ingredients = [_migrate_ingredient(ing) for ing in recipe.ingredients]
    if new_ingredients == recipe.ingredients:
        return recipe, False
    return recipe.model_copy(update={"ingredients": new_ingredients}), True


def main() -> None:
    store = get_recipe_store()
    updated_recipes = 0
    updated_lines = 0
    by_user: dict[str, list[Recipe]] = {}

    for recipe in _iter_all_recipes(store):
        new_recipe, changed = migrate_recipe(recipe)
        if not changed:
            continue
        store.put(new_recipe)
        updated_recipes += 1
        updated_lines += sum(
            1 for old, new in zip(recipe.ingredients, new_recipe.ingredients) if old != new
        )
        by_user.setdefault(new_recipe.user_id, []).append(new_recipe)

    for user_id, recipes in by_user.items():
        index_recipes(user_id, recipes)

    print(f"Updated {updated_recipes} recipe(s), {updated_lines} ingredient line(s).")


if __name__ == "__main__":
    main()
