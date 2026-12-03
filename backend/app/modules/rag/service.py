"""Filter + embedding similarity search over library; optional web previews."""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.modules.rag.index import index_recipe, search_recipes
from app.modules.rag.schemas import ChatResponse, RecommendResponse, SearchHit, SearchRequest, SearchResponse
from app.modules.rag.rating_weights import is_excluded, rating_adjustment, rating_reason
from app.modules.rag.web_search import build_web_query, tavily_extract_recipe_pages, tavily_search
from app.modules.recipes.allergen_rules import COMMON_ALLERGEN_IDS, find_allergens
from app.modules.recipes.ids import SHARED_USER_ID
from app.modules.recipes.marks import ratings_for_user, recipe_ref
from app.modules.recipes.shared_library import copied_shared_ids
from app.modules.recipes.schemas import Difficulty, Recipe
from app.modules.recipes.service import (
    get_recipe,
    recipes_from_web_snippets,
)
from app.modules.recipes.store import get_recipe_store
from app.modules.settings.store import get_store
from app.modules.shared.llm import build_chat_model
from app.modules import pantry as pantry_store
from app.modules.pantry_match import (
    pantry_coverage,  # public: the shop planner imports it from here
    pantry_ingredient_ids,
    recipe_pantry_coverage,
)

ProgressFn = Callable[[dict[str, Any]], None] | None

_FUZZY_RATIO = 0.78
_MAX_RECOMMEND_QUERY_CHARS = 1400  # leave headroom under the provider's 1500-character limit


# How many index hits to consider when the pantry-only filter will throw most of them away.
PANTRY_ONLY_CANDIDATES = 150


class ImpliedRecipeFilters(BaseModel):
    """Search constraints clearly implied by an Explore prompt."""

    include_ingredients: list[str] = Field(default_factory=list, max_length=12)
    exclude_ingredients: list[str] = Field(default_factory=list, max_length=12)
    exclude_allergens: list[str] = Field(default_factory=list, max_length=9)
    max_time_minutes: int | None = Field(default=None, ge=1, le=1440)
    difficulty: Difficulty | None = None
    cuisine: str | None = Field(default=None, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=12)
    require_pantry_match: bool = False
    pantry_only: bool = False
    pantry_missing_max: int | None = Field(default=None, ge=0, le=2)


_ALLERGEN_ALIASES = {
    "gluten": "wheat",
    "wheat / gluten": "wheat",
    "milk": "dairy",
    "nuts": "tree_nut",
    "tree nuts": "tree_nut",
}


def _infer_implied_filters(
    user_id: str,
    message: str,
    history: list[Any] | None,
) -> ImpliedRecipeFilters:
    """Ask the configured LLM for structured constraints before any retrieval.

    An extraction failure is non-fatal: explicit UI filters and saved allergy
    settings still apply, while the raw prompt remains the semantic query.
    """
    try:
        settings = get_store().get(user_id)
        model = build_chat_model(
            settings.provider,
            openai_api_key=settings.openai_api_key,
            anthropic_api_key=settings.anthropic_api_key,
            ollama_model=settings.ollama_model,
        )
        earlier_user_turns = [
            item.content if hasattr(item, "content") else item.get("content", "")
            for item in (history or [])
            if (item.role if hasattr(item, "role") else item.get("role", "user")) == "user"
        ][-6:]
        extracted = model.with_structured_output(ImpliedRecipeFilters).invoke([
            SystemMessage(content=(
                "Extract only clear recipe-search constraints from the user's request and recent user turns. "
                "Return empty or null fields when a constraint is not explicit or unambiguously implied. "
                "Recognize common allergen avoidance (including phrases like allergic to, no, without, "
                "or free of) and return canonical allergen ids only: dairy, egg, fish, shellfish, "
                "tree_nut, peanut, wheat, soy, sesame. Map gluten to wheat. Never infer an allergy "
                "from a recipe ingredient the user wants to include. Extract ingredient include/exclude, "
                "maximum time, difficulty, cuisine, tags, and pantry-only/match requirements when clear. "
                "For pantry_missing_max, use 0, 1, or 2 when the user specifies how many missing items "
                "are acceptable; if they say to allow more missing items without a number, use 2. "
                "A current follow-up can change an earlier pantry missing-item limit."
            )),
            HumanMessage(content=(
                f"Recent user requests: {json.dumps(earlier_user_turns, ensure_ascii=False)}\n"
                f"Current request: {message}"
            )),
        ])
        implied = ImpliedRecipeFilters.model_validate(extracted)
    except Exception:  # noqa: BLE001 — optional extraction must not break search
        implied = ImpliedRecipeFilters()

    # Make this common conversational refinement reliable even if a model
    # leaves the optional numeric field blank.
    if implied.pantry_missing_max is None and re.search(
        r"\ballow(?:ing)?\s+(?:me\s+)?more\s+missing\s+(?:items?|ingredients?)\b",
        message,
        re.IGNORECASE,
    ):
        implied = implied.model_copy(update={"pantry_missing_max": 2, "pantry_only": True})
    return implied


