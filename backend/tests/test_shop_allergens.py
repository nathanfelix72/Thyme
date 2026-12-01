"""Allergies saved on the Preferences tab must reach the shopping agent."""

from __future__ import annotations

import pytest
import test_shop_agent as agent_tests
import test_shop_api as api_tests
from langchain_core.messages import SystemMessage
from test_shop_agent import NO_MATCH, calls, kroger, propose, search  # noqa: F401
from test_shop_api import A, B, C, act, add, begin, fetch, post, world  # noqa: F401

from app.modules.settings.store import get_store
from app.modules.shop import runs
from app.modules.shop.allergens import allergen_hits, allergens_in


@pytest.mark.parametrize(
    ("name", "allergen"),
    [
        ("Unsalted Butter Sticks", "dairy"),
        ("Half & Half", "dairy"),
        ("Creamy Tomato Soup", "dairy"),
        ("Large Eggs", "egg"),
        ("Anchovies", "fish"),
        ("Fish Sticks", "fish"),
        ("Worcestershire Sauce", "fish"),
        ("Calamari Rings", "shellfish"),
        ("Planters Mixed Nuts", "tree_nut"),
        ("Planters Mixed Nuts", "peanut"),
        ("Pine Nuts", "tree_nut"),
        ("Almond Butter", "tree_nut"),
        ("Jif Creamy Peanut Butter", "peanut"),
        ("Wheat Thins", "wheat"),
        ("Panko", "wheat"),
        ("Kikkoman Soy Sauce", "wheat"),
        ("Kikkoman Soy Sauce", "soy"),
        ("Hummus", "sesame"),
    ],
)
def test_finds(name, allergen):
    assert allergen in allergens_in(name)


@pytest.mark.parametrize(
    ("name", "allergen"),
    [
        ("Eggplant", "egg"),
        ("Butternut Squash", "dairy"),
        ("Butternut Squash", "tree_nut"),
        ("Cilantro Bunch", "wheat"),
        ("Cilantro Bunches", "wheat"),
        ("Butter Lettuce", "dairy"),
        ("Jif Creamy Peanut Butter", "dairy"),
        ("Almond Butter", "dairy"),
        ("Water Chestnuts", "tree_nut"),
        ("Coconut Milk", "dairy"),
        ("Nutmeg", "tree_nut"),
    ],
)
def test_ignores_lookalikes(name, allergen):
    assert allergen not in allergens_in(name)


@pytest.mark.parametrize(
    ("name", "flagged"),
    [
        ("All Purpose Flour", True),
        ("Barilla Spaghetti", True),
        ("Gluten Free All Purpose Flour", False),
        ("King Arthur Gluten-Free Flour", False),
        ("Barilla Gluten Free Spaghetti", False),
        ("Gluten Free Tamari Soy Sauce", False),
        ("Gluten Free Buckwheat Flour", False),
        ("Gluten Free Wheat Free Bread", False),
        ("Gluten Free Wheat Starch Flour", True),
        ("Gluten Free Barley Crackers", True),
        ("Not Gluten Free Bread", True),
        ("Reduced Gluten Bread", True),
        ("Wheat Free Rye Bread", True),
        ("Vital Wheat Gluten", True),
    ],
)
def test_gluten_free_is_not_wheat(name, flagged):
    assert ("wheat" in allergens_in(name)) is flagged


def test_gluten_free_hides_no_other_allergen():
    assert {"soy"} <= allergens_in("Gluten Free Soy Sauce")
    assert {"dairy", "egg"} <= allergens_in("Gluten Free Cake with Butter and Egg")
    assert "tree_nut" in allergens_in("Gluten Free Almond Flour")


def test_agent_may_propose_gluten_free_but_not_wheat(kroger, monkeypatch):  # noqa: F811
    wheat = agent_tests.product(A, "All Purpose Flour")
    safe = agent_tests.product(B, "Gluten Free Flour")
    monkeypatch.setattr(agent_tests, "CATALOG", [wheat, safe])
    result, model, _ = agent_tests.run(
        search("flour"), propose(A, []), propose(B, []), allergies=["wheat"]
    )
    assert any("Wheat" in e for e in agent_tests.errors(result))
    assert result["product"]["upc"] == B
    assert "gluten free flour" in model.prompts[0][0].content


