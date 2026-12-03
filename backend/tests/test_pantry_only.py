"""Find's "only recipes I can make with my pantry" filter. No Chroma, no LLM."""

from __future__ import annotations

import pytest

from app.modules import pantry
from app.modules.pantry_match import (
    STAPLE_INGREDIENTS,
    is_optional,
    is_staple,
    pantry_ingredient_ids,
    recipe_pantry_coverage,
)
from app.modules.recipes import marks
from app.modules.recipes.schemas import Ingredient, IngredientAlternative, Recipe
from app.modules.recipes.shared_library import SHARED_USER_ID
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"


def ing(name, **kw):
    return Ingredient(name=name, **kw)


def recipe(rid, title, names, *, owner=USER, allergens=(), **kw):
    ingredients = [n if isinstance(n, Ingredient) else ing(n) for n in names]
    return Recipe(user_id=owner, recipe_id=rid, source="upload", title=title, ingredients=ingredients,
                  ingredient_keywords=[i.name for i in ingredients], allergens=list(allergens), **kw)


def coverage(r, *pantry_names):
    items = [{"name": n} for n in pantry_names]
    return recipe_pantry_coverage(r, items, pantry_ingredient_ids(items))


# ---- coverage maths ---------------------------------------------------------------


def test_coverage_counts_each_needed_ingredient_once():
    r = recipe("r", "Omelet", ["eggs", "cheddar cheese", "parsley", "eggs"])
    c = coverage(r, "eggs", "cheddar cheese")
    assert c.needed == ["eggs", "cheddar cheese", "parsley"]
    assert c.have == ["eggs", "cheddar cheese"] and c.missing == ["parsley"]
    assert c.fraction == pytest.approx(2 / 3) and not c.has_everything


def test_everything_in_the_pantry_means_nothing_missing():
    c = coverage(recipe("r", "Toast", ["bread", "jam"]), "bread", "jam")
    assert c.has_everything and c.missing == [] and c.fraction == 1.0


def test_coverage_uses_the_same_matching_as_the_rest_of_find():
    c = coverage(recipe("r", "Stir fry", ["green onions", "garlic"]), "scallion", "Garlic")
    assert c.has_everything and c.have == ["green onions", "garlic"]  # "scallion" is an alias of green onion


def test_an_alternative_in_the_pantry_covers_the_ingredient():
    r = recipe("r", "Cake", [ing("butter substitute", alternatives=[IngredientAlternative(name="margarine")])])
    assert coverage(r, "margarine").has_everything
    assert not coverage(r, "lard").has_everything


# ---- staples & optional ---------------------------------------------------------------


@pytest.mark.parametrize("name", [
    "salt", "kosher salt", "freshly ground black pepper", "salt and pepper", "water", "ice water", "olive oil",
    "extra virgin olive oil", "vegetable oil", "canola oil", "cooking oil", "unsalted butter", "softened butter",
    "sugar", "granulated sugar", "flour", "all-purpose flour", "all purpose flour",
])
def test_staples_are_recognized(name):
    assert is_staple(name), name


@pytest.mark.parametrize("name", [
    "peanut butter", "brown sugar", "flour tortillas", "salt pork", "pepper jack cheese", "red pepper flakes",
    "coconut water", "sesame oil", "bread flour", "powdered sugar", "butter beans", "chicken",
])
def test_compound_ingredients_are_not_staples(name):
    assert not is_staple(name), name


def test_the_staple_list_is_a_named_constant_with_the_agreed_items():
    assert {"salt", "pepper", "water", "cooking oil", "olive oil", "butter", "sugar", "flour"} <= STAPLE_INGREDIENTS


def test_staples_are_ignored_not_missing():
    r = recipe("r", "Pasta", ["pasta", "salt", "olive oil", "black pepper", "butter", "garlic"])
    c = coverage(r, "pasta", "garlic")
    assert c.has_everything and c.needed == ["pasta", "garlic"]
    assert set(c.ignored) == {"salt", "olive oil", "black pepper", "butter"}


@pytest.mark.parametrize("name,prep", [("parsley, optional", None), ("fresh basil", "optional"), ("chives for garnish", None)])
def test_optional_ingredients_are_ignored(name, prep):
    assert is_optional(ing(name, preparation=prep))
    r = recipe("r", "Soup", ["potatoes", ing(name, preparation=prep)])
    assert coverage(r, "potatoes").has_everything


def test_a_recipe_with_no_ingredients_is_unknown_not_complete():
    assert not recipe_pantry_coverage(recipe("r", "Mystery", []), [], {}).known
    assert not recipe_pantry_coverage(recipe("r", "Mystery", []), [], {}).has_everything


# ---- through search -----------------------------------------------------------------------


@pytest.fixture()
def world(client, tmp_data, monkeypatch):
    """Own recipes + shared Thyme library recipes, searchable without Chroma."""
    from app.modules.rag import service as rag_service

    store = LocalRecipeStore(root=tmp_data / "recipes")
    monkeypatch.setattr(rag_service, "get_recipe_store", lambda: store)
    index = {USER: [], SHARED_USER_ID: []}

    def fake_search(owner, **kwargs):
        return [{"recipe_id": r.recipe_id, "score": 0.9 - i * 0.01, "metadata": {}, "document": ""}
                for i, r in enumerate(index[owner])]

    monkeypatch.setattr(rag_service, "search_recipes", fake_search)

    def add(r):
        store.put(r)
        index[r.user_id].append(r)
        return r

    def find(**body):
        res = client.post("/api/rag/search", json={"include_web": False, "limit": 20, "pantry_only": True, **body})
        assert res.status_code == 200
        return res.json()

    return type("World", (), {"add": staticmethod(add), "find": staticmethod(find), "store": store})