def _merge_implied_filters(
    request: SearchRequest,
    implied: ImpliedRecipeFilters,
) -> SearchRequest:
    """Merge inferred constraints, honoring explicit conversational refinements."""
    updates: dict[str, Any] = {}
    for field in ("include_ingredients", "exclude_ingredients", "tags"):
        merged: list[str] = []
        seen: set[str] = set()
        for item in [*getattr(request, field), *getattr(implied, field)]:
            value = str(item).strip()[:100]
            key = _norm(value)
            if value and key not in seen:
                seen.add(key)
                merged.append(value)
        updates[field] = merged[:24]

    allergens: list[str] = []
    for value in implied.exclude_allergens:
        key = _norm(str(value).replace("_", " "))
        canonical = _ALLERGEN_ALIASES.get(key, str(value).strip().lower().replace(" ", "_"))
        if canonical in COMMON_ALLERGEN_IDS and canonical not in allergens:
            allergens.append(canonical)
    updates["exclude_allergens"] = list(dict.fromkeys([*request.exclude_allergens, *allergens]))

    if implied.max_time_minutes is not None:
        updates["max_time_minutes"] = min(
            request.max_time_minutes, implied.max_time_minutes
        ) if request.max_time_minutes is not None else implied.max_time_minutes
    if request.difficulty is None and implied.difficulty is not None:
        updates["difficulty"] = implied.difficulty
    if not request.cuisine and implied.cuisine:
        updates["cuisine"] = implied.cuisine.strip()[:80] or None
    updates["require_pantry_match"] = request.require_pantry_match or implied.require_pantry_match
    updates["pantry_only"] = request.pantry_only or implied.pantry_only
    if implied.pantry_missing_max is not None:
        updates["pantry_missing_max"] = implied.pantry_missing_max
        updates["pantry_only"] = True
    return request.model_copy(update=updates)


def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum() or ch.isspace()).strip()


def _recommend_search_query(message: str, history: list[Any] | None) -> str:
    """Keep semantic search focused and within the provider's query-size limit.

    The full conversation still goes to the recommendation model below. Search only
    needs the current request plus a little user-authored context for short follow-ups;
    including assistant answers here can make an otherwise ordinary query enormous.
    """
    current = re.sub(r"\s+", " ", message).strip()
    earlier_user_messages = [
        re.sub(
            r"\s+",
            " ",
            item.content if hasattr(item, "content") else item.get("content", ""),
        ).strip()
        for item in (history or [])
        if (item.role if hasattr(item, "role") else item.get("role", "user")) == "user"
    ]

    query = current[:_MAX_RECOMMEND_QUERY_CHARS]
    for earlier in reversed(earlier_user_messages):
        if not earlier or len(query) >= _MAX_RECOMMEND_QUERY_CHARS:
            break
        addition = f" {earlier}"
        remaining = _MAX_RECOMMEND_QUERY_CHARS - len(query)
        query += addition[:remaining]
    return query


def _fuzzy_in_blob(needle: str, blob: str) -> bool:
    if not needle:
        return True
    if needle in blob:
        return True
    # Token-level fuzzy against words in blob
    words = blob.split()
    for w in words:
        if len(w) < 3:
            continue
        if needle in w or w in needle:
            return True
        if SequenceMatcher(None, needle, w).ratio() >= _FUZZY_RATIO:
            return True
    return False


