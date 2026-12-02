"""Placeholder illustrations: the AI's dish_type (extracted in the existing metadata call, LLM mocked)
and a person's own choice. The picker order itself (user > AI > tags > title keywords > default)
is tested in frontend/tests/pickPlaceholder.test.mts."""

from __future__ import annotations

import pytest

from app.modules.recipes import normalize
from app.modules.recipes.fields import (
    FIELDS_PROMPT,
    IngredientOut,
    RecipeFields,
    RecipeFieldsBatch,
    extract_fields,
    ground,
)
from app.modules.recipes.schemas import DISH_TYPES, Recipe, RecipeSegment, clean_dish_type
from app.modules.recipes.segment import RecipeSpan, RecipeSpanBatch
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"
SOUP = "Tomato Soup\n2 cups tomatoes\n1 onion\nSimmer everything for 20 minutes, then blend."
SEG = RecipeSegment(title="Tomato Soup", raw_text=SOUP, ingredient_lines=["2 cups tomatoes", "1 onion"], step_lines=["Simmer everything for 20 minutes, then blend."])
INGS = [IngredientOut(line=2, quantity="2", unit="cups", name="tomatoes"), IngredientOut(line=3, quantity="1", unit=None, name="onion")]


# ---- the 15 kinds ---------------------------------------------------------


def test_there_are_fifteen_kinds_matching_the_sticker_set():
    import json
    from pathlib import Path

    sticker_json = Path(__file__).resolve().parents[2] / "frontend/src/modules/rag/illustrations/thyme-sticker-illustrations.json"
    assert list(DISH_TYPES) == [k["kind"] for k in json.loads(sticker_json.read_text())["kinds"]]
    assert len(DISH_TYPES) == 15


@pytest.mark.parametrize("kind", [k for k in DISH_TYPES if k != "default"])
def test_every_real_kind_is_accepted_whatever_the_case_or_spacing(kind):
    assert clean_dish_type(kind) == kind
    assert clean_dish_type(f"  {kind.upper()} ") == kind


@pytest.mark.parametrize("bad", ["pizza", "dessert!", "main", "", "   ", None, 5, ["soup"], {"kind": "soup"}])
def test_anything_off_the_list_becomes_none(bad):
    assert clean_dish_type(bad) is None
    assert clean_dish_type(bad, keep_default=True) is None


def test_the_ai_saying_default_means_unsure_but_a_person_choosing_it_is_kept():
    assert clean_dish_type("default") is None  # lets tags / title keywords decide
    assert clean_dish_type("default", keep_default=True) == "default"
    assert Recipe(user_id="u", recipe_id="r", source="upload", title="t", dish_type="default").dish_type is None
    assert Recipe(user_id="u", recipe_id="r", source="upload", title="t", dish_type_user="default").dish_type_user == "default"


def test_recipes_validate_both_fields_and_old_recipes_without_them_still_load():
    r = Recipe(user_id="u", recipe_id="r", source="upload", title="t", dish_type="Pizza", dish_type_user="Soup")
    assert r.dish_type is None and r.dish_type_user == "soup"
    legacy = Recipe.model_validate({"user_id": "u", "recipe_id": "r", "source": "upload", "title": "t"})
    assert legacy.dish_type is None and legacy.dish_type_user is None  # backward compatible


# ---- extraction rides on the existing metadata call -----------------------


def test_grounding_validates_the_ai_answer():
    for answer, expected in [("soup", "soup"), (" Pasta ", "pasta"), ("pizza", None), ("default", None), (None, None)]:
        got = ground(SEG, RecipeFields(recipe=1, ingredients=INGS, dish_type=answer))
        assert got.dish_type == expected, answer


def test_the_prompt_asks_for_dish_type_with_all_fifteen_kinds():
    assert "dish_type" in FIELDS_PROMPT
    for kind in DISH_TYPES:
        assert kind in FIELDS_PROMPT
    assert "__DISH_TYPES__" not in FIELDS_PROMPT  # placeholder was filled in
    FIELDS_PROMPT.format(feedback="", recipes="x")  # still a valid .format template (no stray braces)


def test_no_extra_ai_call_for_dish_type():
    calls = []

    def invoke(prompt, schema):
        calls.append(schema)
        return RecipeFieldsBatch(recipes=[RecipeFields(recipe=1, ingredients=INGS, dish_type="soup")])

    result = extract_fields([SEG], invoke, max_chars=8000, workers=1, progress=lambda e: None)
    assert calls == [RecipeFieldsBatch] and result.llm_calls == 1  # one call, same as before this feature
    assert result.by_index[0].dish_type == "soup"


def _pipeline(monkeypatch, answer):
    """The real normalize_document with a mocked LLM; records which structured calls were made."""
    seen: list[type] = []

    def fake(user_id, prompt, schema, **kw):
        seen.append(schema)
        if schema is RecipeSpanBatch:
            return RecipeSpanBatch(recipes=[RecipeSpan(title="Tomato Soup", title_line=1)])
        return RecipeFieldsBatch(recipes=[RecipeFields(recipe=1, ingredients=INGS, dish_type=answer)])

    monkeypatch.setattr(normalize, "_invoke_structured", fake)
    return seen


def test_the_ai_choice_ends_up_on_the_imported_recipe(monkeypatch):
    seen = _pipeline(monkeypatch, "Soup")
    [(seg, meta)] = normalize.normalize_document("u1", SOUP)
    assert meta.dish_type == "soup"
    assert seen == [RecipeSpanBatch, RecipeFieldsBatch]  # the two calls the import always made: nothing added


