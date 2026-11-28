"""Plain-code find pipeline: PARSE -> FILTER -> SCORE+CAP -> PICK.

Only PICK calls an LLM. Everything before it is deterministic and auditable,
so the model only ever ranks/explains candidates that already passed a hard,
code-enforced filter — and any recipe_id it returns that isn't in that
candidate set is dropped rather than trusted.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.modules.recipes.catalog import CatalogRecipe, load_catalog
from app.modules.recipes.ingredients import load_ingredient_table, resolve_ingredient_id
from app.modules.recipes.matcher import build_patterns, match_ingredient_line
from app.modules.shared.llm import build_chat_model

DATA_DIR = Path(__file__).resolve().parent.parent / "recipes" / "data"
MEAL_TYPES_PATH = DATA_DIR / "meal_types.json"
CUISINES_PATH = DATA_DIR / "cuisines.json"

# Common words that mean a category but aren't literally its name.
CATEGORY_SYNONYMS = {"chicken": "poultry"}

TIME_PATTERN = re.compile(r"(?:under|less than|within)\s+(\d+)\s*(?:minutes?|mins?)\b", re.IGNORECASE)
EXCLUDE_PATTERN = re.compile(r"\b(?:no|without|except)\s+([a-z][a-z ,]*)", re.IGNORECASE)


@dataclass
class RecipeQuery:
    raw_text: str
    include_ids: list[str] = field(default_factory=list)
    include_categories: list[str] = field(default_factory=list)
    exclude_ids: list[str] = field(default_factory=list)
    exclude_categories: list[str] = field(default_factory=list)
    exclude_allergens: list[str] = field(default_factory=list)
    max_time_minutes: int | None = None
    meal_types: list[str] = field(default_factory=list)
    cuisines: list[str] = field(default_factory=list)


def _load_vocab(path: Path) -> dict[str, dict]:
    entries = json.loads(path.read_text(encoding="utf-8"))
    return {entry["id"]: entry for entry in entries}


def _category_names(table: dict[str, dict]) -> set[str]:
    return {entry["category"] for entry in table.values() if entry.get("category")}


def _allergen_names(table: dict[str, dict]) -> set[str]:
    allergens: set[str] = set()
    for entry in table.values():
        allergens.update(entry.get("allergens", []))
    return allergens


def _find_ingredient_ids(text: str, patterns: list[tuple]) -> set[str]:
    return {ingredient_id for pattern, ingredient_id, _ in patterns if pattern.search(text)}


def _find_category_matches(text: str, category_names: set[str]) -> set[str]:
    found = {name for name in category_names if re.search(rf"\b{re.escape(name.replace('_', ' '))}\b", text, re.IGNORECASE)}
    for word, category in CATEGORY_SYNONYMS.items():
        if re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE):
            found.add(category)
    return found


def _find_plain_words(text: str, names: set[str]) -> set[str]:
    return {name for name in names if re.search(rf"\b{re.escape(name.replace('_', ' '))}\b", text, re.IGNORECASE)}


def parse_query(text: str) -> RecipeQuery:
    """Everything the find pipeline needs, read out of the text with no LLM."""
    table = load_ingredient_table()
    ingredient_patterns = build_patterns(table)
    meal_type_table = _load_vocab(MEAL_TYPES_PATH)
    cuisine_table = _load_vocab(CUISINES_PATH)
    meal_type_patterns = build_patterns(meal_type_table)
    cuisine_patterns = build_patterns(cuisine_table)
    category_names = _category_names(table)
    allergen_names = _allergen_names(table)

    query = RecipeQuery(raw_text=text)

    time_match = TIME_PATTERN.search(text)
    if time_match:
        query.max_time_minutes = int(time_match.group(1))

    exclude_match = EXCLUDE_PATTERN.search(text)
    include_text = text
    if exclude_match:
        exclude_text = exclude_match.group(1)
        include_text = text[: exclude_match.start()] + text[exclude_match.end() :]

        query.exclude_ids = sorted(_find_ingredient_ids(exclude_text, ingredient_patterns))
        query.exclude_categories = sorted(_find_category_matches(exclude_text, category_names) - set(query.exclude_ids))
        query.exclude_allergens = sorted(_find_plain_words(exclude_text, allergen_names))

    query.include_ids = sorted(_find_ingredient_ids(include_text, ingredient_patterns))
    query.include_categories = sorted(_find_category_matches(include_text, category_names))
    query.meal_types = sorted(_find_ingredient_ids(include_text, meal_type_patterns))
    query.cuisines = sorted(_find_ingredient_ids(include_text, cuisine_patterns))

    return query


def filter_recipes(catalog: list[CatalogRecipe], query: RecipeQuery) -> tuple[list[CatalogRecipe], dict[str, int]]:
    """Code-only filter. Returns (kept, stats) — stats surfaces the recipes
    the filter had to drop for reasons other than "doesn't match", since a
    silent drop would be indistinguishable from "this recipe is fine"."""
    meal_type_table = _load_vocab(MEAL_TYPES_PATH)
    cuisine_table = _load_vocab(CUISINES_PATH)

    kept: list[CatalogRecipe] = []
    unknown_time_count = 0
    unverified_allergen_count = 0

    for recipe in catalog:
        if query.max_time_minutes is not None:
            if recipe.total_time_minutes is None:
                unknown_time_count += 1
                continue
            if recipe.total_time_minutes > query.max_time_minutes:
                continue

        if query.exclude_allergens and recipe.unverified_line_count > 0:
            # Can't prove this recipe is free of the excluded allergen, so it
            # is never presented as safe — but it's reported, not just dropped.
            unverified_allergen_count += 1
            continue

        if any(a in recipe.allergens for a in query.exclude_allergens):
            continue
        if any(i in recipe.ingredient_ids for i in query.exclude_ids):
            continue
        if any(c in recipe.categories for c in query.exclude_categories):
            continue

        if not all(i in recipe.ingredient_ids for i in query.include_ids):
            continue
        if not all(c in recipe.categories for c in query.include_categories):
            continue

        if query.meal_types:
            recipe_meal_ids = {resolve_ingredient_id(m, meal_type_table) for m in recipe.meal_types}
            if not recipe_meal_ids & set(query.meal_types):
                continue

        if query.cuisines:
            recipe_cuisine_ids = {resolve_ingredient_id(c.strip(), cuisine_table) for c in (recipe.cuisine or "").split(";")}
            if not recipe_cuisine_ids & set(query.cuisines):
                continue

        kept.append(recipe)

    stats = {
        "unknown_time_count": unknown_time_count,
        "unverified_allergen_count": unverified_allergen_count,
    }
    return kept, stats


def score_and_cap(recipes: list[CatalogRecipe], query: RecipeQuery, cap: int = 12) -> list[CatalogRecipe]:
    """Rank by requested terms matched, then fewer unmatched lines, then time
    fit; keep the top `cap`. Every survivor of filter_recipes already matched
    all required terms, so the first key is a constant tiebreak-free sort —
    unmatched-line-count and time fit do the actual ranking work."""
    matched_count = len(query.include_ids) + len(query.include_categories) + len(query.meal_types) + len(query.cuisines)

    def sort_key(recipe: CatalogRecipe) -> tuple[int, int, float]:
        if recipe.total_time_minutes is None:
            time_fit = 10_000.0
        elif query.max_time_minutes is not None:
            time_fit = abs(recipe.total_time_minutes - query.max_time_minutes)
        else:
            time_fit = recipe.total_time_minutes
        return (-matched_count, recipe.unverified_line_count, time_fit)

    return sorted(recipes, key=sort_key)[:cap]


class Pick(BaseModel):
    recipe_id: str
    reason: str


class PickResponse(BaseModel):
    picks: list[Pick] = Field(default_factory=list)
    none_fit: bool = False


def _candidate_summary(recipe: CatalogRecipe) -> str:
    flags = []
    if recipe.unverified_line_count:
        flags.append(f"{recipe.unverified_line_count} unverified ingredient line(s)")
    flag_text = f" | flags: {', '.join(flags)}" if flags else ""
    return (
        f"- id={recipe.id} | {recipe.title} | {recipe.total_time_minutes or '?'} min | "
        f"serves {recipe.servings or '?'} | meal_type={','.join(recipe.meal_types) or '?'} | "
        f"ingredients={','.join(recipe.ingredient_ids) or '?'}{flag_text}"
    )


def pick_top(
    query: RecipeQuery,
    candidates: list[CatalogRecipe],
    provider: str = "ollama",
    **llm_kwargs: Any,
) -> tuple[list[Pick], str]:
    """The only LLM call in the pipeline. Returns (picks, path) where path is
    "llm" or "fallback" (no candidates, or the call failed)."""
    if not candidates:
        return [], "fallback"

    prompt = (
        f"User request: {query.raw_text}\n\nCandidates:\n"
        + "\n".join(_candidate_summary(r) for r in candidates)
        + "\n\nPick up to 3 candidates that best fit the request. For each, give "
        "its exact id and a one-line reason. If none genuinely fit, return no picks."
    )

    try:
        llm = build_chat_model(provider, **llm_kwargs)
        structured = llm.with_structured_output(PickResponse)
        result: PickResponse = structured.invoke(prompt)
    except Exception:
        return [], "fallback"

    candidate_ids = {recipe.id for recipe in candidates}
    picks = [pick for pick in result.picks if pick.recipe_id in candidate_ids][:3]
    return picks, "llm"


@dataclass
class FindResult:
    query: RecipeQuery
    total: int
    after_filter: int
    after_cap: int
    candidates: list[CatalogRecipe]
    picks: list[Pick]
    pick_path: str
    filter_stats: dict[str, int]
    timings_seconds: dict[str, float]
    provider: str
    model: str | None


def run_find(text: str, provider: str = "ollama", model: str | None = None, **llm_kwargs: Any) -> FindResult:
    timings: dict[str, float] = {}

    start = time.perf_counter()
    query = parse_query(text)
    timings["parse"] = time.perf_counter() - start

    start = time.perf_counter()
    catalog = load_catalog()
    filtered, filter_stats = filter_recipes(catalog, query)
    timings["filter"] = time.perf_counter() - start

    start = time.perf_counter()
    capped = score_and_cap(filtered, query)
    timings["score_and_cap"] = time.perf_counter() - start

    start = time.perf_counter()
    picks, pick_path = pick_top(query, capped, provider=provider, **({"ollama_model": model} if model else {}))
    timings["pick"] = time.perf_counter() - start

    return FindResult(
        query=query,
        total=len(catalog),
        after_filter=len(filtered),
        after_cap=len(capped),
        candidates=capped,
        picks=picks,
        pick_path=pick_path,
        filter_stats=filter_stats,
        timings_seconds={k: round(v, 3) for k, v in timings.items()},
        provider=provider,
        model=model,
    )
