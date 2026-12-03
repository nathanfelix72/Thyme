"""Stage 2: the shared Thyme library — seeding, read-only access, make-my-own,
community ratings, merged search, and the starter-copy cleanup."""

from __future__ import annotations

import csv

import pytest

from app.modules.recipes import marks, seed_import, shared_library
from app.modules.recipes.ids import SHARED_USER_ID, is_shared_id
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"
HEADER = ["recipe_id", "name", "description", "ingredients", "instructions", "total_time", "servings", "cuisine", "tags", "source_url"]
ROWS = [
    ["R1", "Garlic Pasta", "", "8 ounces spaghetti; 3 cloves garlic; 2 tablespoons olive oil", "Boil. Toss.", "20", "4", "italian", "", "http://x/1"],
    ["R2", "Rice Bowl", "", "2 cups cooked rice; 1 tablespoon soy sauce", "Combine.", "10", "2", "asian", "", "http://x/2"],
    ["R3", "Toast", "", "2 slices bread; 1 tablespoon butter", "Toast.", "5", "1", "american", "", "http://x/3"],
]


@pytest.fixture()
def shared(tmp_data, monkeypatch):
    """A tiny starter catalog, no embeddings."""
    path = tmp_data / "starter.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(HEADER)
        writer.writerows(ROWS)
    monkeypatch.setattr(seed_import, "CSV_PATH", path)
    calls: list[str] = []
    import app.modules.rag.index as index

    monkeypatch.setattr(index, "index_recipes", lambda uid, recs: calls.append(uid) or len(recs))
    monkeypatch.setattr(index, "index_recipe", lambda uid, rec: calls.append(uid))
    monkeypatch.setattr(index, "delete_from_index_many", lambda uid, ids: None)
    monkeypatch.setattr(index, "index_count", lambda uid: 10_000)
    shared_library._invalidate()
    store = LocalRecipeStore(root=tmp_data / "recipes")
    shared_library.ensure_shared_catalog(store)
    return store


def _personal(store, rid, title, url, *, source_doc="recipes_cleaned.csv", edited=False) -> Recipe:
    recipe = Recipe(
        user_id=USER, recipe_id=rid, source="upload", title=title, raw_text=title,
        source_doc=source_doc, source_url=url,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-02-02T00:00:00+00:00" if edited else "2026-01-01T00:00:00+00:00",
    )
    store.put(recipe)
    return recipe


# ---- seeding & ids --------------------------------------------------------


def test_seed_is_idempotent_with_deterministic_shared_ids(shared):
    ids = sorted(r.recipe_id for r in shared.list_for_user(SHARED_USER_ID))
    assert ids == ["thyme-R1", "thyme-R2", "thyme-R3"]
    assert all(is_shared_id(i) for i in ids)
    assert shared_library.ensure_shared_catalog(shared) == 0  # already loaded: no-op
    assert len(shared.list_for_user(SHARED_USER_ID)) == 3


def test_reseed_keeps_ids_and_drops_removed_recipes(shared, tmp_data, monkeypatch):
    with seed_import.CSV_PATH.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(HEADER)
        writer.writerows(ROWS[:2])
    assert shared_library.reseed_shared_catalog(shared) == 2
    assert sorted(r.recipe_id for r in shared.list_for_user(SHARED_USER_ID)) == ["thyme-R1", "thyme-R2"]


def test_personal_ids_never_look_shared(shared):
    import uuid

    assert not is_shared_id(str(uuid.uuid4()))


def test_reserved_user_id_rejected(client):
    assert client.get("/api/recipes/list", headers={"X-User-Id": "shared"}).status_code == 400


# ---- reading & read-only --------------------------------------------------


def test_shared_list_and_detail(client, shared):
    res = client.get("/api/recipes/shared")
    assert res.status_code == 200
    titles = [r["title"] for r in res.json()["recipes"]]
    assert titles == ["Garlic Pasta", "Rice Bowl", "Toast"]
    assert res.json()["recipes"][0]["recipe_owner"] == "shared"
    detail = client.get("/api/recipes/shared/thyme-R1")
    assert detail.status_code == 200 and detail.json()["ingredient_ids"]
    assert client.get("/api/recipes/shared/nope").status_code == 404
    # Other readers (shop, budget, calendar) resolve shared ids via the plain recipe route too.
    assert client.get("/api/recipes/thyme-R1").status_code == 200