def titles(data):
    return [h["recipe"]["title"] for h in data["results"]]


def test_only_what_the_pantry_covers_is_returned_with_status_lines(client, world):
    for n in ["eggs", "cheddar cheese", "bread", "parsley"]:
        pantry.add_item(USER, n)
    world.add(recipe("full", "Cheese omelet", ["eggs", "cheddar cheese", "salt", "butter"]))
    world.add(recipe("short1", "Herb omelet", ["eggs", "cheddar cheese", "parsley", "chives", "tarragon"]))
    world.add(recipe("short2", "Frittata", ["eggs", "spinach"]))
    data = world.find()
    assert titles(data) == ["Cheese omelet"]
    assert data["results"][0]["pantry_missing"] == []  # "You have everything"


def test_the_missing_items_limit(client, world):
    for n in ["eggs", "cheddar cheese"]:
        pantry.add_item(USER, n)
    world.add(recipe("zero", "Cheese omelet", ["eggs", "cheddar cheese"]))
    world.add(recipe("one", "Spinach omelet", ["eggs", "cheddar cheese", "spinach"]))
    world.add(recipe("two", "Herb omelet", ["eggs", "cheddar cheese", "parsley", "chives"]))
    world.add(recipe("three", "Big omelet", ["eggs", "cheddar cheese", "parsley", "chives", "ham"]))
    assert titles(world.find()) == ["Cheese omelet"]
    assert titles(world.find(pantry_missing_max=0)) == ["Cheese omelet"]
    one = world.find(pantry_missing_max=1)
    assert titles(one) == ["Cheese omelet", "Spinach omelet"]
    assert {h["recipe"]["title"]: h["pantry_missing"] for h in one["results"]}["Spinach omelet"] == ["spinach"]
    two = world.find(pantry_missing_max=2)
    assert titles(two) == ["Cheese omelet", "Spinach omelet", "Herb omelet"]
    assert world.find(pantry_missing_max=3 - 1)["results"][2]["pantry_missing"] == ["parsley", "chives"]


def test_missing_max_is_limited_to_two(client):
    res = client.post("/api/rag/search", json={"include_web": False, "pantry_only": True, "pantry_missing_max": 3})
    assert res.status_code == 422


def test_an_empty_pantry_says_so_and_returns_nothing(client, world):
    world.add(recipe("r", "Toast", ["bread"]))
    data = world.find()
    assert data["pantry_empty"] is True and data["results"] == []
    # with the filter off, the same search is unaffected
    off = client.post("/api/rag/search", json={"include_web": False}).json()
    assert off["pantry_empty"] is False and [h["recipe"]["title"] for h in off["results"]] == ["Toast"]
    assert off["results"][0]["pantry_missing"] is None


def test_works_for_my_recipes_and_thyme_library_recipes_together(client, world):
    pantry.add_item(USER, "eggs")
    pantry.add_item(USER, "rice")
    world.add(recipe("mine", "My egg rice", ["eggs", "rice"]))
    world.add(recipe("thyme-1", "Library egg rice", ["eggs", "rice"], owner=SHARED_USER_ID))
    world.add(recipe("thyme-2", "Library curry", ["rice", "curry paste"], owner=SHARED_USER_ID))
    data = world.find()
    assert sorted(titles(data)) == ["Library egg rice", "My egg rice"]
    assert {h["recipe_owner"] for h in data["results"]} == {"me", "shared"}


def test_still_honors_allergens_excludes_and_not_for_me(client, world):
    from app.modules.settings.store import get_store

    for n in ["eggs", "peanuts", "rice", "cilantro"]:
        pantry.add_item(USER, n)
    world.add(recipe("ok", "Egg rice", ["eggs", "rice"]))
    world.add(recipe("nut", "Peanut rice", ["peanuts", "rice"], allergens=["peanut"]))
    world.add(recipe("cil", "Cilantro rice", ["cilantro", "rice"]))
    world.add(recipe("nope", "Plain rice", ["rice"]))
    marks.set_rating(USER, "me", "nope", 0)
    store = get_store()
    settings = store.get(USER)
    settings.allergies = ["peanut"]
    store.save(settings)
    data = world.find(exclude_ingredients=["cilantro"])
    assert titles(data) == ["Egg rice"]


def test_ratings_still_order_the_results(client, world):
    for n in ["eggs", "rice"]:
        pantry.add_item(USER, n)
    world.add(recipe("a", "Plain egg rice", ["eggs", "rice"]))
    world.add(recipe("b", "Loved egg rice", ["eggs", "rice"]))
    marks.set_rating(USER, "me", "b", 5)
    assert titles(world.find())[0] == "Loved egg rice"


def test_a_recipe_without_ingredients_is_never_vouched_for(client, world):
    pantry.add_item(USER, "eggs")
    world.add(recipe("empty", "Mystery dish", []))
    assert world.find(pantry_missing_max=2)["results"] == []