def passes_ingredient_filters(
    recipe: Recipe,
    include: list[str],
    exclude: list[str],
) -> bool:
    blob = recipe.filter_blob()
    for item in include:
        if not _fuzzy_in_blob(_norm(item), blob):
            return False
    for item in exclude:
        if _fuzzy_in_blob(_norm(item), blob):
            return False
    return True


def merge_excludes(always_exclude: list[str], request_excludes: list[str]) -> list[str]:
    always = always_exclude or []
    merged: list[str] = []
    seen: set[str] = set()
    for item in [*always, *request_excludes]:
        key = _norm(item)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(item.strip())
    return merged


def _passes_time(recipe: Recipe, max_time: int | None) -> bool:
    if max_time is None:
        return True
    if recipe.total_time_minutes is None:
        return True
    return recipe.total_time_minutes <= max_time


def _passes_tags(recipe: Recipe, tags: list[str]) -> bool:
    if not tags:
        return True
    have = {_norm(t) for t in recipe.tags}
    blob = recipe.filter_blob()
    for t in tags:
        n = _norm(t)
        if not n:
            continue
        if n in have or n in blob:
            continue
        return False
    return True


def _build_semantic_query(req: SearchRequest) -> str:
    if req.query and req.query.strip():
        return req.query.strip()
    parts: list[str] = []
    parts.extend(req.include_ingredients)
    if req.cuisine:
        parts.append(req.cuisine)
    if req.difficulty:
        parts.append(req.difficulty)
    parts.extend(req.tags)
    if req.max_time_minutes is not None:
        parts.append(f"{req.max_time_minutes} minute meal")
    return " ".join(parts) if parts else "recipe dinner"


def _reason(recipe: Recipe, score: float, origin: str, rating: int | None = None) -> str:
    bits: list[str] = []
    bits.append(
        {"web": "from web search", "shared": "from the Thyme library"}.get(origin, "from your library")
    )
    if recipe.difficulty:
        bits.append(recipe.difficulty)
    if recipe.total_time_minutes is not None:
        bits.append(f"{recipe.total_time_minutes} min")
    bits.append(f"match {score:.0%}")
    rated = rating_reason(rating)
    if rated:
        bits.append(rated)
    return " · ".join(bits)


def reject_reason(
    recipe: Recipe,
    include: list[str],
    exclude: list[str],
    max_time: int | None,
    include_ids: list[str] | None = None,
    exclude_ids: list[str] | None = None,
    allergies: list[str] | None = None,
    pantry_matches: list[str] | None = None,
    require_pantry_match: bool = False,
    pantry_missing: list[str] | None = None,
    pantry_missing_max: int = 0,
) -> str | None:
    blob = recipe.filter_blob()
    recipe_ingredient_ids = set(recipe.ingredient_ids)
    for ingredient_id in include_ids or []:
        if ingredient_id not in recipe_ingredient_ids:
            return f"missing ingredient {ingredient_id.replace('_', ' ')}"
    for ingredient_id in exclude_ids or []:
        if ingredient_id in recipe_ingredient_ids:
            return f"contains ingredient {ingredient_id.replace('_', ' ')}"
    # Re-check recipe text as well as stored tags so older/imported records
    # with incomplete allergen metadata still respect a hard allergy filter.
    recipe_allergens = set(recipe.allergens) | find_allergens(recipe.filter_blob())
    hit_allergens = set(allergies or []) & recipe_allergens
    if hit_allergens:
        return f"contains allergen {', '.join(sorted(hit_allergens))}"
    if require_pantry_match and not pantry_matches:
        return "does not use an ingredient from your pantry"
    if pantry_missing is not None and len(pantry_missing) > pantry_missing_max:
        return f"missing {len(pantry_missing)} pantry ingredient(s): {', '.join(pantry_missing[:4])}"
    for item in include:
        if not _fuzzy_in_blob(_norm(item), blob):
            return f"missing “{item}”"
    for item in exclude:
        if _fuzzy_in_blob(_norm(item), blob):
            return f"contains “{item}”"
    if max_time is not None and recipe.total_time_minutes is not None:
        if recipe.total_time_minutes > max_time:
            return f"takes {recipe.total_time_minutes} min (max {max_time})"
    return None