@pytest.mark.parametrize(
    ("name", "allergen"),
    [
        ("Dairy Free Cheese", "dairy"),
        ("Dairy-Free Butter", "dairy"),
        ("Milk Free Chocolate", "dairy"),
        ("Egg Free Mayonnaise", "egg"),
        ("Eggs-Free Mayo", "egg"),
        ("Fish Free Tuna", "fish"),
        ("Shellfish Free Shrimp", "shellfish"),
        ("Seafood Free Crab", "shellfish"),
        ("Tree Nut Free Granola", "tree_nut"),
        ("Nut Free Granola", "tree_nut"),
        ("Nut Free Granola", "peanut"),
        ("Peanut Free Trail Mix", "peanut"),
        ("Wheat Free Bread", "wheat"),
        ("Soy Free Teriyaki Sauce", "soy"),
        ("Sesame Free Hummus", "sesame"),
        ("Almond Free Cookies", "tree_nut"),
        ("Gluten & Dairy Free Cheese Pizza", "dairy"),
        ("Gluten & Dairy Free Cheese Pizza", "wheat"),
        ("Dairy, Egg, and Nut Free Cookies", "egg"),
        ("Dairy/Soy Free Cheese", "soy"),
    ],
)
def test_free_of_it_is_not_flagged_for_it(name, allergen):
    assert allergen not in allergens_in(name)


@pytest.mark.parametrize(
    ("name", "allergen"),
    [
        # "free" that says nothing about the allergen
        ("Large Eggs Free Range", "egg"),
        ("Cage Free Eggs", "egg"),
        ("Egg-Land's Best Free Range Eggs", "egg"),
        ("Fat Free Milk", "dairy"),
        ("Sugar Free Chocolate Pudding", "dairy"),
        ("Hormone Free Whole Milk", "dairy"),
        ("Lactose Free Milk", "dairy"),
        ("Lactose Free Spread", "dairy"),
        ("Lactose Free Ice Cream", "dairy"),
        # free of something else
        ("Dairy Free Almond Milk", "tree_nut"),
        ("Soy Milk Dairy Free", "soy"),
        ("Peanut Butter Gluten Free", "peanut"),
        ("Peanut, Gluten Free Bar", "peanut"),
        ("Fish & Gluten Free Chips", "fish"),
        ("Peanut Free Mixed Nuts", "tree_nut"),
        ("Tree Nut Free Peanuts", "peanut"),
        ("Almond Free Cashew Mix", "tree_nut"),
        ("Egg Free Pasta", "wheat"),
        # not really the claim
        ("Not Dairy Free Cheese", "dairy"),
        ("Dairy Free Friendly Cheese", "dairy"),
        ("butter or dairy free butter", "dairy"),
        ("cheese, dairy free if needed", "dairy"),
        ("Dairy Free Chocolate May Contain Milk", "dairy"),
    ],
)
def test_other_uses_of_free_still_flag(name, allergen):
    assert allergen in allergens_in(name)


def test_agent_may_propose_dairy_free(kroger, monkeypatch):  # noqa: F811
    cheese = agent_tests.product(A, "Cheddar Cheese")
    free = agent_tests.product(B, "Dairy Free Cheddar Cheese")
    monkeypatch.setattr(agent_tests, "CATALOG", [cheese, free])
    result, _, _ = agent_tests.run(
        search("cheese"), propose(A, []), propose(B, []), allergies=["dairy"]
    )
    assert len(agent_tests.errors(result)) == 1
    assert result["product"]["upc"] == B


def test_picker_believes_free_over_the_catalog(world, monkeypatch):  # noqa: F811
    from app.modules.shop import order_router

    monkeypatch.setattr(
        order_router, "load_ingredient_table", lambda: {"x": {"allergens": ["dairy"]}}
    )
    save("dairy")
    rows = [{"name": "dairy free cheese", "ingredient_id": "x"}]
    res = post(world, "/allergy-check", {"ingredients": rows}).json()
    assert res["hits"] == [[]]


def test_only_the_persons_own_allergens_count():
    assert allergen_hits("Salted Butter", ["peanut"]) == []
    assert allergen_hits("Salted Butter", ["peanut", "dairy"]) == ["Dairy"]


def test_agent_cannot_propose_an_allergen(kroger):  # noqa: F811
    result, model, _ = agent_tests.run(
        search(), propose(agent_tests.NUT), NO_MATCH, allergies=["peanut"]
    )
    assert any("allergen 'Peanut'" in e for e in agent_tests.errors(result))
    assert result["product"] is None
    assert agent_tests.NUT not in [p["upc"] for p in result["alternatives"]]
    prompt = model.prompts[0][0]
    assert isinstance(prompt, SystemMessage) and "ALLERGIC to: Peanut" in prompt.content


