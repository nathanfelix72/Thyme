"""Home's "You might like": nearest neighbours of liked recipes, exclusions, and the fallback."""

from __future__ import annotations

from datetime import date

import pytest

from app.modules.recipes import marks, recommendations
from app.modules.recipes.schemas import DerivedFrom, Ingredient, Recipe
from app.modules.recipes.shared_library import SHARED_USER_ID
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"


def make(rid, title, *, owner=SHARED_USER_ID, allergens=(), ingredients=("water",), **kw):
    return Recipe(user_id=owner, recipe_id=rid, source="upload", title=title, allergens=list(allergens),
                  ingredients=[Ingredient(name=i) for i in ingredients], ingredient_keywords=list(ingredients), **kw)


@pytest.fixture()
def store(tmp_data):
    return LocalRecipeStore(root=tmp_data / "recipes")


def lib(store, *titles, **kw):
    """Thyme library recipes thyme-<title>."""
    recipes = [make(f"thyme-{t}", t, **kw) for t in titles]
    for r in recipes:
        store.put(r)
    return recipes


def neighbors_table(table):
    """A stand-in for the embedding index: the liked recipe's title -> its neighbours, best first."""
    def fake(text):
        title = text.splitlines()[0]
        return [(f"thyme-{t}", 0.9 - i * 0.01) for i, t in enumerate(table.get(title, []))]
    return fake


def ids(result):
    return [p.recipe_id for p in result.picks]


def go(store, table, **kw):
    return recommendations.recommend(USER, store=store, neighbors=neighbors_table(table), **kw)


# ---- similar picks --------------------------------------------------------------------


def test_picks_come_from_neighbours_of_liked_recipes_with_a_reason(store):
    lib(store, "Zuppa Toscana", "Potato Soup", "Sausage Stew", "Brownies")
    marks.set_rating(USER, "shared", "thyme-Zuppa Toscana", 5)
    result = go(store, {"Zuppa Toscana": ["Zuppa Toscana", "Potato Soup", "Sausage Stew"]})
    assert result.mode == "similar" and result.heading == "You might like" and result.nudge is None
    assert ids(result) == ["thyme-Potato Soup", "thyme-Sausage Stew"]  # the liked recipe itself is not suggested
    assert {p.reason for p in result.picks} == {"Because you liked Zuppa Toscana"}
    assert all(p.recipe_owner == "shared" for p in result.picks)


def test_four_and_five_stars_count_three_does_not(store):
    lib(store, "A", "B", "C", "D")
    marks.set_rating(USER, "shared", "thyme-A", 4)
    marks.set_rating(USER, "shared", "thyme-B", 3)
    result = go(store, {"A": ["C"], "B": ["D"]})
    assert ids(result) == ["thyme-C"]


def test_a_liked_recipe_of_my_own_seeds_picks_too(store):
    lib(store, "Lentil Soup")
    store.put(make("mine1", "Grandma's Chili", owner=USER))
    marks.set_rating(USER, "me", "mine1", 5)
    result = go(store, {"Grandma's Chili": ["Lentil Soup"]})
    assert ids(result) == ["thyme-Lentil Soup"] and result.picks[0].reason == "Because you liked Grandma's Chili"


def test_lists_are_merged_round_robin_and_deduplicated_and_capped(store):
    lib(store, "A", "B", "x1", "x2", "x3", "x4", "x5", "x6", "w1")
    marks.set_rating(USER, "shared", "thyme-A", 5)
    marks.set_rating(USER, "shared", "thyme-B", 4)
    result = go(store, {"A": ["x1", "x2", "x3", "x4", "x5", "x6"], "B": ["x1", "w1"]})
    assert ids(result) == ["thyme-x1", "thyme-w1", "thyme-x2", "thyme-x3", "thyme-x4", "thyme-x5"]  # x1 once; capped at 6
    reasons = {p.recipe_id: p.reason for p in result.picks}
    assert reasons["thyme-x1"] == "Because you liked A" and reasons["thyme-w1"] == "Because you liked B"
    assert len(set(ids(result))) == len(result.picks) <= 6


# ---- exclusions -----------------------------------------------------------------------------


def test_already_rated_and_not_for_me_recipes_are_never_suggested(store):
    lib(store, "Seed", "Rated3", "Rated1", "NotForMe", "Fresh")
    marks.set_rating(USER, "shared", "thyme-Seed", 5)
    marks.set_rating(USER, "shared", "thyme-Rated3", 3)
    marks.set_rating(USER, "shared", "thyme-Rated1", 1)
    marks.set_rating(USER, "shared", "thyme-NotForMe", 0)
    assert ids(go(store, {"Seed": ["Rated3", "Rated1", "NotForMe", "Fresh"]})) == ["thyme-Fresh"]


