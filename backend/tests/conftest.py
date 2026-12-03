"""Shared pytest fixtures for Thyme API tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Tests must not parse + embed the ~300-recipe starter catalog on every app start.
os.environ.setdefault("THYME_SEED_SHARED_LIBRARY", "false")

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


@pytest.fixture(autouse=True)
def _no_kept_google_tokens():
    """Google tokens and calendar ids are kept between reads; not between tests."""
    from app.modules.budget import pricing
    from app.modules.calendar import google_client

    google_client.forget_cached()
    saved = pricing._persist
    pricing._persist = False  # Kroger prices stay in memory: never the real saved ones
    yield
    pricing._persist = saved
    google_client.forget_cached()


@pytest.fixture()
def tmp_data(tmp_path, monkeypatch):
    """Isolate recipe + chroma storage under a temp directory."""
    import shutil

    from app.modules.ingredients import store as ingredient_store
    from app.modules.recipes import ingredients as recipe_ingredients
    from app.modules.recipes import normalize
    from app.modules.shared import config

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "CHROMA_DIR", data / "chroma")
    monkeypatch.setattr(config, "THYME_ENV", "local")
    monkeypatch.setattr(config, "ALLOW_ANON", True)
    monkeypatch.setattr(config, "TAVILY_API_KEY", "")
    # Force the local JSON recipe/ingredient stores even if the developer's
    # own .env points at a real Mongo — otherwise tests read/write real data.
    monkeypatch.setattr(config, "MONGO_URI", "")
    # The ingredient table defaults to the bundled recipes/data/ingredients.json,
    # read/written in place — without this, any test that resolves a new
    # ingredient permanently writes test fixture junk into that real file.
    tmp_ingredients_path = data / "ingredients.json"
    shutil.copyfile(recipe_ingredients.INGREDIENTS_PATH, tmp_ingredients_path)
    monkeypatch.setattr(ingredient_store, "INGREDIENTS_PATH", tmp_ingredients_path)
    normalize._ingredient_table_and_patterns.cache_clear()
    yield data
    # Leave the cache clean so a test that doesn't use this fixture never sees
    # another test's temp-directory table (gone the moment tmp_path is torn down).
    normalize._ingredient_table_and_patterns.cache_clear()


@pytest.fixture()
def client(tmp_data):
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client