def test_shared_recipes_are_read_only(client, shared):
    assert client.put("/api/recipes/thyme-R1", json={"title": "Hacked"}).status_code == 403
    assert client.delete("/api/recipes/thyme-R1").status_code == 403
    assert shared.get(SHARED_USER_ID, "thyme-R1").title == "Garlic Pasta"


def test_shared_recipes_not_in_my_personal_list(client, shared):
    assert client.get("/api/recipes/list").json()["recipes"] == []


# ---- community ratings ----------------------------------------------------


def test_community_average_counts_one_to_five_only(client, shared):
    for user, rating in [("a", 5), ("b", 4), ("c", 0), ("d", None)]:
        res = client.put(
            "/api/recipes/marks/shared/thyme-R1/rating",
            json={"rating": rating},
            headers={"X-User-Id": user},
        )
        assert res.status_code == 200
    row = next(r for r in client.get("/api/recipes/shared").json()["recipes"] if r["recipe_id"] == "thyme-R1")
    assert row["community_avg"] == 4.5 and row["community_count"] == 2
    other = next(r for r in client.get("/api/recipes/shared").json()["recipes"] if r["recipe_id"] == "thyme-R2")
    assert other["community_avg"] is None and other["community_count"] == 0


def test_marks_on_unknown_shared_recipe_404(client, shared):
    assert client.put("/api/recipes/marks/shared/thyme-NOPE/rating", json={"rating": 3}).status_code == 404
    # a shared id can't be rated as if it were personal
    assert client.put("/api/recipes/marks/me/thyme-R1/rating", json={"rating": 3}).status_code == 404


# ---- make it my own -------------------------------------------------------


def test_make_my_own_copies_links_and_is_editable(client, shared):
    res = client.post("/api/recipes/shared/thyme-R1/make-my-own")
    assert res.status_code == 200
    copy = res.json()
    assert copy["user_id"] == USER and not is_shared_id(copy["recipe_id"])
    assert copy["derived_from"] == {"owner": "shared", "recipe_id": "thyme-R1"}
    assert copy["source_doc"] != "recipes_cleaned.csv"  # cleanup must never touch it

    # idempotent: a second click returns the same copy, not a duplicate
    again = client.post("/api/recipes/shared/thyme-R1/make-my-own").json()
    assert again["recipe_id"] == copy["recipe_id"]
    assert len(client.get("/api/recipes/list").json()["recipes"]) == 1

    edited = client.put(f"/api/recipes/{copy['recipe_id']}", json={"title": "My Pasta"})
    assert edited.status_code == 200 and edited.json()["derived_from"]["recipe_id"] == "thyme-R1"
    assert shared.get(SHARED_USER_ID, "thyme-R1").title == "Garlic Pasta"  # original untouched
    assert client.post("/api/recipes/shared/thyme-NOPE/make-my-own").status_code == 404


# ---- starter-copy cleanup -------------------------------------------------


def _setup_copies(client, shared):
    _personal(shared, "p-plain", "Garlic Pasta", "http://x/1")
    _personal(shared, "p-edit", "Rice Bowl", "http://x/2", edited=True)
    _personal(shared, "p-rated", "Toast", "http://x/3")
    _personal(shared, "p-mine", "My Own Thing", None, source_doc="paste.txt")
    marks.set_rating(USER, "me", "p-rated", 5)


def test_cleanup_report_changes_nothing(client, shared):
    _setup_copies(client, shared)
    report = client.get("/api/recipes/starter-copies").json()
    assert report == {"removable": 1, "kept_edited": 1, "kept_rated": 1, "sample_titles": ["Garlic Pasta"]}
    assert len(shared.list_for_user(USER)) == 4


