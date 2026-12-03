"""The shared "Thyme library": the starter catalog stored ONCE under a reserved owner.

Read-only for normal users; admins can reseed. Users copy a recipe with
"Make it my own" (keeps a derived_from link). See ids.py for how shared and
personal recipe ids stay apart.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel

from app.modules.shared import config
from app.modules.recipes.ids import SEED_SOURCE_DOCS, SHARED_USER_ID, is_shared_id
from app.modules.recipes.marks import get_recipe_mark_store
from app.modules.recipes.schemas import DerivedFrom, Recipe, RecipeSummary
from app.modules.recipes import seed_import
from app.modules.recipes.seed_import import import_seed_catalog
from app.modules.recipes.store import RecipeStore, get_recipe_store

logger = logging.getLogger("thyme")

STARTER_SOURCE_DOCS = SEED_SOURCE_DOCS  # includes the legacy csv name on older personal copies
COPY_SOURCE_DOC = "Thyme library"
_CACHE_SECONDS = 120.0
_list_cache: tuple[float, list[Recipe]] | None = None


class SharedRecipeSummary(RecipeSummary):
    recipe_owner: Literal["shared"] = "shared"
    community_avg: float | None = None  # average of everyone's 1-5 star ratings
    community_count: int = 0


# ---- seeding --------------------------------------------------------------


def _invalidate() -> None:
    global _list_cache
    _list_cache = None


def _library_fingerprint() -> str:
    """Hash of the files the catalog is built from, so editing them is enough to trigger a reseed."""
    catalog = seed_import.catalog_path()
    data = seed_import.LIBRARY_PATH.parent
    digest = hashlib.sha256(str(seed_import.CATALOG_VERSION).encode())
    for path in (catalog, data / "ingredients.json"):
        if path.exists():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _fingerprint_file() -> Path:
    return Path(config.DATA_DIR) / "thyme_library.fingerprint"


def _library_changed() -> bool:
    try:
        return _fingerprint_file().read_text(encoding="utf-8").strip() != _library_fingerprint()
    except OSError:
        return True  # no marker yet: reseed once (same ids, so ratings and copies stay attached)


def _remember_fingerprint() -> None:
    try:
        path = _fingerprint_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_library_fingerprint(), encoding="utf-8")
    except OSError:
        logger.warning("could not write the Thyme library fingerprint; the library will reseed on next start")


def ensure_shared_catalog(store: RecipeStore | None = None) -> int:
    """Load the starter catalog if the shared library is empty, reseed it if it was written by an
    older catalog version, and repair a missing search index. Idempotent. Returns how many
    recipes were (re)imported."""
    store = store or get_recipe_store()
    existing = store.list_for_user(SHARED_USER_ID)
    if not existing:
        imported = import_seed_catalog(SHARED_USER_ID, store=store, shared=True)
        _invalidate()
        _remember_fingerprint()
        logger.info("shared Thyme library seeded with %d recipes", len(imported))
        return len(imported)
    stored_version = min((r.catalog_version or 0) for r in existing)
    if stored_version < seed_import.CATALOG_VERSION or (
        stored_version == seed_import.CATALOG_VERSION and _library_changed()
    ):
        count = reseed_shared_catalog(store)  # same ids: ratings, marks and copy links are untouched
        logger.info(
            "shared Thyme library reseeded for catalog v%d (was v%d): %d recipes",
            seed_import.CATALOG_VERSION,
            stored_version,
            count,
        )
        return count
    from app.modules.rag.index import index_count, index_recipes

    if index_count(SHARED_USER_ID) < len(existing):
        index_recipes(SHARED_USER_ID, existing)
        logger.info("shared Thyme library search index rebuilt (%d recipes)", len(existing))
    return 0


def reseed_shared_catalog(store: RecipeStore | None = None) -> int:
    """Admin: re-import the catalog over the shared library. Ids are deterministic,
    so ratings and copies stay attached; recipes no longer in the CSV are removed."""
    store = store or get_recipe_store()
    old_ids = {r.recipe_id for r in store.list_for_user(SHARED_USER_ID)}
    imported = import_seed_catalog(SHARED_USER_ID, store=store, shared=True)
    stale = sorted(old_ids - {r.recipe_id for r in imported})
    if stale:
        from app.modules.rag.index import delete_from_index_many

        store.delete_many(SHARED_USER_ID, stale)
        delete_from_index_many(SHARED_USER_ID, stale)
    _invalidate()
    _remember_fingerprint()
    return len(imported)


# ---- reading --------------------------------------------------------------


def _shared_recipes(store: RecipeStore) -> list[Recipe]:
    global _list_cache
    now = time.monotonic()
    if _list_cache and now - _list_cache[0] < _CACHE_SECONDS:
        return _list_cache[1]
    recipes = sorted(store.list_for_user(SHARED_USER_ID), key=lambda r: r.title.casefold())
    _list_cache = (now, recipes)
    return recipes


def list_shared_summaries(store: RecipeStore | None = None) -> list[SharedRecipeSummary]:
    store = store or get_recipe_store()
    community = get_recipe_mark_store().shared_rating_summary()
    out: list[SharedRecipeSummary] = []
    for recipe in _shared_recipes(store):
        avg, count = community.get(recipe.recipe_id, (None, 0))
        out.append(
            SharedRecipeSummary(
                **recipe.summary().model_dump(),
                community_avg=avg,
                community_count=count,
            )
        )
    return out


def get_shared_recipe(recipe_id: str, store: RecipeStore | None = None) -> Recipe | None:
    if not is_shared_id(recipe_id):
        return None
    return (store or get_recipe_store()).get(SHARED_USER_ID, recipe_id)


def copied_shared_ids(user_id: str, store: RecipeStore | None = None) -> set[str]:
    """Shared recipe ids the user already has a personal copy of."""
    store = store or get_recipe_store()
    return {
        r.derived_from.recipe_id
        for r in store.list_for_user(user_id)
        if r.derived_from is not None
    }


# ---- "Make it my own" -----------------------------------------------------


def make_my_own(user_id: str, shared_id: str, store: RecipeStore | None = None) -> Recipe | None:
    """Copy a shared recipe into the user's library (idempotent: returns the
    existing copy if there is one). The shared recipe itself is never changed."""
    store = store or get_recipe_store()
    shared = get_shared_recipe(shared_id, store)
    if shared is None:
        return None
    for mine in store.list_for_user(user_id):
        if mine.derived_from and mine.derived_from.recipe_id == shared_id:
            return mine
    now = datetime.now(timezone.utc).isoformat()
    copy = shared.model_copy(
        update={
            "user_id": user_id,
            "recipe_id": str(uuid.uuid4()),
            "source_doc": COPY_SOURCE_DOC,  # not the starter csv, so cleanup never touches it
            "catalog_version": None,
            "image_key": None,  # a copy keeps the original's picture LINK, never a stored file
            "derived_from": DerivedFrom(recipe_id=shared_id),
            "created_at": now,
            "updated_at": now,
        },
        deep=True,
    )
    store.put(copy)
    from app.modules.rag.index import index_recipe

    index_recipe(user_id, copy)
    return copy


# ---- cleanup of old personal starter copies -------------------------------


class StarterCopyReport(BaseModel):
    removable: int  # unedited, unrated, no notes: safe to remove
    kept_edited: int  # edited by the user: kept
    kept_rated: int  # rated / noted / cooked (and not edited): kept
    sample_titles: list[str] = []  # a few of the removable titles, for the confirm step


def _key(title: str, source_url: str | None) -> tuple[str, str]:
    return (title.strip().casefold(), (source_url or "").strip())


def _classify(user_id: str, store: RecipeStore):
    """-> (removable, kept_edited, kept_rated, shared id by key)."""
    shared_by_key = {_key(r.title, r.source_url): r.recipe_id for r in _shared_recipes(store)}
    marks = get_recipe_mark_store().list_for_user(user_id)
    removable: list[Recipe] = []
    kept_edited: list[Recipe] = []
    kept_rated: list[Recipe] = []
    for recipe in store.list_for_user(user_id):
        if recipe.source_doc not in STARTER_SOURCE_DOCS or _key(recipe.title, recipe.source_url) not in shared_by_key:
            continue
        mark = marks.get(f"me#{recipe.recipe_id}")
        if recipe.updated_at != recipe.created_at:  # the seeder stamps both identically
            kept_edited.append(recipe)
        elif mark and (mark.rating is not None or mark.notes or mark.made_count):
            kept_rated.append(recipe)
        else:
            removable.append(recipe)
    return removable, kept_edited, kept_rated, shared_by_key


def starter_copy_report(user_id: str, store: RecipeStore | None = None) -> StarterCopyReport:
    store = store or get_recipe_store()
    removable, edited, rated, _ = _classify(user_id, store)
    return StarterCopyReport(
        removable=len(removable),
        kept_edited=len(edited),
        kept_rated=len(rated),
        sample_titles=[r.title for r in removable[:5]],
    )


def remove_starter_copies(
    user_id: str, expected_count: int, store: RecipeStore | None = None
) -> int:
    """Delete the unedited, unrated starter copies. Refuses if the number no longer
    matches what the user confirmed. Kept copies are linked to their shared original
    so the two never show up as duplicates."""
    store = store or get_recipe_store()
    removable, edited, rated, shared_by_key = _classify(user_id, store)
    if len(removable) != expected_count:
        raise ValueError(
            f"Your library changed: {len(removable)} copies can now be removed, not {expected_count}."
        )
    ids = [r.recipe_id for r in removable]
    if ids:
        store.delete_many(user_id, ids)
        from app.modules.rag.index import delete_from_index_many

        delete_from_index_many(user_id, ids)
    for recipe in [*edited, *rated]:
        if recipe.derived_from is None:
            store.put(
                recipe.model_copy(
                    update={
                        "derived_from": DerivedFrom(
                            recipe_id=shared_by_key[_key(recipe.title, recipe.source_url)]
                        )
                    }
                )
            )
    return len(ids)
