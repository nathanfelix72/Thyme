"""Filter + embedding similarity search over library; optional web previews."""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any, Callable

from langchain_core.messages import HumanMessage, SystemMessage

from app.modules.rag.index import index_recipe, search_recipes
from app.modules.rag.schemas import ChatResponse, RecommendResponse, SearchHit, SearchRequest, SearchResponse
from app.modules.rag.web_search import build_web_query, tavily_search
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.service import (
    get_recipe,
    recipes_from_web_snippets,
)
from app.modules.recipes.store import get_recipe_store
from app.modules.settings.store import get_store
from app.modules.shared.llm import build_chat_model

ProgressFn = Callable[[dict[str, Any]], None] | None

_FUZZY_RATIO = 0.78


def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum() or ch.isspace()).strip()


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


def _passes_ingredient_filters(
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


def _merge_excludes(user_id: str, request_excludes: list[str]) -> list[str]:
    always = get_store().get(user_id).always_exclude_ingredients or []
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


def _build_semantic_query(req: SearchRequest, pantry_ids: list[str]) -> str:
    pantry_hint = ""
    if pantry_ids:
        pantry_hint = "Pantry ingredients: " + ", ".join(
            item.replace("_", " ") for item in pantry_ids
        )
    if req.query and req.query.strip():
        return ". ".join(part for part in (req.query.strip(), pantry_hint) if part)
    parts: list[str] = []
    parts.extend(req.include_ingredients)
    parts.extend(item.replace("_", " ") for item in pantry_ids)
    if req.cuisine:
        parts.append(req.cuisine)
    if req.difficulty:
        parts.append(req.difficulty)
    parts.extend(req.tags)
    if req.max_time_minutes is not None:
        parts.append(f"{req.max_time_minutes} minute meal")
    return " ".join(parts) if parts else "recipe dinner"


def _reason(recipe: Recipe, score: float, origin: str) -> str:
    bits: list[str] = []
    bits.append("from web search" if origin == "web" else "from your library")
    if recipe.difficulty:
        bits.append(recipe.difficulty)
    if recipe.total_time_minutes is not None:
        bits.append(f"{recipe.total_time_minutes} min")
    bits.append(f"match {score:.0%}")
    return " · ".join(bits)


def _reject_reason(
    recipe: Recipe,
    include: list[str],
    exclude: list[str],
    max_time: int | None,
    include_ids: list[str] | None = None,
    exclude_ids: list[str] | None = None,
    pantry_ids: list[str] | None = None,
    require_pantry_match: bool = False,
) -> str | None:
    blob = recipe.filter_blob()
    recipe_ingredient_ids = set(recipe.ingredient_ids)
    for ingredient_id in include_ids or []:
        if ingredient_id not in recipe_ingredient_ids:
            return f"missing ingredient {ingredient_id.replace('_', ' ')}"
    for ingredient_id in exclude_ids or []:
        if ingredient_id in recipe_ingredient_ids:
            return f"contains ingredient {ingredient_id.replace('_', ' ')}"
    if (
        require_pantry_match
        and pantry_ids
        and not recipe_ingredient_ids.intersection(pantry_ids)
    ):
        return "does not use an ingredient from your pantry"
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


def search(
    user_id: str,
    req: SearchRequest,
    *,
    on_progress: ProgressFn = None,
) -> SearchResponse:
    """Library: embed retrieve → hard filters → similarity ranking.
    Web (opt-in): preview-only; never writes to the library.
    """

    def progress(event: dict[str, Any]) -> None:
        if on_progress:
            on_progress(event)

    store = get_recipe_store()
    excludes = _merge_excludes(user_id, req.exclude_ingredients)
    saved_pantry = get_store().get(user_id).pantry_ingredient_ids or []
    pantry_ids = (
        req.pantry_ingredient_ids
        if req.pantry_ingredient_ids is not None
        else saved_pantry
    )
    pantry_ids = list(
        dict.fromkeys(item.strip() for item in pantry_ids if item and item.strip())
    )[:100]
    semantic_q = _build_semantic_query(req, pantry_ids)
    local_results: list[SearchHit] = []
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
        hits = search_recipes(
            user_id,
            query=semantic_q,
            n_results=max(req.limit * 3, 24),
            difficulty=req.difficulty,
            cuisine=req.cuisine,
        )
        for hit in hits:
            recipe = store.get(user_id, hit["recipe_id"])
            if not recipe:
                continue
            why = _reject_reason(
                recipe, req.include_ingredients, excludes, req.max_time_minutes,
                req.include_ingredient_ids, req.exclude_ingredient_ids,
                pantry_ids, req.require_pantry_match,
            )
            if why or not _passes_tags(recipe, req.tags):
                note(
                    {
                        "stage": "filter",
                        "message": f"Rejected “{recipe.title}” — {why or 'tag mismatch'}",
                        "rejected": True,
                        "title": recipe.title,
                    }
                )
                continue
            seen.add(recipe.recipe_id)
            recipe_ingredient_ids = set(recipe.ingredient_ids)
            pantry_matches = [
                item for item in pantry_ids if item in recipe_ingredient_ids
            ]
            score = min(
                1.0,
                float(hit["score"]) + min(0.08, 0.025 * len(pantry_matches)),
            )
            local_results.append(
                SearchHit(
                    recipe=recipe,
                    score=score,
                    reason=_reason(recipe, score, "local"),
                    origin="local",
                    pantry_matches=pantry_matches,
                )
            )
        local_results = sorted(
            local_results, key=lambda h: h.score, reverse=True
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
            include_ingredients=[
                *req.include_ingredients,
                *(item.replace("_", " ") for item in pantry_ids),
            ],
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
        user_settings = get_store().get(user_id)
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
            # Build in-memory Recipe objects only — never persist here.
            candidates = recipes_from_web_snippets(
                user_id, snippets, on_progress=progress
            )
            for recipe in candidates:
                why = _reject_reason(
                    recipe, req.include_ingredients, excludes, req.max_time_minutes,
                    req.include_ingredient_ids, req.exclude_ingredient_ids,
                    pantry_ids, req.require_pantry_match,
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
                recipe_ingredient_ids = set(recipe.ingredient_ids)
                pantry_matches = [
                    item for item in pantry_ids if item in recipe_ingredient_ids
                ]
                score = min(
                    1.0, score + min(0.08, 0.025 * len(pantry_matches))
                )
                seen.add(recipe.recipe_id)
                web_results.append(
                    SearchHit(
                        recipe=recipe,
                        score=score,
                        reason=_reason(recipe, score, "web"),
                        origin="web",
                        pantry_matches=pantry_matches,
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
        merged = sorted(
            local_results + web_results,
            key=lambda h: h.score,
            reverse=True,
        )[: req.limit]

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
    for hit in hits:
        recipe = hit.recipe
        sections.append(
            "\n".join(
                (
                    f"Recipe: {recipe.title}",
                    f"Cuisine: {recipe.cuisine or 'unspecified'}",
                    f"Total time: {recipe.total_time_minutes or 'unspecified'} minutes",
                    f"Servings: {recipe.servings or 'unspecified'}",
                    f"Full recipe:\n{recipe.raw_text}",
                )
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
                    "say so and offer the closest option. Keep the answer concise and "
                    "name the recipes you used."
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


def recommend(user_id: str, message: str, filters: SearchRequest, *, limit: int = 4) -> RecommendResponse:
    """Apply deterministic filters/ranking first, then ask the LLM to choose from a small result set."""
    filters.query = message
    filters.limit = max(1, min(limit, 8))
    response = search(user_id, filters)
    matches = response.results[: filters.limit]
    if not matches:
        return RecommendResponse(
            answer="I couldn't find a match in the selected sources. Try broadening your request or changing the filters.",
            matches=[],
            web_queried=response.web_queried,
            web_query=response.web_query,
            activity=response.activity,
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
            "Use only the supplied recipe data; never invent ingredients, times, or steps. If none fit perfectly, say what tradeoff the best option makes."
        )),
        HumanMessage(content=f"User request: {message}\n\nFiltered recipe candidates:\n{_chat_context(matches)}"),
    ])
    return RecommendResponse(
        answer=_response_text(result), matches=matches,
        web_queried=response.web_queried, web_query=response.web_query,
        activity=response.activity,
    )
