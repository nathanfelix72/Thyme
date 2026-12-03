"""Recipe marks (ratings / made-it / notes) and rating-aware ranking."""

from __future__ import annotations

from app.modules.rag.rating_weights import (
    RATING_ADJUSTMENT,
    is_excluded,
    is_name_search,
    rating_reason,
)
from app.modules.recipes import marks
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"


def _recipe(rid: str, title: str) -> Recipe:
    return Recipe(
        user_id=USER,
        recipe_id=rid,
        source="upload",
        title=title,
        raw_text=f"{title} with garlic",
        ingredient_keywords=["garlic"],
    )


def _put(tmp_data, *recipes: Recipe) -> LocalRecipeStore:
    store = LocalRecipeStore(root=tmp_data / "recipes")
    for recipe in recipes:
        store.put(recipe)
    return store


# ---- API ------------------------------------------------------------------


def test_marks_empty(client):
    res = client.get("/api/recipes/marks")
    assert res.status_code == 200
    assert res.json() == {"marks": []}


def test_rating_set_clear_and_zero(client, tmp_data):
    _put(tmp_data, _recipe("r1", "Soup"))
    res = client.put("/api/recipes/marks/me/r1/rating", json={"rating": 4})
    assert res.status_code == 200 and res.json()["rating"] == 4
    res = client.put("/api/recipes/marks/me/r1/rating", json={"rating": 0})
    assert res.json()["rating"] == 0  # "not for me" is distinct from unrated
    res = client.put("/api/recipes/marks/me/r1/rating", json={"rating": None})
    assert res.json()["rating"] is None
    listed = client.get("/api/recipes/marks").json()["marks"]
    assert len(listed) == 1 and listed[0]["recipe_id"] == "r1"


def test_rating_out_of_range_rejected(client, tmp_data):
    _put(tmp_data, _recipe("r1", "Soup"))
    assert client.put("/api/recipes/marks/me/r1/rating", json={"rating": 6}).status_code == 422
    assert client.put("/api/recipes/marks/me/r1/rating", json={"rating": -1}).status_code == 422


def test_unknown_recipe_404(client):
    assert client.put("/api/recipes/marks/me/nope/rating", json={"rating": 3}).status_code == 404
    assert client.post("/api/recipes/marks/me/nope/made-it").status_code == 404


def test_notes_saved_trimmed_and_length_limited(client, tmp_data):
    _put(tmp_data, _recipe("r1", "Soup"))
    res = client.put("/api/recipes/marks/me/r1/notes", json={"notes": "  less salt next time  "})
    assert res.status_code == 200 and res.json()["notes"] == "less salt next time"
    assert client.put("/api/recipes/marks/me/r1/notes", json={"notes": "x" * 4000}).status_code == 200
    assert client.put("/api/recipes/marks/me/r1/notes", json={"notes": "x" * 4001}).status_code == 422


def test_made_it_and_undo(client, tmp_data):
    _put(tmp_data, _recipe("r1", "Soup"))
    first = client.post("/api/recipes/marks/me/r1/made-it").json()
    assert first["made_count"] == 1 and first["last_made_at"]
    second = client.post("/api/recipes/marks/me/r1/made-it").json()
    assert second["made_count"] == 2
    undone = client.post("/api/recipes/marks/me/r1/made-it/undo").json()
    assert undone["made_count"] == 1 and undone["last_made_at"] == first["last_made_at"]
    cleared = client.post("/api/recipes/marks/me/r1/made-it/undo").json()
    assert cleared["made_count"] == 0 and cleared["last_made_at"] is None
    # undo at zero stays at zero
    assert client.post("/api/recipes/marks/me/r1/made-it/undo").json()["made_count"] == 0


def test_marks_are_per_user(tmp_data):
    store = marks.LocalRecipeMarkStore(root=tmp_data / "recipe_marks")
    marks.set_rating("alice", "me", "r1", 5, store=store)
    assert marks.ratings_for_user("bob", store=store) == {}
    assert marks.ratings_for_user("alice", store=store) == {"me#r1": 5}


def test_shared_and_personal_ids_do_not_collide(tmp_data):
    store = marks.LocalRecipeMarkStore(root=tmp_data / "recipe_marks")
    marks.set_rating("u", "me", "same-id", 1, store=store)
    marks.set_rating("u", "shared", "same-id", 5, store=store)
    assert marks.ratings_for_user("u", store=store) == {"me#same-id": 1, "shared#same-id": 5}


# ---- weights --------------------------------------------------------------