def test_agent_sees_allergies_and_flags(kroger):  # noqa: F811
    _, model, _ = agent_tests.run(
        calls(("get_user_preferences", {})), search(), NO_MATCH, allergies=["peanut"]
    )
    # Not the system prompt, which mentions these names itself.
    seen = str([m.content for m in model.prompts[-1] if m.type == "tool"])
    assert '"allergies": ["Peanut"]' in seen
    assert "may_contain_allergens" in seen


def test_prompt_is_unchanged_without_allergies(kroger):  # noqa: F811
    _, model, _ = agent_tests.run(NO_MATCH)
    assert model.prompts[0][0].content == agent_tests.shop.SYSTEM_PROMPT


def save(*allergies):
    settings = get_store().get("alice")
    settings.allergies = list(allergies)
    get_store().save(settings)


def test_allergies_come_from_settings_not_the_request(world):  # noqa: F811
    save("peanut")
    run = begin(world, allergies=[])
    assert runs.get_run_store().get("alice", run["id"]).context.allergies == ["peanut"]


def test_agent_pick_is_blocked_end_to_end(world):  # noqa: F811
    save("dairy")
    world.catalog[A] = api_tests.product(A, name="Heavy Cream")
    item = fetch(world, begin(world)).json()["items"][0]
    assert item["product"] is None
    assert A not in [p["upc"] for p in item["alternatives"]]


def test_own_search_warns(world):  # noqa: F811
    save("dairy")
    world.catalog[C] = api_tests.product(C, name="Salted Butter")
    [found] = act(world, begin(world), "search", term="other").json()["products"]
    assert found["allergens"] == ["Dairy"]


def test_allergy_added_after_approval_stops_the_add_once(world):  # noqa: F811
    world.catalog[A] = api_tests.product(A, name="Heavy Cream")
    run = begin(world)
    act(world, run, "approve")
    save("dairy")
    assert fetch(world, run).json()["items"][0]["product"]["allergens"] == ["Dairy"]
    res = add(world, run).json()
    assert (res["added"], res["sent_back"], world.carts) == (0, 1, [])
    assert "Dairy" in res["run"]["items"][0]["note"]
    # Warned, so the person may still decide to buy it.
    act(world, run, "approve")
    assert add(world, run).json()["added"] == 1


def test_renamed_product_is_sent_back(world):  # noqa: F811
    save("dairy")
    run = begin(world)
    act(world, run, "approve")
    world.catalog[A] = api_tests.product(A, name="Butter")
    assert add(world, run).json()["sent_back"] == 1
    assert world.carts == []


def test_failed_lookup_does_not_count_as_a_warning(world):  # noqa: F811
    world.catalog[A] = api_tests.product(A, name="Heavy Cream")
    run = begin(world)
    act(world, run, "approve")
    save("dairy")
    world.lookup_error = api_tests.KrogerError("down")
    assert add(world, run).status_code == 502
    world.lookup_error = None
    assert add(world, run).json()["sent_back"] == 1


def test_retry_uses_current_allergies(world):  # noqa: F811
    world.catalog[B] = api_tests.product(B, name="Heavy Cream")
    run = begin(world)
    save("dairy")
    act(world, run, "retry", note="the other brand")
    item = fetch(world, run).json()["items"][0]
    assert (item["product"] or {}).get("upc") != B


def test_run_saved_before_allergies_existed(world):  # noqa: F811
    run = begin(world)
    store = runs.get_run_store()
    with store._tx() as db:
        db.execute("UPDATE runs SET context = json_remove(context, '$.allergies')")
    assert store.get("alice", run["id"]).context.allergies == []
    assert fetch(world, run).status_code == 200


def test_picker_check_uses_names_and_catalog(world, monkeypatch):  # noqa: F811
    from app.modules.shop import order_router

    monkeypatch.setattr(
        order_router, "load_ingredient_table", lambda: {"x": {"allergens": ["dairy"]}}
    )
    save("dairy")
    rows = [
        {"name": "butter"},
        {"name": "rice"},
        {"name": "mystery", "ingredient_id": "x"},
    ]
    res = post(world, "/allergy-check", {"ingredients": rows}).json()
    assert res == {"allergies": ["Dairy"], "hits": [["Dairy"], [], ["Dairy"]]}