def test_recipes_i_already_have_a_copy_of_are_skipped(store):
    lib(store, "Seed", "Copied", "SameName", "Fresh")
    store.put(make("copy-1", "Copied (my version)", owner=USER, derived_from=DerivedFrom(recipe_id="thyme-Copied")))
    store.put(make("mine-2", "samename", owner=USER))  # starter copy without a link: same title
    marks.set_rating(USER, "shared", "thyme-Seed", 5)
    assert ids(go(store, {"Seed": ["Copied", "SameName", "Fresh"]})) == ["thyme-Fresh"]


def test_allergens_and_always_exclude_are_respected(store):
    from app.modules.settings.store import get_store

    lib(store, "Seed", "Fresh")
    store.put(make("thyme-Nutty", "Nutty", allergens=["peanut"], ingredients=["peanuts"]))
    store.put(make("thyme-Cilantro", "Cilantro Rice", ingredients=["rice", "cilantro"]))
    marks.set_rating(USER, "shared", "thyme-Seed", 5)
    settings = get_store().get(USER)
    settings.allergies = ["peanut"]
    settings.always_exclude_ingredients = ["cilantro"]
    get_store().save(settings)
    assert ids(go(store, {"Seed": ["Nutty", "Cilantro", "Fresh"]})) == ["thyme-Fresh"]


# ---- fallback ---------------------------------------------------------------------------------


def test_without_liked_recipes_it_shows_the_top_community_rated_and_nudges(store):
    lib(store, "Best", "Good", "Meh", "Unrated")
    for who, rid, stars in [("u1", "Best", 5), ("u2", "Best", 5), ("u1", "Good", 4), ("u2", "Meh", 2)]:
        marks.set_rating(who, "shared", f"thyme-{rid}", stars)
    result = go(store, {}, today=date(2030, 1, 1))
    assert result.mode == "popular" and result.heading == "Popular in the Thyme library"
    assert result.nudge == "Rate recipes to get picks just for you."
    assert ids(result)[:2] == ["thyme-Best", "thyme-Good"]  # best average first
    assert "thyme-Meh" in ids(result) and result.picks[0].reason == "Rated 5.0★ by 2 cooks"  # sample fills the rest
    assert result.picks[0].community_avg == 5.0 and result.picks[0].community_count == 2


def test_the_fallback_uses_a_varied_sample_when_nobody_has_rated(store):
    for i in range(10):
        store.put(make(f"thyme-s{i}", f"Soup {i}", dish_type="soup"))
    for i in range(10):
        store.put(make(f"thyme-d{i}", f"Dessert {i}", dish_type="dessert"))
    result = go(store, {}, today=date(2030, 1, 1))
    assert result.mode == "popular" and len(result.picks) == 6
    kinds = {p.dish_type for p in result.picks}
    assert kinds == {"soup", "dessert"}  # not six soups
    assert {p.reason for p in result.picks} == {"A pick from the Thyme library"}
    again = go(store, {}, today=date(2030, 1, 1))
    assert ids(again) == ids(result)  # stable within a day


def test_the_fallback_also_respects_exclusions(store):
    lib(store, "Rated", "Fresh")
    store.put(make("thyme-Nutty", "Nutty", allergens=["peanut"]))
    marks.set_rating(USER, "shared", "thyme-Rated", 3)  # rated, but not liked
    from app.modules.settings.store import get_store

    settings = get_store().get(USER)
    settings.allergies = ["peanut"]
    get_store().save(settings)
    assert ids(go(store, {}, today=date(2030, 1, 1))) == ["thyme-Fresh"]


def test_liked_recipes_with_nothing_left_after_filtering_fall_back(store):
    lib(store, "Seed", "Only", "Other")
    marks.set_rating(USER, "shared", "thyme-Seed", 5)
    marks.set_rating(USER, "shared", "thyme-Only", 2)  # the only neighbour was already rated
    result = go(store, {"Seed": ["Only"]}, today=date(2030, 1, 1))
    assert result.mode == "popular" and ids(result) == ["thyme-Other"]


def test_an_empty_library_gives_an_empty_list_not_an_error(store):
    result = go(store, {})
    assert result.mode == "popular" and result.picks == []


# ---- the endpoint ----------------------------------------------------------------------------


def test_endpoint(client, monkeypatch):
    from app.modules.recipes.store import get_recipe_store

    real = get_recipe_store()
    for r in lib(real, "Seed", "Neighbor"):
        pass
    marks.set_rating(USER, "shared", "thyme-Seed", 5)
    monkeypatch.setattr(recommendations, "_shared_neighbors", lambda text: [("thyme-Neighbor", 0.8), ("thyme-Seed", 1.0)])
    body = client.get("/api/recipes/shared/recommendations").json()
    assert body["mode"] == "similar" and body["heading"] == "You might like"
    assert [p["recipe_id"] for p in body["picks"]] == ["thyme-Neighbor"]
    assert body["picks"][0]["reason"] == "Because you liked Seed" and body["picks"][0]["recipe_owner"] == "shared"