def test_cleanup_requires_confirmation_and_matching_count(client, shared):
    _setup_copies(client, shared)
    assert client.post("/api/recipes/starter-copies/remove", json={"expected_count": 1}).status_code == 400
    assert client.post("/api/recipes/starter-copies/remove", json={"confirm": False, "expected_count": 1}).status_code == 400
    assert client.post("/api/recipes/starter-copies/remove", json={"confirm": True, "expected_count": 9}).status_code == 409
    assert len(shared.list_for_user(USER)) == 4  # nothing deleted by any refusal


def test_cleanup_removes_only_plain_copies_and_links_the_kept_ones(client, shared):
    _setup_copies(client, shared)
    res = client.post("/api/recipes/starter-copies/remove", json={"confirm": True, "expected_count": 1})
    assert res.status_code == 200 and res.json() == {"removed": 1}
    left = {r.recipe_id: r for r in shared.list_for_user(USER)}
    assert set(left) == {"p-edit", "p-rated", "p-mine"}
    assert left["p-edit"].derived_from.recipe_id == "thyme-R2"
    assert left["p-rated"].derived_from.recipe_id == "thyme-R3"
    assert left["p-mine"].derived_from is None
    assert client.get("/api/recipes/starter-copies").json()["removable"] == 0


# ---- admin ----------------------------------------------------------------


def test_reseed_is_admin_only(client, shared, monkeypatch):
    assert client.post("/api/admin/reseed-shared", headers={"X-User-Id": "someone"}).status_code == 403
    monkeypatch.setattr(shared_library, "reseed_shared_catalog", lambda: 3)
    ok = client.post("/api/admin/reseed-shared")  # local default user, as in test_auth_required/admin tests
    assert ok.status_code in (200, 501)


# ---- merged search --------------------------------------------------------


def _search(client, shared, monkeypatch, per_owner, **body):
    from app.modules.rag import service as rag_service

    monkeypatch.setattr(
        rag_service,
        "search_recipes",
        lambda index_owner, **k: [
            {"recipe_id": rid, "score": s, "metadata": {}, "document": ""}
            for rid, s in per_owner.get(index_owner, [])
        ],
    )
    monkeypatch.setattr(rag_service, "get_recipe_store", lambda: shared)
    res = client.post("/api/rag/search", json={"include_web": False, "limit": 10, **body})
    assert res.status_code == 200
    return res.json()


def test_search_merges_personal_and_shared_and_labels_the_source(client, shared, monkeypatch):
    _personal(shared, "p1", "Lemon Soup", None, source_doc="paste.txt")
    data = _search(client, shared, monkeypatch, {USER: [("p1", 0.80)], SHARED_USER_ID: [("thyme-R1", 0.90), ("thyme-R2", 0.50)]})
    got = [(h["recipe"]["title"], h["recipe_owner"]) for h in data["results"]]
    assert got == [("Garlic Pasta", "shared"), ("Lemon Soup", "me"), ("Rice Bowl", "shared")]
    shared_hit, mine = data["results"][0], data["results"][1]
    assert "Thyme library" in shared_hit["reason"] and "your library" in mine["reason"]


def test_search_can_skip_the_shared_library(client, shared, monkeypatch):
    data = _search(client, shared, monkeypatch, {SHARED_USER_ID: [("thyme-R1", 0.9)]}, include_shared=False)
    assert data["results"] == []


def test_ratings_apply_to_shared_recipes_too(client, shared, monkeypatch):
    marks.set_rating(USER, "shared", "thyme-R2", 5)
    marks.set_rating(USER, "shared", "thyme-R3", 0)
    data = _search(
        client, shared, monkeypatch,
        {SHARED_USER_ID: [("thyme-R1", 0.62), ("thyme-R2", 0.58), ("thyme-R3", 0.99)]},
        query="dinner",
    )
    assert [h["recipe"]["title"] for h in data["results"]] == ["Rice Bowl", "Garlic Pasta"]  # 5★ first, 0★ gone
    assert "you rated it 5★" in data["results"][0]["reason"]