def test_an_invalid_ai_choice_is_dropped_but_the_import_still_works(monkeypatch):
    _pipeline(monkeypatch, "casserole-ish")
    [(seg, meta)] = normalize.normalize_document("u1", SOUP)
    assert meta.dish_type is None and meta.ingredients  # the rest of the metadata is unaffected


def test_when_the_model_is_down_the_recipe_has_no_dish_type_and_imports_anyway(monkeypatch):
    def down(*a, **k):
        raise ConnectionError("offline")

    monkeypatch.setattr(normalize, "_invoke_structured", down)
    [(seg, meta)] = normalize.normalize_document("u1", SOUP)
    assert meta.dish_type is None  # the picker falls back to tags / title keywords


@pytest.mark.parametrize("entry", ["paste", "url"])
def test_imports_store_the_ai_dish_type(client, monkeypatch, entry):
    from app.modules.recipes import web

    _pipeline(monkeypatch, "soup")
    if entry == "paste":
        res = client.post("/api/recipes/preview-paste", json={"text": SOUP})
    else:
        monkeypatch.setattr(web, "fetch_html", lambda url: ("https://x.example/soup", f"<html><body><article>{SOUP.replace(chr(10), '<br>')} {'padding ' * 40}</article></body></html>"))
        res = client.post("/api/recipes/preview-url", json={"url": "https://x.example/soup"})
    assert res.status_code == 200, res.text
    recipe = res.json()[0]
    assert recipe["dish_type"] == "soup" and recipe["dish_type_user"] is None


def test_smart_import_keeps_the_ai_dish_type(client, monkeypatch, tmp_data):
    from app.modules.recipes import smart_import as si, service

    _pipeline(monkeypatch, "soup")
    store = LocalRecipeStore(root=tmp_data / "recipes")
    monkeypatch.setattr(service, "get_recipe_store", lambda: store)
    monkeypatch.setattr(si, "get_recipe_store", lambda: store)
    import app.modules.rag.index as index

    monkeypatch.setattr(index, "index_recipes", lambda uid, recs: len(recs))
    sources, skipped = si.collect_sources([("Tomato Soup.txt", SOUP.encode())])
    job = si.start_job(USER, sources, skipped, store=store, background=False)
    assert [i.recipe.dish_type for i in job.items] == ["soup"]
    si.commit(job, [{"id": job.items[0].id}], store=store)
    assert [r.dish_type for r in store.list_for_user(USER)] == ["soup"]


# ---- a person's own choice -------------------------------------------------


@pytest.fixture()
def store(tmp_data):
    return LocalRecipeStore(root=tmp_data / "recipes")


def mine(store, recipe_id="r1", user=USER, **extra):
    recipe = Recipe(user_id=user, recipe_id=recipe_id, source="upload", title="Tomato Soup", raw_text="Tomato Soup", **extra)
    store.put(recipe)
    return recipe


def test_a_user_choice_is_saved_and_leaves_the_ai_choice_alone(client, store):
    mine(store, dish_type="soup")
    res = client.put("/api/recipes/r1", json={"dish_type_user": "dessert"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["dish_type_user"] == "dessert" and body["dish_type"] == "soup"  # both kept; the picker prefers the user's
    assert store.get(USER, "r1").dish_type_user == "dessert"
    assert client.get("/api/recipes/list").json()["recipes"][0]["dish_type_user"] == "dessert"  # cards see it too


def test_choosing_the_generic_sticker_is_a_real_choice(client, store):
    mine(store, dish_type="soup")
    assert client.put("/api/recipes/r1", json={"dish_type_user": "default"}).json()["dish_type_user"] == "default"


def test_reset_to_automatic_clears_only_the_user_choice(client, store):
    mine(store, dish_type="soup", dish_type_user="dessert")
    res = client.put("/api/recipes/r1", json={"dish_type_user": None})
    assert res.status_code == 200 and res.json()["dish_type_user"] is None and res.json()["dish_type"] == "soup"


def test_an_unrelated_edit_does_not_reset_the_choice(client, store):
    mine(store, dish_type_user="dessert")
    assert client.put("/api/recipes/r1", json={"title": "Better Soup"}).json()["dish_type_user"] == "dessert"


def test_an_invalid_choice_is_rejected(client, store):
    mine(store)
    assert client.put("/api/recipes/r1", json={"dish_type_user": "pizza"}).status_code == 422
    assert store.get(USER, "r1").dish_type_user is None


def test_the_ai_field_cannot_be_set_by_an_edit(client, store):
    mine(store)
    client.put("/api/recipes/r1", json={"dish_type": "soup", "title": "Soup"})
    assert store.get(USER, "r1").dish_type is None


def test_only_my_own_recipes_can_be_changed(client, store):
    mine(store, "theirs", user="someone-else")
    assert client.put("/api/recipes/theirs", json={"dish_type_user": "soup"}).status_code == 404
    shared = Recipe(user_id="shared", recipe_id="thyme-R1", source="upload", title="Pie", raw_text="Pie")
    store.put(shared)
    res = client.put("/api/recipes/thyme-R1", json={"dish_type_user": "soup"})
    assert res.status_code == 403 and store.get("shared", "thyme-R1").dish_type_user is None  # Thyme library is read-only


def test_make_my_own_starts_with_the_automatic_choice(client, store, tmp_data, monkeypatch):
    import app.modules.rag.index as index
    from app.modules.recipes import shared_library

    monkeypatch.setattr(index, "index_recipe", lambda uid, rec: None)
    store.put(Recipe(user_id="shared", recipe_id="thyme-R1", source="upload", title="Pie", raw_text="Pie", dish_type="dessert"))
    copy = shared_library.make_my_own(USER, "thyme-R1", store)
    assert copy.dish_type_user is None  # nobody has chosen anything for this copy yet