def _pantry_missing(recipe: Recipe, req: SearchRequest, pantry_items, pantry_ids) -> list[str] | None:
    """What the pantry lacks for this recipe, when the pantry-only filter is on (else None).
    A recipe with no ingredients to check can't be vouched for, so it counts as missing everything."""
    if not req.pantry_only:
        return None
    coverage = recipe_pantry_coverage(recipe, pantry_items, pantry_ids)
    if not coverage.known:
        return ["its ingredients"] * (req.pantry_missing_max + 1)
    return coverage.missing


MAX_FILTER_NOTES = 12  # individual "rejected" lines shown per search; the rest are counted


def search(
    user_id: str,
    req: SearchRequest,
    *,
    on_progress: ProgressFn = None,
) -> SearchResponse:
    """Library: hard filters → embed + retrieve (among survivors) → similarity ranking.
    Web (opt-in): preview-only; never writes to the library.
    """

    def progress(event: dict[str, Any]) -> None:
        if on_progress:
            on_progress(event)

    store = get_recipe_store()
    user_settings = get_store().get(user_id)
    excludes = merge_excludes(user_settings.always_exclude_ingredients, req.exclude_ingredients)
    allergies = sorted(
        set(user_settings.allergies or [])
        | (set(req.exclude_allergens) & COMMON_ALLERGEN_IDS)
    )
    pantry_items = pantry_store.list_items(user_id)
    pantry_ids = pantry_ingredient_ids(pantry_items)
    if req.pantry_only and not pantry_items:
        # Nothing can be "made from the pantry" yet; say so instead of searching.
        return SearchResponse(results=[], pantry_empty=True)
    semantic_q = _build_semantic_query(req)
    local_results: list[SearchHit] = []
    # Unclamped score + rating adjustment, used only for ordering so a 5-star
    # recipe can't tie with an unrated one at the 1.0 display cap.
    rank_scores: dict[str, float] = {}
    ratings = ratings_for_user(user_id)
    seen: set[str] = set()
    activity: list[dict[str, Any]] = []

    def note(event: dict[str, Any]) -> None:
        activity.append(event)
        progress(event)

    if req.include_library:
        note(
            {
                "stage": "library",
                "message": f"Embedding search over library (query: {semantic_q!r})…",
            }
        )
        n_results = max(
            req.limit * (5 if pantry_items else 3),
            40 if pantry_items else 24,
        )
        if req.pantry_only:
            n_results = max(n_results, PANTRY_ONLY_CANDIDATES)  # a strict filter needs a deeper pool
        # Two indexes, one pipeline: the user's own recipes ("me") and the shared
        # Thyme library ("shared"). Scores are comparable (same model + metric), so
        # hits from both go through identical filters and are ranked together.
        sources: list[tuple[str, str]] = [("me", user_id)]
        if req.include_shared:
            sources.append(("shared", SHARED_USER_ID))
        my_copies: set[str] | None = None  # shared ids the user already copied
        # Hard filters FIRST, in code: allergens, time, ingredients, pantry, tags and
        # "not for me". Only recipes that pass are handed to Chroma, which then ranks
        # them by meaning. Nothing that fails a filter can be retrieved.
        passing: dict[str, dict[str, tuple[Recipe, list[Any], list[Any]]]] = {}
        total_recipes = 0
        kept_recipes = 0
        notes_left = MAX_FILTER_NOTES
        for owner, _index_owner in sources:
            owner_id = user_id if owner == "me" else SHARED_USER_ID
            pool: dict[str, tuple[Recipe, list[Any], list[Any]]] = {}
            for recipe in store.list_for_user(owner_id):
                if owner == "shared":
                    if my_copies is None:
                        my_copies = copied_shared_ids(user_id, store)
                    if recipe.recipe_id in my_copies:
                        continue  # the user's own copy wins; don't show both
                total_recipes += 1
                pantry_matches = pantry_coverage(recipe, pantry_items, pantry_ids)
                pantry_missing = _pantry_missing(recipe, req, pantry_items, pantry_ids)
                why = reject_reason(
                    recipe, req.include_ingredients, excludes, req.max_time_minutes,
                    req.include_ingredient_ids, req.exclude_ingredient_ids, allergies,
                    pantry_matches, req.require_pantry_match, pantry_missing, req.pantry_missing_max,
                )
                if not why and not _passes_tags(recipe, req.tags):
                    why = "tag mismatch"
                if not why and is_excluded(
                    ratings.get(recipe_ref(owner, recipe.recipe_id)), recipe.title, req.query
                ):
                    why = "you marked it not for me"
                if why:
                    if notes_left > 0:
                        notes_left -= 1
                        note(
                            {
                                "stage": "filter",
                                "message": (
                                    f"Skipped “{recipe.title}” — {why}"
                                    if "not for me" in why
                                    else f"Rejected “{recipe.title}” — {why}"
                                ),
                                "rejected": True,
                                "title": recipe.title,
                            }
                        )
                    continue
                kept_recipes += 1
                pool[recipe.recipe_id] = (recipe, pantry_matches, pantry_missing)
            passing[owner] = pool
        note(
            {
                "stage": "filter",
                "message": f"Hard filters kept {kept_recipes} of {total_recipes} recipes before searching",
                "found": kept_recipes,
            }
        )
        candidates: list[tuple[str, dict[str, Any]]] = []
        for owner, index_owner in sources:
            pool = passing.get(owner) or {}
            if not pool:
                continue
            for hit in search_recipes(
                index_owner,
                query=semantic_q,
                n_results=n_results,
                difficulty=req.difficulty,
                cuisine=req.cuisine,
                recipe_ids=list(pool),
            ):
                candidates.append((owner, hit))
        for owner, hit in candidates:
            kept = passing.get(owner, {}).get(hit["recipe_id"])
            if kept is None:
                continue  # did not pass the hard filters
            recipe, pantry_matches, pantry_missing = kept
            ref = recipe_ref(owner, recipe.recipe_id)
            rating = ratings.get(ref)
            seen.add(recipe.recipe_id)
            base = float(hit["score"]) + min(0.10, 0.025 * len(pantry_matches))
            rank_scores[ref] = base + rating_adjustment(rating)
            score = min(1.0, max(0.0, rank_scores[ref]))
            local_results.append(
                SearchHit(
                    recipe=recipe,
                    score=score,
                    reason=_reason(recipe, score, "shared" if owner == "shared" else "local", rating),
                    origin="local",
                    recipe_owner=owner,
                    pantry_matches=pantry_matches,
                    pantry_missing=pantry_missing,
                )
            )
        local_results = sorted(
            local_results,
            key=lambda h: rank_scores.get(recipe_ref(h.recipe_owner, h.recipe.recipe_id), h.score),
            reverse=True,
        )[: req.limit]
        note(
            {
                "stage": "library",
                "message": f"Library matches: {len(local_results)}",
                "found": len(local_results),
            }
        )

    web_queried = False
    web_query: str | None = None
    web_previews = 0
    web_results: list[SearchHit] = []

    if req.include_web:
        web_query = build_web_query(
            query=req.query,
            include_ingredients=req.include_ingredients,
            exclude_ingredients=excludes,
            max_time_minutes=req.max_time_minutes,
            difficulty=req.difficulty,
            cuisine=req.cuisine,
        )
        note(
            {
                "stage": "web",
                "message": f"Tavily search: {web_query}",
                "web_query": web_query,
            }
        )
        try:
            snippets = tavily_search(
                web_query,
                max_results=max(req.limit, 6),
                api_key=user_settings.tavily_api_key,
            )
        except ValueError as exc:
            note(
                {
                    "stage": "web",
                    "message": str(exc),
                    "rejected": True,
                }
            )
            raise
        web_queried = True
        note(
            {
                "stage": "web",
                "message": f"Tavily returned {len(snippets)} hit(s)",
                "hits": [
                    {"title": s.get("title"), "url": s.get("url")} for s in snippets
                ],
            }
        )
        if snippets:
            extracted_pages = tavily_extract_recipe_pages(
                [snippet.get("url", "") for snippet in snippets[:6]],
                api_key=user_settings.tavily_api_key,
            )
            for snippet in snippets:
                extracted = extracted_pages.get(snippet.get("url", ""), "").strip()
                if extracted:
                    search_context = (snippet.get("content") or "").strip()
                    snippet["content"] = (
                        "Targeted recipe page extraction:\n"
                        + extracted[:8000]
                        + ("\n\nSearch result context:\n" + search_context[:1500] if search_context else "")
                    )
            note(
                {
                    "stage": "web",
                    "message": f"Extracted full recipe-card content from {len(extracted_pages)} page(s)",
                    "extracted": len(extracted_pages),
                }
            )
            # Build in-memory Recipe objects only — never persist here.
            candidates = recipes_from_web_snippets(
                user_id, snippets, on_progress=progress
            )
            for recipe in candidates:
                pantry_matches = pantry_coverage(recipe, pantry_items, pantry_ids)
                pantry_missing = _pantry_missing(recipe, req, pantry_items, pantry_ids)
                why = reject_reason(
                    recipe, req.include_ingredients, excludes, req.max_time_minutes,
                    req.include_ingredient_ids, req.exclude_ingredient_ids, allergies,
                    pantry_matches, req.require_pantry_match, pantry_missing, req.pantry_missing_max,
                )
                if why or not _passes_tags(recipe, req.tags):
                    note(
                        {
                            "stage": "filter",
                            "message": f"Rejected web “{recipe.title}” — {why or 'tag mismatch'}",
                            "rejected": True,
                            "title": recipe.title,
                        }
                    )
                    continue
                if recipe.recipe_id in seen:
                    continue
                score = max(0.4, 0.92 - len(web_results) * 0.07)
                score = min(1.0, score + min(0.10, 0.025 * len(pantry_matches)))
                seen.add(recipe.recipe_id)
                web_results.append(
                    SearchHit(
                        recipe=recipe,
                        score=score,
                        reason=_reason(recipe, score, "web"),
                        origin="web",
                        pantry_matches=pantry_matches,
                        pantry_missing=pantry_missing,
                    )
                )
            web_previews = len(web_results)
            note(
                {
                    "stage": "web",
                    "message": (
                        f"{web_previews} preview(s) only — "
                        "NOT saved to library until you click Add"
                    ),
                    "found": web_previews,
                    "saved": 0,
                }
            )

    if req.include_web and not req.include_library:
        merged = web_results[: req.limit]
    elif req.include_library and not req.include_web:
        merged = local_results[: req.limit]
    else:
        # Keep web previews visible when both sources are enabled. Library scores
        # can otherwise occupy every slot, making a successful web search look like
        # the toggle did nothing.
        web_slots = min(len(web_results), max(1, req.limit // 2)) if req.limit > 0 else 0
        local_slots = min(len(local_results), req.limit - web_slots)
        selected = local_results[:local_slots] + web_results[:web_slots]
        if len(selected) < req.limit:
            selected_refs = {
                recipe_ref(hit.recipe_owner, hit.recipe.recipe_id) for hit in selected
            }
            remaining = [
                hit for hit in local_results[local_slots:] + web_results[web_slots:]
                if recipe_ref(hit.recipe_owner, hit.recipe.recipe_id) not in selected_refs
            ]
            selected.extend(remaining[: req.limit - len(selected)])
        merged = sorted(selected, key=lambda h: h.score, reverse=True)

    return SearchResponse(
        results=merged,
        web_queried=web_queried,
        web_query=web_query,
        web_imported=0,
        web_previews=web_previews,
        activity=activity,
    )


def reindex_recipe(user_id: str, recipe_id: str) -> bool:
    recipe = get_recipe(user_id, recipe_id)
    if not recipe:
        return False
    index_recipe(user_id, recipe)
    return True


def _response_text(result: Any) -> str:
    content = getattr(result, "content", result)
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
        ).strip()
    return str(content).strip()


def _chat_context(hits: list[SearchHit]) -> str:
    sections = []
    for index, hit in enumerate(hits, start=1):
        recipe = hit.recipe
        page_label = ""
        if recipe.source_page_start is not None:
            page_label = (
                f"pp. {recipe.source_page_start}–{recipe.source_page_end}"
                if recipe.source_page_end and recipe.source_page_end != recipe.source_page_start
                else f"p. {recipe.source_page_start}"
            )
        source_parts = []
        if recipe.source_doc:
            source_parts.append(f"uploaded file: {recipe.source_doc}" + (f", {page_label}" if page_label else ""))
        if recipe.source_url:
            source_parts.append(f"original URL: {recipe.source_url}")
        pantry_note = (
            f"Pantry ingredients used: {', '.join(hit.pantry_matches)}"
            if hit.pantry_matches
            else ""
        )
        sections.append(
            "\n".join(
                line
                for line in (
                    f"[{index}]",
                    f"Recipe: {recipe.title}",
                    "Citation details: " + ("; ".join(source_parts) if source_parts else "no source metadata recorded"),
                    pantry_note,
                    f"Cuisine: {recipe.cuisine or 'unspecified'}",
                    f"Total time: {recipe.total_time_minutes or 'unspecified'} minutes",
                    f"Servings: {recipe.servings or 'unspecified'}",
                    f"Full recipe:\n{recipe.raw_text}",
                )
                if line
            )
        )
    return "\n\n---\n\n".join(sections)


# Below this, refuse rather than answer off a weak match. Calibrated against
# this library's own score distribution (rag/index.py's score = 1 - cosine
# distance, same metric lab2 used): 8 answerable test queries scored
# 0.46-0.71, 8 off-topic ones ("capital of France", "how to file taxes", ...)
# scored 0.11-0.25 — 0.35 sits in the gap with margin on both sides. Re-check
# this number if the embedding model or scoring changes.
_CHAT_CONFIDENCE_THRESHOLD = 0.35


def answer_chat(user_id: str, message: str, *, limit: int = 4) -> ChatResponse:
    """Grounded Q&A: retrieve from the user's library, then let the LLM answer
    using only that retrieved text — never inventing recipes."""
    search_response = search(
        user_id,
        SearchRequest(query=message, include_library=True, include_web=False, limit=limit),
    )
    matches = search_response.results
    if not matches or matches[0].score < _CHAT_CONFIDENCE_THRESHOLD:
        return ChatResponse(
            answer=(
                "I couldn't find anything in your library that matches that. "
                "Try naming an ingredient, cuisine, or time limit — or upload some recipes first."
            ),
            matches=[],
        )

    settings = get_store().get(user_id)
    model = build_chat_model(
        settings.provider,
        openai_api_key=settings.openai_api_key,
        anthropic_api_key=settings.anthropic_api_key,
        ollama_model=settings.ollama_model,
    )
    result = model.invoke(
        [
            SystemMessage(
                content=(
                    "You are Thyme, a helpful recipe assistant. Answer using only the "
                    "recipe context provided below. Recommend the best matches for the "
                    "user's request. Do not invent ingredients, steps, or times that "
                    "aren't in the context. If the context doesn't support the request, "
                    "say so and offer the closest option. Keep the answer concise, "
                    "name the recipes you used, and cite them with the matching [N] "
                    "marker. Never invent a source URL, filename, or page number."
                )
            ),
            HumanMessage(
                content=(
                    f"User request:\n{message}\n\n"
                    f"Retrieved recipe context:\n{_chat_context(matches)}"
                )
            ),
        ]
    )
    return ChatResponse(answer=_response_text(result), matches=matches)


def _find_pantry_updates(user_id: str, message: str, history: list[Any] | None = None) -> list[dict]:
    """Use clear inventory statements in Find chat to maintain the user's pantry."""
    if not re.search(
        r"\b(?:i have|i've got|i got|we have|we've got|we got|i bought|we bought|picked up|ran out|used up|out of|no longer have|got some)\b",
        message,
        re.I,
    ):
        return []
    settings = get_store().get(user_id)
    model = build_chat_model(
        settings.provider,
        openai_api_key=settings.openai_api_key,
        anthropic_api_key=settings.anthropic_api_key,
        ollama_model=settings.ollama_model,
    )
    response = model.invoke([
        SystemMessage(content=(
            "Extract only explicit changes to the user's actual food inventory. "
            "Return exactly a JSON object with a changes array. Each change has operation "
            "add or remove, name, and optional quantity and category. Add foods the user "
            "says they have or bought; remove foods they say they used up or no longer have. "
            "Do not include foods they merely request for a recipe, want to buy, or mention "
            "as a possibility. If unclear, return an empty array."
        )),
        HumanMessage(content=(
            f"Current pantry: {json.dumps(pantry_store.list_items(user_id), ensure_ascii=False)}\n"
            f"Recent conversation: {json.dumps([item.model_dump() if hasattr(item, 'model_dump') else item for item in (history or [])], ensure_ascii=False)}\n"
            f"User message: {message}\nReturn JSON only."
        )),
    ])
    content = response.content
    if isinstance(content, list):
        content = "".join(block.get("text", "") if isinstance(block, dict) else str(block) for block in content)
    raw = str(content).strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
    try:
        changes = json.loads(raw).get("changes", [])
    except (json.JSONDecodeError, AttributeError):
        return []
    if not isinstance(changes, list):
        return []
    return pantry_store.apply_chat_changes(user_id, [item for item in changes if isinstance(item, dict)])


def recommend(user_id: str, message: str, filters: SearchRequest, *, limit: int = 4, history: list[Any] | None = None) -> RecommendResponse:
    """Infer filters, hard-filter recipes, retrieve/rank with Chroma, then answer."""
    history = history or []
    implied = _infer_implied_filters(user_id, message, history)
    filters = _merge_implied_filters(filters, implied)
    pantry_updates = _find_pantry_updates(user_id, message, history)
    pantry_items = pantry_store.list_items(user_id)
    earlier_turns = [
        f"{item.role if hasattr(item, 'role') else item.get('role', 'user')}: {item.content if hasattr(item, 'content') else item.get('content', '')}"
        for item in history[-8:]
    ]
    filters.query = _recommend_search_query(message, history)
    filters.limit = max(1, min(limit, 8))
    response = search(user_id, filters)
    matches = response.results[: filters.limit]
    if not matches:
        answer = "I couldn't find a match in the selected sources. Try broadening your request or changing the filters."
        if response.pantry_empty:
            answer = "Your pantry is empty, so there's nothing to match yet. Add what you have on the Pantry page, then try again."
        elif filters.include_web and response.web_queried:
            answer = (
                f'I searched the web for “{response.web_query or message}” but could not find a usable recipe preview. '
                "Try different wording or loosen the filters."
            )
        elif filters.pantry_only:
            allowed = filters.pantry_missing_max
            answer = (
                "Nothing in your library or the Thyme library can be made from your pantry "
                + ("with everything on hand" if allowed == 0 else f"missing at most {allowed} item{'s' if allowed != 1 else ''}")
                + ". Try allowing more missing items, or add more to your pantry."
            )
        return RecommendResponse(
            answer=answer,
            matches=[],
            web_queried=response.web_queried,
            web_query=response.web_query,
            activity=response.activity,
            pantry_updates=pantry_updates,
            pantry_empty=response.pantry_empty,
        )
    settings = get_store().get(user_id)
    model = build_chat_model(
        settings.provider,
        openai_api_key=settings.openai_api_key,
        anthropic_api_key=settings.anthropic_api_key,
        ollama_model=settings.ollama_model,
    )
    result = model.invoke([
        SystemMessage(content=(
            "You are Thyme, a concise recipe assistant. Recommend the single best recipe from the supplied candidates, explaining why it fits. "
            "Use only the supplied recipe data; never invent ingredients, times, or steps. If none fit perfectly, say what tradeoff the best option makes. "
                "When relevant, favor recipes that use ingredients in the user's pantry, but treat pantry items as helpful context rather than requirements. "
                "Cite every recipe recommendation with its matching [N] marker. Use only the exact citation details supplied for that source; never invent a filename, page, or URL."
        )),
        HumanMessage(content=f"Recent conversation:\n{json.dumps(earlier_turns, ensure_ascii=False)}\n\nCurrent user request: {message}\nCurrent pantry: {json.dumps(pantry_items, ensure_ascii=False)}\n\nFiltered recipe candidates:\n{_chat_context(matches)}"),
    ])
    return RecommendResponse(
        answer=_response_text(result), matches=matches,
        web_queried=response.web_queried, web_query=response.web_query,
        activity=response.activity,
        pantry_updates=pantry_updates,
    )