def test_weights_shape():
    assert RATING_ADJUSTMENT[5] > RATING_ADJUSTMENT[4] > 0
    assert RATING_ADJUSTMENT[3] == 0
    assert RATING_ADJUSTMENT[1] < RATING_ADJUSTMENT[2] < 0


def test_rating_reason_text():
    assert rating_reason(None) is None
    assert rating_reason(3) is None
    assert rating_reason(5) == "you rated it 5★ (+12%)"
    assert rating_reason(2) == "you rated it 2★ (−6%)"


def test_exclusion_and_name_search():
    assert is_excluded(0, "Lemon Chicken", "something quick")
    assert not is_excluded(0, "Lemon Chicken", "lemon chicken")
    assert not is_excluded(0, "Lemon Chicken", "user: show me the Lemon Chicken again")
    assert not is_excluded(1, "Lemon Chicken", "dinner")
    assert not is_excluded(None, "Lemon Chicken", "dinner")
    assert is_name_search("Lemon Chicken", "chicken")  # partial name counts
    assert not is_name_search("Lemon Chicken", "ch")  # too short
    assert not is_name_search("Lemon Chicken", None)


# ---- ranking through search() --------------------------------------------


def _search(client, monkeypatch, tmp_data, recipes, scores, **body):
    from app.modules.rag import service as rag_service

    store = _put(tmp_data, *recipes)
    monkeypatch.setattr(rag_service, "get_recipe_store", lambda: store)
    monkeypatch.setattr(
        rag_service,
        "search_recipes",
        lambda *a, **k: [
            {"recipe_id": r.recipe_id, "score": s, "metadata": {}, "document": ""}
            for r, s in zip(recipes, scores)
        ],
    )
    res = client.post("/api/rag/search", json={"include_web": False, "limit": 10, **body})
    assert res.status_code == 200
    return res.json()


def test_five_star_outranks_unrated_with_reason(client, monkeypatch, tmp_data):
    plain, loved = _recipe("plain", "Plain Pasta"), _recipe("loved", "Loved Stew")
    # The unrated recipe is the better semantic match; the rating overturns it.
    marks.set_rating(USER, "me", "loved", 5)
    data = _search(client, monkeypatch, tmp_data, [plain, loved], [0.60, 0.55])
    titles = [h["recipe"]["title"] for h in data["results"]]
    assert titles == ["Loved Stew", "Plain Pasta"]
    assert "you rated it 5★ (+12%)" in data["results"][0]["reason"]
    assert "rated" not in data["results"][1]["reason"]


def test_low_rating_demotes_and_unrated_equals_three(client, monkeypatch, tmp_data):
    a, b, c = _recipe("a", "Alpha"), _recipe("b", "Bravo"), _recipe("c", "Charlie")
    marks.set_rating(USER, "me", "a", 1)
    marks.set_rating(USER, "me", "c", 3)
    data = _search(client, monkeypatch, tmp_data, [a, b, c], [0.70, 0.62, 0.62])
    assert data["results"][-1]["recipe"]["title"] == "Alpha"
    by_title = {h["recipe"]["title"]: h["score"] for h in data["results"]}
    assert by_title["Bravo"] == by_title["Charlie"]  # 3 stars == unrated


def test_five_star_still_beats_unrated_at_score_cap(client, monkeypatch, tmp_data):
    plain, loved = _recipe("plain", "Plain Pasta"), _recipe("loved", "Loved Stew")
    marks.set_rating(USER, "me", "loved", 5)
    data = _search(client, monkeypatch, tmp_data, [plain, loved], [0.98, 0.97])
    assert data["results"][0]["recipe"]["title"] == "Loved Stew"


def test_zero_star_excluded_from_recommendations(client, monkeypatch, tmp_data):
    ok, nope = _recipe("ok", "Okay Soup"), _recipe("nope", "Nope Casserole")
    marks.set_rating(USER, "me", "nope", 0)
    data = _search(client, monkeypatch, tmp_data, [ok, nope], [0.60, 0.95], query="dinner ideas")
    assert [h["recipe"]["title"] for h in data["results"]] == ["Okay Soup"]
    assert any("not for me" in a.get("message", "") for a in data["activity"])


def test_zero_star_returned_when_searched_by_name(client, monkeypatch, tmp_data):
    ok, nope = _recipe("ok", "Okay Soup"), _recipe("nope", "Nope Casserole")
    marks.set_rating(USER, "me", "nope", 0)
    data = _search(client, monkeypatch, tmp_data, [ok, nope], [0.60, 0.95], query="nope casserole")
    assert "Nope Casserole" in [h["recipe"]["title"] for h in data["results"]]
