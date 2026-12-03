"""Home's "You might like": Thyme library recipes similar to what the user rated 4-5 stars.

Similarity is nearest neighbours in the shared library's existing embedding index (the same
Chroma collection Find uses): each liked recipe is its own query. The per-recipe lists are
merged round-robin (so one favourite can't crowd out the rest) and de-duplicated. Anything
the user already rated or marked "not for me", already has a copy of, or that conflicts with
their allergens / always-exclude list is dropped. With nothing liked yet (or nothing left
after filtering) it falls back to the best community-rated Thyme library recipes, then a
varied sample, and says so.
"""

from __future__ import annotations

import random
from datetime import date
from typing import Any, Callable, Literal

from pydantic import BaseModel

from app.modules.recipes.marks import get_recipe_mark_store, ratings_for_user
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.shared_library import (
    SHARED_USER_ID,
    SharedRecipeSummary,
    copied_shared_ids,
)
from app.modules.recipes.store import RecipeStore, get_recipe_store
from app.modules.settings.store import get_store

MAX_PICKS = 6
LIKED_MIN_RATING = 4  # 4 and 5 stars count as "liked"
MAX_LIKED_SEEDS = 8  # how many liked recipes seed the search (best-rated first)
NEIGHBORS_PER_SEED = 30  # nearest neighbours fetched per liked recipe, before filtering
POPULAR_MIN_AVG = 3.5  # the community-rated fallback only shows recipes at least this well rated

HEADING_SIMILAR = "You might like"
HEADING_POPULAR = "Popular in the Thyme library"
NUDGE_RATE = "Rate recipes to get picks just for you."


class Pick(SharedRecipeSummary):
    reason: str


class Recommendations(BaseModel):
    mode: Literal["similar", "popular"]
    heading: str
    nudge: str | None = None
    picks: list[Pick]


Neighbors = Callable[[str], list[tuple[str, float]]]


def _shared_neighbors(text: str) -> list[tuple[str, float]]:
    """(shared recipe id, similarity) nearest to `text` in the Thyme library index."""
    from app.modules.rag.index import search_recipes

    try:
        hits = search_recipes(SHARED_USER_ID, query=text, n_results=NEIGHBORS_PER_SEED)
    except Exception:  # noqa: BLE001 - an unbuilt/broken index just means no similar picks
        return []
    return [(h["recipe_id"], float(h["score"])) for h in hits]


def _pick(recipe: Recipe, reason: str, community: dict[str, tuple[float, int]]) -> Pick:
    avg, count = community.get(recipe.recipe_id, (None, 0))
    return Pick(**recipe.summary().model_dump(), community_avg=avg, community_count=count, reason=reason)


def recommend(
    user_id: str,
    *,
    store: RecipeStore | None = None,
    neighbors: Neighbors | None = None,
    today: date | None = None,
) -> Recommendations:
    from app.modules.rag.service import _merge_excludes, _passes_ingredient_filters

    store = store or get_recipe_store()
    neighbors = neighbors or _shared_neighbors
    settings = get_store().get(user_id)
    allergies = set(settings.allergies or [])
    excludes = _merge_excludes(settings.always_exclude_ingredients, [])
    ratings = ratings_for_user(user_id)
    community = get_recipe_mark_store().shared_rating_summary()
    copies = copied_shared_ids(user_id, store)
    own_titles = {r.title.strip().casefold() for r in store.list_for_user(user_id)}
    rated_shared = {ref.split("#", 1)[1] for ref, rating in ratings.items() if ref.startswith("shared#") and rating is not None}

    def eligible(recipe: Recipe) -> bool:
        return (
            recipe.recipe_id not in rated_shared  # rated before, including "not for me"
            and recipe.recipe_id not in copies
            and recipe.title.strip().casefold() not in own_titles
            and not (allergies & set(recipe.allergens))
            and _passes_ingredient_filters(recipe, [], excludes)
        )

    # ---- similar to what they liked
    liked: list[tuple[int, Recipe]] = []
    for ref, rating in ratings.items():
        if rating is None or rating < LIKED_MIN_RATING:
            continue
        owner, _, recipe_id = ref.partition("#")
        recipe = store.get(user_id if owner == "me" else SHARED_USER_ID, recipe_id)
        if recipe is not None:
            liked.append((rating, recipe))
    liked.sort(key=lambda pair: (-pair[0], pair[1].title.casefold()))

    lists: list[tuple[Recipe, list[Recipe]]] = []
    for _rating, seed in liked[:MAX_LIKED_SEEDS]:
        found: list[Recipe] = []
        for rid, _score in sorted(neighbors(seed.embed_text()), key=lambda hit: -hit[1]):
            recipe = store.get(SHARED_USER_ID, rid)
            if recipe is not None and recipe.recipe_id != seed.recipe_id and eligible(recipe):
                found.append(recipe)
        lists.append((seed, found))

    picks: list[Pick] = []
    chosen: set[str] = set()
    for depth in range(NEIGHBORS_PER_SEED):  # round-robin across the liked recipes
        for seed, found in lists:
            if len(picks) >= MAX_PICKS:
                break
            candidates = [r for r in found[depth:] if r.recipe_id not in chosen][:1]
            if candidates:
                chosen.add(candidates[0].recipe_id)
                picks.append(_pick(candidates[0], f"Because you liked {seed.title}", community))
        if len(picks) >= MAX_PICKS:
            break
    if picks:
        return Recommendations(mode="similar", heading=HEADING_SIMILAR, picks=picks)

    # ---- fallback: popular, then a varied sample
    pool = [r for r in store.list_for_user(SHARED_USER_ID) if eligible(r)]
    rated = sorted(
        (r for r in pool if community.get(r.recipe_id, (0.0, 0))[1] and community[r.recipe_id][0] >= POPULAR_MIN_AVG),
        key=lambda r: (-community[r.recipe_id][0], -community[r.recipe_id][1], r.title.casefold()),
    )[:MAX_PICKS]
    for r in rated:
        avg, count = community[r.recipe_id]
        picks.append(_pick(r, f"Rated {avg:.1f}★ by {count} {'cook' if count == 1 else 'cooks'}", community))
        chosen.add(r.recipe_id)
    if len(picks) < MAX_PICKS:
        rng = random.Random(f"{user_id}:{(today or date.today()).isoformat()}")  # varies day to day, stable within a day
        buckets: dict[str, list[Recipe]] = {}
        for r in sorted((r for r in pool if r.recipe_id not in chosen), key=lambda r: r.recipe_id):
            key = r.dish_type_user or r.dish_type or (r.cuisine or "").casefold() or (r.tags[0].casefold() if r.tags else "")
            buckets.setdefault(key, []).append(r)
        for items in buckets.values():
            rng.shuffle(items)
        order = list(buckets.values())
        rng.shuffle(order)
        while len(picks) < MAX_PICKS and any(order):
            for items in order:
                if items and len(picks) < MAX_PICKS:
                    picks.append(_pick(items.pop(), "A pick from the Thyme library", community))
    return Recommendations(mode="popular", heading=HEADING_POPULAR, nudge=NUDGE_RATE, picks=picks)
