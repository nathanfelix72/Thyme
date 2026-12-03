"""Ids for the shared Thyme library.

Shared recipes live in the normal recipe store under the reserved owner
SHARED_USER_ID. Their ids are deterministic ("thyme-" + the catalog id), so
seeding is idempotent and ratings survive a reseed. Personal recipe ids are
random UUIDs, which can never start with the prefix — and a real Cognito `sub`
can never equal SHARED_USER_ID — so the two id spaces cannot collide.
"""

from __future__ import annotations

SHARED_USER_ID = "shared"
SHARED_PREFIX = "thyme-"

# source_doc stamped on the shared Thyme library's recipes (and on their old per-user copies, under
# the old csv name). Keep recognising the legacy name: recipes already in a database still carry it.
SEED_SOURCE_DOC = "thyme_library.json"
SEED_SOURCE_DOCS = frozenset({SEED_SOURCE_DOC, "recipes_cleaned.csv"})


def shared_recipe_id(catalog_id: str) -> str:
    return f"{SHARED_PREFIX}{catalog_id.strip()}"


def is_shared_id(recipe_id: str) -> bool:
    return recipe_id.startswith(SHARED_PREFIX)