def test_allergen_filter_applies_to_shared_recipes(client, shared, monkeypatch):
    # R1 contains no soy; R2 (soy sauce) is tagged with the soy allergen by the importer.
    assert "soy" in shared.get(SHARED_USER_ID, "thyme-R2").allergens
    client.put("/api/settings", json={"allergies": ["soy"]})
    data = _search(client, shared, monkeypatch, {SHARED_USER_ID: [("thyme-R1", 0.7), ("thyme-R2", 0.9)]})
    assert [h["recipe"]["title"] for h in data["results"]] == ["Garlic Pasta"]
    assert any("allergen" in a.get("message", "") for a in data["activity"])


def test_excludes_apply_to_shared_recipes(client, shared, monkeypatch):
    data = _search(
        client, shared, monkeypatch,
        {SHARED_USER_ID: [("thyme-R1", 0.7), ("thyme-R3", 0.9)]},
        exclude_ingredients=["butter"],
    )
    assert [h["recipe"]["title"] for h in data["results"]] == ["Garlic Pasta"]


def test_copy_hides_the_shared_original_in_results(client, shared, monkeypatch):
    copy = client.post("/api/recipes/shared/thyme-R1/make-my-own").json()
    data = _search(
        client, shared, monkeypatch,
        {USER: [(copy["recipe_id"], 0.7)], SHARED_USER_ID: [("thyme-R1", 0.9)]},
    )
    assert [(h["recipe"]["recipe_id"], h["recipe_owner"]) for h in data["results"]] == [(copy["recipe_id"], "me")]


def test_pantry_matching_covers_shared_recipes(client, shared, monkeypatch):
    client.post("/api/pantry", json={"name": "garlic"})
    data = _search(client, shared, monkeypatch, {SHARED_USER_ID: [("thyme-R1", 0.6), ("thyme-R3", 0.6)]})
    by_title = {h["recipe"]["title"]: h for h in data["results"]}
    assert by_title["Garlic Pasta"]["pantry_matches"] and not by_title["Toast"]["pantry_matches"]


# ---- catalog version: meal_type tags, images, reseed on upgrade ------------

NEW_HEADER = HEADER + ["meal_type", "category", "image_url"]


def _write_catalog(path, rows):
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(NEW_HEADER)
        writer.writerows(rows)


def _row(base, meal_type="", category="", image_url=""):
    return [*base, meal_type, category, image_url]


def _pretend_stored_by_older_catalog(store, version):
    """Rewrite the shared library as an older catalog version would have left it."""
    for recipe in store.list_for_user(SHARED_USER_ID):
        store.put(recipe.model_copy(update={"catalog_version": version, "tags": [], "image_url": None}))


def test_catalog_tags_come_from_meal_type_and_category_and_images_from_the_csv(shared):
    _write_catalog(
        seed_import.CSV_PATH,
        [
            _row(ROWS[0], "Appetizer; Main Course;  Salad ; appetizer", "Italian Classics", "http://img.example.com/pasta.jpg"),
            _row(ROWS[1], "", "", "javascript:alert(1)"),
            _row(ROWS[2], "Bread", "", "https://img.example.com/toast.jpg"),
        ],
    )
    shared_library.reseed_shared_catalog(shared)
    by_id = {r.recipe_id: r for r in shared.list_for_user(SHARED_USER_ID)}
    # The catalog's own words, lowercased and de-duplicated, then the meal tags Choose recipes reads (snack, dinner, lunch, side)
    assert by_id["thyme-R1"].tags == ["appetizer", "main course", "salad", "italian classics", "snack", "dinner", "lunch", "side"]
    assert by_id["thyme-R2"].tags == [] and by_id["thyme-R3"].tags == ["bread", "side"]
    assert by_id["thyme-R1"].image_url == "https://img.example.com/pasta.jpg"  # http upgraded
    assert by_id["thyme-R2"].image_url is None  # junk link dropped
    assert by_id["thyme-R3"].image == by_id["thyme-R3"].thumb == "https://img.example.com/toast.jpg"


def test_fresh_catalog_records_its_version(shared):
    assert {r.catalog_version for r in shared.list_for_user(SHARED_USER_ID)} == {seed_import.CATALOG_VERSION}


