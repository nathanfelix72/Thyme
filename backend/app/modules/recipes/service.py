"""Recipe ingest: extract → segment verbatim → metadata columns → persist → index."""

from __future__ import annotations

import uuid
import re
from datetime import datetime, timezone
from typing import Any, Callable

from app.modules.recipes import prep_style
from app.modules.recipes.extract import DocLine, extract_lines
from app.modules.recipes.ids import SHARED_USER_ID, is_shared_id
from app.modules.recipes.normalize import (
    normalize_document,
    recipes_from_web_snippets as normalize_web,
)
from app.modules.recipes.schemas import (
    Ingredient,
    Recipe,
    RecipeMetadata,
    RecipeSegment,
    RecipeSource,
    RecipeSummary,
)
from app.modules.recipes.store import RecipeStore, get_recipe_store
from app.modules.recipes.structured import StructuredRecipe, build_recipe

ProgressFn = Callable[[dict[str, Any]], None] | None
_SOURCE_URL_RE = re.compile(r"https?://[^\s<>\]\[(){}]+", re.IGNORECASE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _require_ingredient_refs(recipes: list[Recipe], *, allow_unresolved: bool = False) -> None:
    """Every ingredient id must exist. allow_unresolved lets lines with NO id through
    (they are flagged in needs_check and fixed later by resolve-gaps); an id that is set
    but unknown is still refused."""
    from app.modules.ingredients.service import get_ingredient

    for recipe in recipes:
        for ingredient in recipe.ingredients:
            if allow_unresolved and not ingredient.ingredient_id:
                continue
            if not ingredient.ingredient_id or not get_ingredient(ingredient.ingredient_id):
                raise ValueError(
                    f"Ingredient '{ingredient.name}' must exist in the ingredient database before saving."
                )
            for alternative in ingredient.alternatives:
                if allow_unresolved and not alternative.ingredient_id:
                    continue
                if not alternative.ingredient_id or not get_ingredient(alternative.ingredient_id):
                    raise ValueError(
                        f"Alternative '{alternative.name}' must exist in the ingredient database before saving."
                    )


def _source_url_from_text(text: str) -> str | None:
    """Find a printed original source URL in an uploaded document segment."""
    match = _SOURCE_URL_RE.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,;:")


def _backfill_segment_pages(segment: RecipeSegment, lines: list[Any]) -> None:
    """Recover page ranges when a fallback segmenter did not retain line spans."""
    if segment.source_page_start is not None:
        return
    full_text = "\n".join(line.text for line in lines)
    excerpt = segment.raw_text.strip()
    start = full_text.find(excerpt) if excerpt else -1
    if start < 0:
        title = segment.title.strip().casefold()
        start = next(
            (full_text.find(line.text) for line in lines if title and title in line.text.casefold()),
            -1,
        )
    if start < 0:
        return
    end = start + (len(excerpt) if excerpt else len(segment.title))
    offsets: list[tuple[int, int, int | None]] = []
    cursor = 0
    for line in lines:
        line_end = cursor + len(line.text)
        offsets.append((cursor, line_end, line.page_number))
        cursor = line_end + 1
    pages = [page for left, right, page in offsets if page is not None and left <= end and right >= start]
    if pages:
        segment.source_page_start = min(pages)
        segment.source_page_end = max(pages)


def _from_segment(
    user_id: str,
    segment: RecipeSegment,
    meta: RecipeMetadata,
    *,
    source: RecipeSource,
    source_doc: str | None = None,
    source_url: str | None = None,
    image_url: str | None = None,
) -> Recipe:
    stamp = _now()
    # Busy-day planning info: the AI's suggestion (already validated) merged with the deterministic rules.
    prep = prep_style.merge_ai(
        prep_style.derive(
            title=segment.title, tags=meta.tags, dish_type=meta.dish_type,
            text="\n".join(meta.steps) or segment.raw_text, total_minutes=meta.total_time_minutes,
        ),
        meta.prep_styles, meta.hands_on_minutes, meta.total_time_minutes,
    )
    return Recipe(
        user_id=user_id,
        recipe_id=str(uuid.uuid4()),
        prep_styles=prep.prep_styles,
        hands_on_minutes=prep.hands_on_minutes,
        yield_text=meta.yield_text,
        source=source,
        title=segment.title.strip() or "Untitled recipe",
        raw_text=segment.raw_text.strip(),
        difficulty=meta.difficulty,
        total_time_minutes=meta.total_time_minutes,
        servings=meta.servings,
        cuisine=meta.cuisine,
        tags=list(meta.tags),
        ingredient_keywords=list(meta.ingredient_keywords),
        ingredients=list(meta.ingredients),
        ingredient_ids=list(meta.ingredient_ids),
        allergens=list(meta.allergens),
        needs_check=list(meta.needs_check),
        steps=list(meta.steps),
        source_url=source_url,
        source_doc=source_doc,
        source_page_start=segment.source_page_start,
        source_page_end=segment.source_page_end,
        dish_type=meta.dish_type,
        image_url=image_url,
        created_at=stamp,
        updated_at=stamp,
    )


def ingest_upload(
    user_id: str,
    *,
    filename: str,
    data: bytes,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
    persist: bool = True,
) -> list[Recipe]:
    """Parse an uploaded file: verbatim segments + metadata columns."""
    store = store or get_recipe_store()
    if on_progress:
        on_progress(
            {
                "stage": "extract",
                "message": f"Extracting text from {filename}…",
                "percent": 5,
            }
        )
    lines = extract_lines(filename, data)
    return ingest_lines(
        user_id,
        lines,
        filename=filename,
        store=store,
        on_progress=on_progress,
        persist=persist,
    )


def ingest_lines(
    user_id: str,
    lines: list[DocLine],
    *,
    filename: str,
    hint: str | None = None,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
    persist: bool = True,
) -> list[Recipe]:
    """Text lines (from any converter) -> verbatim segments + metadata -> recipes.

    `filename` becomes source_doc; `hint` (default: filename) only seeds the title
    fallback. Shared by uploads and smart import so there is one parsing path.
    """
    store = store or get_recipe_store()
    text = "\n".join(ln.text for ln in lines)
    if not text.strip():
        return []
    if on_progress:
        on_progress(
            {
                "stage": "extract",
                "message": f"Extracted {len(text):,} characters",
                "percent": 12,
            }
        )

    pairs = normalize_document(
        user_id, text, lines=lines, hint=hint or filename, on_progress=on_progress
    )
    for segment, _meta in pairs:
        _backfill_segment_pages(segment, lines)
    document_source_url = _source_url_from_text(text) if len(pairs) == 1 else None
    recipes = [
        _from_segment(
            user_id,
            seg,
            meta,
            source="upload",
            source_doc=filename,
            source_url=_source_url_from_text(seg.raw_text) or document_source_url,
        )
        for seg, meta in pairs
    ]
    if on_progress:
        on_progress(
            {
                "stage": "index",
                "message": f"Saving and indexing {len(recipes)} recipes…",
                "found": len(recipes),
                "percent": 92,
            }
        )
    if persist:
        _require_ingredient_refs(recipes)
        store.put_many(recipes)
        _index_many(user_id, recipes)
    return recipes


def ingest_pasted_text(
    user_id: str,
    text: str,
    *,
    source_doc: str = "paste.txt",
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
    persist: bool = True,
) -> list[Recipe]:
    store = store or get_recipe_store()
    pairs = normalize_document(
        user_id, text, hint=source_doc, on_progress=on_progress
    )
    recipes = [
        _from_segment(
            user_id,
            seg,
            meta,
            source="upload",
            source_doc=source_doc,
        )
        for seg, meta in pairs
    ]
    if persist:
        # Parsed text can contain ingredients that have not been matched to the
        # ingredient catalog yet. Keep those lines with needs_check so the
        # resolve-gaps flow can handle them after saving.
        _require_ingredient_refs(recipes, allow_unresolved=True)
        store.put_many(recipes)
        _index_many(user_id, recipes)
    return recipes


def ingest_from_url(
    user_id: str,
    *,
    source_url: str,
    text: str,
    store: RecipeStore | None = None,
    on_progress: ProgressFn = None,
    persist: bool = True,
    image_url: str | None = None,
    structured: StructuredRecipe | None = None,
) -> list[Recipe]:
    """Normalize text already fetched from a single recipe page (see recipes/web.py).
    image_url is the page's own picture, kept as a link (never downloaded)."""
    store = store or get_recipe_store()
    if structured is not None:
        recipe = build_recipe(user_id, structured, None, interpret_ingredients=True).model_copy(update={
            "source": "web",
            "source_url": source_url,
            "image_url": image_url or structured.image_url,
        })
        return persist_recipes(user_id, [recipe], store=store, allow_unresolved=True) if persist else [recipe]

    pairs = normalize_document(
        user_id, text, hint=source_url, on_progress=on_progress
    )
    recipes = [
        _from_segment(
            user_id,
            seg,
            meta,
            source="web",
            source_url=source_url,
            image_url=image_url,
        )
        for seg, meta in pairs
    ]
    if persist:
        _require_ingredient_refs(recipes)
        store.put_many(recipes)
        _index_many(user_id, recipes)
    return recipes


def recipes_from_web_snippets(
    user_id: str,
    snippets: list[dict[str, str]],
    *,
    on_progress: ProgressFn = None,
) -> list[Recipe]:
    """Build Recipe objects from web snippets without persisting yet."""
    triples = normalize_web(user_id, snippets, on_progress=on_progress)
    return [
        _from_segment(
            user_id,
            seg,
            meta,
            source="web",
            source_url=url,
        )
        for seg, meta, url in triples
    ]


def persist_recipes(
    user_id: str,
    recipes: list[Recipe],
    *,
    store: RecipeStore | None = None,
    allow_unresolved: bool = False,
) -> list[Recipe]:
    if not recipes:
        return []
    store = store or get_recipe_store()
    stamped = []
    for recipe in recipes:
        data = recipe.model_dump()
        data["user_id"] = user_id
        data["source"] = data.get("source") or "web"
        # Never trust these from a client: a stored-photo key would let someone point at (and later
        # delete) another user's files, and catalog_version belongs to the shared library only.
        data["image_key"] = None
        data["catalog_version"] = None
        stamped.append(Recipe.model_validate(data))
    _require_ingredient_refs(stamped, allow_unresolved=allow_unresolved)
    store.put_many(stamped)
    _index_many(user_id, stamped)
    return stamped


def import_recipe(
    user_id: str,
    recipe: Recipe,
    *,
    store: RecipeStore | None = None,
) -> Recipe:
    """Persist a preview recipe (typically from web search) into the library."""
    # Web previews can include ingredient names the catalog does not know.
    # Preserve those as unresolved for the library's resolve-gaps flow.
    saved = persist_recipes(user_id, [recipe], store=store, allow_unresolved=True)
    return saved[0]


def list_summaries(user_id: str, store: RecipeStore | None = None) -> list[RecipeSummary]:
    store = store or get_recipe_store()
    recipes = store.list_for_user(user_id)
    recipes.sort(key=lambda r: r.updated_at, reverse=True)
    return [r.summary() for r in recipes]


def get_recipe(
    user_id: str,
    recipe_id: str,
    store: RecipeStore | None = None,
) -> Recipe | None:
    store = store or get_recipe_store()
    # Thyme-library ids resolve to the shared catalog for every reader (shop,
    # budget, calendar and pantry matching all come through here).
    if is_shared_id(recipe_id):
        return store.get(SHARED_USER_ID, recipe_id)
    return store.get(user_id, recipe_id)


def delete_recipe(
    user_id: str,
    recipe_id: str,
    store: RecipeStore | None = None,
) -> bool:
    store = store or get_recipe_store()
    existing = store.get(user_id, recipe_id)
    deleted = store.delete(user_id, recipe_id)
    if deleted:
        from app.modules.rag.index import delete_from_index
        from app.modules.recipes import prep_style, images

        delete_from_index(user_id, recipe_id)
        if existing is not None:
            images.delete_files(user_id, existing.image_key)  # its uploaded photo goes too
    return deleted


def _keywords_from_ingredients(
    ingredients: list,
    existing: list[str] | None = None,
) -> list[str]:
    """Prefer structured ingredient names; keep extras from prior keywords."""
    names: list[str] = []
    seen: set[str] = set()
    for item in ingredients:
        name = (
            item.name.strip()
            if hasattr(item, "name")
            else str((item or {}).get("name") or "").strip()
        )
        key = name.lower()
        if not name or key in seen:
            continue
        seen.add(key)
        names.append(name)
    for kw in existing or []:
        cleaned = str(kw).strip()
        key = cleaned.lower()
        if not cleaned or key in seen:
            continue
        seen.add(key)
        names.append(cleaned)
    return names[:40]


def update_recipe(
    user_id: str,
    recipe_id: str,
    updates: dict[str, Any],
    *,
    store: RecipeStore | None = None,
) -> Recipe | None:
    """Apply a partial update, persist, and reindex for search."""
    store = store or get_recipe_store()
    existing = store.get(user_id, recipe_id)
    if not existing:
        return None

    data = existing.model_dump()
    for key, value in updates.items():
        if key in {
            "recipe_id",
            "user_id",
            "source",
            "created_at",
            "updated_at",
            "source_doc",
        }:
            continue
        data[key] = value

    if "tags" in updates:
        data["tags"] = [
            str(t).strip() for t in (data.get("tags") or []) if t and str(t).strip()
        ][:24]

    if "steps" in updates:
        data["steps"] = [
            str(s).strip() for s in (data.get("steps") or []) if s and str(s).strip()
        ][:80]

    if "ingredients" in updates:
        from app.modules.ingredients.service import get_ingredient
        from app.modules.recipes.allergen_rules import find_allergens

        resolved: list[Ingredient] = []
        ingredient_ids: set[str] = set()
        allergens: set[str] = set()
        needs_check: list[str] = []
        for index, item in enumerate(data.get("ingredients") or []):
            payload = item.model_dump() if hasattr(item, "model_dump") else dict(item)
            name = str(payload.get("name") or "").strip()
            if not name:
                continue
            ingredient_id = str(payload.get("ingredient_id") or "")
            entry = get_ingredient(ingredient_id) if ingredient_id else None
            if ingredient_id and not entry:
                raise ValueError(
                    f"Ingredient '{name}' has an unknown database id."
                )
            if not entry:
                # Keep free-text edits and let the resolve-gaps flow match them
                # later. An explicitly supplied but invalid ID is still rejected.
                unresolved = Ingredient.model_validate({
                    **payload,
                    "name": name[:120],
                    "ingredient_id": None,
                    "category": None,
                })
                resolved.append(unresolved)
                needs_check.append(f"ingredients[{index}]: {name!r} did not match the ingredient table")
                allergens.update(find_allergens(name))
                continue
            item_alternatives = []
            for raw_alt in payload.get("alternatives") or []:
                alt = raw_alt.model_dump() if hasattr(raw_alt, "model_dump") else dict(raw_alt)
                alt_name = str(alt.get("name") or "").strip()
                alt_id = str(alt.get("ingredient_id") or "")
                alt_entry = get_ingredient(alt_id) if alt_id else None
                if not alt_name or not alt_entry:
                    raise ValueError(
                        f"Alternative '{alt_name or 'unnamed'}' must exist in the ingredient database."
                    )
                alt_name = alt_entry.aliases[0] if alt_entry.aliases else alt_entry.id.replace("_", " ")
                item_alternatives.append({
                    "name": alt_name[:120],
                    "quantity": str(alt["quantity"]).strip()[:40] if alt.get("quantity") else None,
                    "unit": str(alt["unit"]).strip()[:40] if alt.get("unit") else None,
                    "preparation": str(alt["preparation"]).strip()[:120] if alt.get("preparation") else None,
                    "ingredient_id": alt_entry.id,
                })
                ingredient_ids.add(alt_entry.id)
                allergens.update(alt_entry.allergens)
                allergens.update(find_allergens(alt_name))
            resolved_item = Ingredient(
                name=(entry.aliases[0] if entry.aliases else entry.id.replace("_", " "))[:120],
                quantity=str(payload["quantity"]).strip()[:40] if payload.get("quantity") else None,
                unit=str(payload["unit"]).strip()[:40] if payload.get("unit") else None,
                alternate_quantity=str(payload["alternate_quantity"]).strip()[:40] if payload.get("alternate_quantity") else None,
                alternate_unit=str(payload["alternate_unit"]).strip()[:40] if payload.get("alternate_unit") else None,
                preparation=str(payload["preparation"]).strip()[:120] if payload.get("preparation") else None,
                alternatives=item_alternatives,
                ingredient_id=entry.id,
                category=entry.category,
            )
            resolved.append(resolved_item)
            ingredient_ids.add(entry.id)
            allergens.update(entry.allergens)
            allergens.update(find_allergens(name))

        data["ingredients"] = [ing.model_dump() for ing in resolved][:60]
        data["ingredient_ids"] = sorted(ingredient_ids)
        data["allergens"] = sorted(allergens)
        data["needs_check"] = needs_check
        if "ingredient_keywords" not in updates and resolved:
            data["ingredient_keywords"] = [ing.name.lower() for ing in resolved[:12]]

    if "ingredient_keywords" in updates:
        data["ingredient_keywords"] = [
            str(k).strip()
            for k in (data.get("ingredient_keywords") or [])
            if k and str(k).strip()
        ][:40]

    title = str(data.get("title") or "").strip() or "Untitled recipe"
    data["title"] = title[:200]
    if data.get("cuisine") is not None:
        cuisine = str(data.get("cuisine") or "").strip()
        data["cuisine"] = cuisine[:80] or None
    if data.get("raw_text") is not None:
        data["raw_text"] = str(data.get("raw_text") or "")

    data["recipe_id"] = existing.recipe_id
    data["user_id"] = user_id
    data["source"] = existing.source
    data["created_at"] = existing.created_at
    data["source_doc"] = existing.source_doc
    data["updated_at"] = _now()

    recipe = Recipe.model_validate(data)
    store.put(recipe)
    from app.modules.rag.index import index_recipe

    index_recipe(user_id, recipe)
    return recipe


def _index_many(user_id: str, recipes: list[Recipe]) -> None:
    from app.modules.rag.index import index_recipes

    index_recipes(user_id, recipes)
