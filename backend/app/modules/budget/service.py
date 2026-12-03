"""Recipe cost estimate: what the ingredients you don't already have would cost
at the user's saved Kroger store (full package prices, as at checkout)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.modules import pantry as pantry_store
from app.modules.budget import pricing
from app.modules.budget.schemas import CostLine, RecipeCostResponse, UnpricedIngredient
from app.modules.ingredients import service as ingredient_service
from app.modules.pantry_match import ingredient_in_pantry, pantry_ingredient_ids
from app.modules.recipes.schemas import Ingredient
from app.modules.recipes.service import get_recipe
from app.modules.settings.store import get_store  # read-only use
from app.modules.shared.kroger_terms import kroger_search_term
from app.modules.shop import kroger_client

_LOOKUP_WORKERS = 5


class RecipeNotFound(LookupError):
    pass


def _fetch(job: tuple[Ingredient, str], location_id: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    """(matches, None) on success; (None, reason) when Kroger can't be reached."""
    ingredient, term = job
    try:
        return pricing.lookup_matches(str(ingredient.ingredient_id), term, location_id), None
    except kroger_client.KrogerError as exc:
        return None, f"Kroger lookup failed: {exc}"


def estimate_recipe_cost(user_id: str, recipe_id: str) -> RecipeCostResponse:
    recipe = get_recipe(user_id, recipe_id)
    if recipe is None:
        raise RecipeNotFound(recipe_id)

    def unavailable(message: str, **extra: Any) -> RecipeCostResponse:
        return RecipeCostResponse(
            status="unavailable",
            message=message,
            recipe_id=recipe.recipe_id,
            title=recipe.title,
            **extra,
        )

    if not kroger_client.configured():
        return unavailable("Kroger price lookups aren't configured on this server.")
    settings = get_store().get(user_id)
    store = settings.kroger_store  # {location_id, name, address}, set on the Kroger Connection tab
    location_id = store["location_id"] if store else None
    if not location_id:
        return unavailable(
            "No Kroger store selected yet. Choose one on the Kroger Connection tab of your Profile to see prices."
        )

    servings = recipe.servings or settings.default_servings or None
    pantry_items = pantry_store.list_items(user_id)
    pantry_ids = pantry_ingredient_ids(pantry_items)

    # Walk the recipe in order, deciding each ingredient's fate; only the ones
    # that need a Kroger lookup go into `jobs`.
    lines: list[CostLine | None] = []
    unpriced: list[UnpricedIngredient] = []
    jobs: list[tuple[Ingredient, str]] = []
    job_slots: list[int] = []
    seen_ids: set[str] = set()

    for ingredient in recipe.ingredients:
        name = ingredient.name.strip()
        if not name:
            continue
        if ingredient_in_pantry(ingredient, pantry_items, pantry_ids):
            lines.append(CostLine(ingredient_id=ingredient.ingredient_id, name=name, in_pantry=True))
            continue
        if not ingredient.ingredient_id:
            unpriced.append(UnpricedIngredient(name=name, reason="Not matched to the ingredient catalog"))
            continue
        if ingredient.ingredient_id in seen_ids:
            continue  # same item listed twice — you'd buy one package
        seen_ids.add(ingredient.ingredient_id)
        entry = ingredient_service.get_ingredient(ingredient.ingredient_id)
        if entry is None:
            unpriced.append(
                UnpricedIngredient(
                    ingredient_id=ingredient.ingredient_id,
                    name=name,
                    reason="Ingredient not found in the catalog",
                )
            )
            continue
        jobs.append((ingredient, kroger_search_term(entry.id, entry.aliases)))
        job_slots.append(len(lines))
        lines.append(None)  # placeholder, filled below to keep recipe order

    with ThreadPoolExecutor(max_workers=_LOOKUP_WORKERS) as pool:
        results = list(pool.map(lambda job: _fetch(job, location_id), jobs))

    for (ingredient, _term), slot, (matches, error) in zip(jobs, job_slots, results):
        name = ingredient.name.strip()
        reason = error
        best = None
        if matches is not None:
            best = pricing.cheapest_match(matches)
            if not matches:
                reason = "No Kroger matches found"
            elif best is None:
                reason = "No price listed for any Kroger match"
        if best is None:
            unpriced.append(
                UnpricedIngredient(
                    ingredient_id=ingredient.ingredient_id,
                    name=name,
                    reason=reason or "Could not be priced",
                )
            )
            lines[slot] = None
            continue
        lines[slot] = CostLine(
            ingredient_id=ingredient.ingredient_id,
            name=name,
            product=best.get("description"),
            size=best.get("size"),
            price=round(pricing.effective_price(best) or 0.0, 2),
            regular_price=best.get("regular_price"),
            on_sale=pricing.is_on_sale(best),
        )

    final_lines = [line for line in lines if line is not None]
    total = round(sum(line.price or 0.0 for line in final_lines if not line.in_pantry), 2)
    return RecipeCostResponse(
        status="ok",
        recipe_id=recipe.recipe_id,
        title=recipe.title,
        location_id=location_id,
        location_name=store.get("name"),
        servings=servings,
        total=total,
        cost_per_serving=round(total / servings, 2) if servings else None,
        lines=final_lines,
        unpriced=unpriced,
    )