def test_a_catalog_version_bump_reseeds_in_place_and_keeps_ratings_marks_and_copies(shared):
    _pretend_stored_by_older_catalog(shared, version=seed_import.CATALOG_VERSION - 1)
    marks.set_rating(USER, "shared", "thyme-R1", 4)
    marks.set_rating("another-user", "shared", "thyme-R1", 5)
    marks.set_notes(USER, "shared", "thyme-R1", "my private note")
    copy = shared_library.make_my_own(USER, "thyme-R1", shared)
    ids_before = sorted(r.recipe_id for r in shared.list_for_user(SHARED_USER_ID))

    _write_catalog(
        seed_import.CSV_PATH,
        [
            _row(ROWS[0], "Dessert; Snack", "", "https://img.example.com/pasta.jpg"),
            _row(ROWS[1], "Main Course; Dinner"),
            _row(ROWS[2]),
        ],
    )
    assert shared_library.ensure_shared_catalog(shared) == 3  # older version found: reseeded

    after = {r.recipe_id: r for r in shared.list_for_user(SHARED_USER_ID)}
    assert sorted(after) == ids_before  # same deterministic ids
    assert {r.catalog_version for r in after.values()} == {seed_import.CATALOG_VERSION}
    assert after["thyme-R1"].tags == ["dessert", "snack"] and after["thyme-R2"].tags == ["main course", "dinner"]
    assert after["thyme-R1"].image == "https://img.example.com/pasta.jpg"

    # Everything the users did survived:
    assert marks.ratings_for_user(USER)["shared#thyme-R1"] == 4
    assert marks.get_recipe_mark_store().get(USER, "shared#thyme-R1").notes == "my private note"
    assert marks.get_recipe_mark_store().shared_rating_summary()["thyme-R1"] == (4.5, 2)
    mine = shared.get(USER, copy.recipe_id)
    assert mine is not None and mine.derived_from.recipe_id == "thyme-R1"
    assert shared_library.make_my_own(USER, "thyme-R1", shared).recipe_id == copy.recipe_id  # still no duplicate

    assert shared_library.ensure_shared_catalog(shared) == 0  # up to date now: nothing to do


def test_a_library_written_before_versioning_existed_is_reseeded(shared):
    _pretend_stored_by_older_catalog(shared, version=None)  # recipes stored before the field existed
    _write_catalog(seed_import.CSV_PATH, [_row(ROWS[0], "Soup"), _row(ROWS[1]), _row(ROWS[2])])
    assert shared_library.ensure_shared_catalog(shared) == 3
    assert shared.get(SHARED_USER_ID, "thyme-R1").tags == ["soup", "lunch", "dinner"]  # "soup" plus its meal tags


def test_a_newer_stored_version_is_never_downgraded(shared, monkeypatch):
    monkeypatch.setattr(seed_import, "CATALOG_VERSION", 1)  # an older server starting up against a newer library
    assert shared_library.ensure_shared_catalog(shared) == 0


def test_one_stale_recipe_is_enough_to_trigger_a_reseed(shared):
    recipe = shared.get(SHARED_USER_ID, "thyme-R2")
    shared.put(recipe.model_copy(update={"catalog_version": seed_import.CATALOG_VERSION - 1}))
    assert shared_library.ensure_shared_catalog(shared) == 3


def test_make_my_own_keeps_the_picture_link_but_never_a_stored_photo(shared):
    _write_catalog(seed_import.CSV_PATH, [_row(ROWS[0], "", "", "https://img.example.com/pasta.jpg"), _row(ROWS[1]), _row(ROWS[2])])
    shared_library.reseed_shared_catalog(shared)
    original = shared.get(SHARED_USER_ID, "thyme-R1")
    shared.put(original.model_copy(update={"image_key": "shared/thyme-R1/abc"}))  # even if a shared recipe somehow had one
    copy = shared_library.make_my_own(USER, "thyme-R1", shared)
    assert copy.image_url == "https://img.example.com/pasta.jpg" and copy.image_key is None
    assert copy.catalog_version is None and copy.image == "https://img.example.com/pasta.jpg"
