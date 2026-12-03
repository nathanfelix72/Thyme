"""The structured fast path: complete schema.org Recipe JSON is built directly, with no AI.
Every "no AI" test makes ANY model call fail loudly, and also counts the calls."""

from __future__ import annotations

import json
import time

import pytest

from app.modules.recipes import converters, normalize, structured
from app.modules.recipes import smart_import as si
from test_add_recipes import ENDPOINT, start, wait  # noqa: F401
from test_smart_import import make_zip, pipeline  # noqa: F401  (fixture)

USER = "local-dev"

FULL = {
    "@context": "https://schema.org",
    "@type": "Recipe",
    "name": "Pumpkin Cookies",
    "description": "Soft & spiced.",
    "image": "https://img.example.com/pumpkin.jpg",
    "url": "https://food.example.com/pumpkin-cookies",
    "recipeYield": "24 cookies",
    "prepTime": "PT15M",
    "cookTime": "PT1H15M",
    "recipeCategory": "Dessert",
    "recipeCuisine": ["American"],
    "keywords": "Fall, cookies ,  Easy",
    "recipeIngredient": ["2 cups flour", "1 cup pumpkin puree", "a pinch of zzyzx"],
    "recipeInstructions": [
        {"@type": "HowToStep", "text": "Mix."},
        {"@type": "HowToSection", "name": "Notes", "itemListElement": [{"@type": "HowToStep", "text": "Keeps 3 days."}]},
    ],
}


@pytest.fixture()
def no_llm(monkeypatch, pipeline):  # noqa: F811
    """Any attempt to reach a model (segmentation, field extraction, ingredient AI) fails the test."""
    from app.modules.ingredients import service as ingredient_service
    from app.modules.recipes import service

    calls: list[str] = []

    def boom(name):
        def fail(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"the AI must not be called ({name})")

        return fail

    for target, attr in [
        (normalize, "invoke_structured"),
        (normalize, "_invoke_json"),
        (normalize, "_user_model"),
        (service, "normalize_document"),
        (ingredient_service, "ensure_ai_ingredient"),
        (ingredient_service, "resolve_with_agent"),
    ]:
        monkeypatch.setattr(target, attr, boom(attr))
    return calls


def test_the_no_ai_guard_really_trips_and_counts(no_llm):
    """Proves the other tests mean something: touching a model fails loudly AND is recorded."""
    normalize.normalize_document("u", "Soup\n1 onion\nSimmer.")  # the old path would reach for the model
    assert no_llm, "the guard did not notice a model call"


def build(node):
    found = structured.from_jsonld(node)
    assert found is not None
    return structured.build_recipe(USER, found, "r.json")


# ---- the mapping --------------------------------------------------------------


def test_every_field_is_mapped_without_ai(no_llm):
    r = build(FULL)
    assert r.title == "Pumpkin Cookies" and r.source == "upload" and r.source_doc == "r.json"
    assert r.servings == 24 and r.total_time_minutes == 90  # prep 15 + cook 75
    assert r.cuisine == "american" and r.image_url == "https://img.example.com/pumpkin.jpg"
    assert r.source_url == "https://food.example.com/pumpkin-cookies"
    assert r.tags == ["fall", "cookies", "easy", "dessert"]  # keywords split + category, lowercased
    assert r.dish_type is None and r.dish_type_user is None  # the keyword / tag picker handles the sticker
    assert r.steps == ["Mix.", "Notes:", "Keeps 3 days."]  # section name as a heading entry
    assert "Soft & spiced." in r.raw_text and "Servings: 24 cookies" in r.raw_text and "Prep time: 15 minutes" in r.raw_text
    assert no_llm == []


def test_ingredient_lines_are_verbatim_and_matched_deterministically(no_llm):
    r = build(FULL)
    assert [i.name for i in r.ingredients] == ["flour", "pumpkin puree", "a pinch of zzyzx"]
    assert [i.ingredient_id for i in r.ingredients] == ["all_purpose_flour", "pumpkin_puree", None]
    assert [(i.quantity, i.unit) for i in r.ingredients[:2]] == [("2", "cup"), ("1", "cup")]
    assert r.ingredient_ids == ["all_purpose_flour", "pumpkin_puree"]
    assert any("zzyzx" in c for c in r.needs_check)  # unmatched lines go to needs_check as usual
    assert "- 2 cups flour" in r.raw_text and "- a pinch of zzyzx" in r.raw_text
    assert no_llm == []


def test_allergens_still_come_from_the_rules_and_table(no_llm):
    r = build({**FULL, "recipeIngredient": ["2 cups flour", "1 cup butter", "2 eggs"]})
    assert {"wheat", "dairy", "egg"} <= set(r.allergens)


@pytest.mark.parametrize(
    "value, expected",
    [("24 cookies", 24), ("4", 4), (4, 4), (4.0, 4), ("Serves 4", None), (["4 servings", "8"], 4), ("4-6 servings", 4), ("  12 ", 12),
     ("Makes a dozen", None), (100, None), (0, None), ("", None), (None, None), (True, None), ({"x": 1}, None)],
)
def test_servings_take_the_leading_number(value, expected):
    assert structured.parse_servings(value) == expected


@pytest.mark.parametrize(
    "node, expected",
    [
        ({"totalTime": "PT1H30M"}, 90),
        ({"totalTime": "PT45M"}, 45),
        ({"totalTime": "P0DT2H"}, 120),
        ({"prepTime": "PT10M", "cookTime": "PT20M"}, 30),
        ({"prepTime": "PT10M"}, 10),
        ({"totalTime": "PT1H", "prepTime": "PT10M", "cookTime": "PT20M"}, 60),  # a stated total wins
        ({"totalTime": "soon"}, None),
        ({}, None),
    ],
)
def test_iso_durations(node, expected):
    assert structured.total_minutes(node) == expected


@pytest.mark.parametrize(
    "node, expected",
    [
        ({"keywords": "Fall, cookies ,  Easy", "recipeCategory": "Dessert"}, ["fall", "cookies", "easy", "dessert"]),
        ({"keywords": ["Quick, Cheap", "Dinner"], "recipeCategory": ["Main Course", "dinner"]}, ["quick", "cheap", "dinner", "main course"]),
        ({"keywords": "a,,  ,b, A"}, ["a", "b"]),
        ({"keywords": "<b>Spicy</b>, Hot &amp; Fast"}, ["spicy", "hot & fast"]),
        ({"keywords": 5, "recipeCategory": None}, []),
        ({}, []),
    ],
)
def test_tags(node, expected):
    assert structured.build_tags(node) == expected


def test_tags_are_capped():
    assert len(structured.build_tags({"keywords": ",".join(f"tag{i}" for i in range(60))})) == structured.MAX_TAGS
    assert len(structured.build_tags({"keywords": "x" * 200})[0]) == structured.MAX_TAG_CHARS


@pytest.mark.parametrize(
    "instructions, expected",
    [
        ("Mix well.\nBake it.\n\n  Cool.  ", ["Mix well.", "Bake it.", "Cool."]),
        (["Mix.", "Bake."], ["Mix.", "Bake."]),
        ([{"@type": "HowToStep", "text": "Mix."}, {"@type": "HowToStep", "name": "Bake"}], ["Mix.", "Bake"]),
        ([{"@type": "HowToSection", "name": "Dough", "itemListElement": [{"@type": "HowToStep", "text": "Mix."}]}, {"@type": "HowToSection", "name": "Notes", "itemListElement": [{"@type": "HowToStep", "text": "Keeps."}]}], ["Dough:", "Mix.", "Notes:", "Keeps."]),
        (["<p>Mix &amp; <b>stir</b>.</p>"], ["Mix & stir."]),
    ],
)
def test_instruction_shapes(instructions, expected):
    assert build({**FULL, "recipeInstructions": instructions}).steps == expected


# ---- when the fast path does NOT apply -----------------------------------------


@pytest.mark.parametrize(
    "node",
    [
        {k: v for k, v in FULL.items() if k != "recipeIngredient"},
        {**FULL, "recipeIngredient": []},
        {**FULL, "recipeIngredient": ["", "  "]},
        {**FULL, "recipeIngredient": "2 cups flour"},  # not a list
        {k: v for k, v in FULL.items() if k != "recipeInstructions"},
        {**FULL, "recipeInstructions": []},
        {**FULL, "recipeInstructions": ""},
        {**FULL, "recipeInstructions": [{"@type": "HowToSection", "name": "Only a heading", "itemListElement": []}]},
        {k: v for k, v in FULL.items() if k != "name"},
        {**FULL, "name": "   "},
    ],
)
def test_incomplete_objects_fall_back_to_the_ai_path(node):
    assert structured.from_jsonld(node) is None
    (section,) = converters.json_sections(json.dumps(node).encode())
    assert section.structured is None and section.lines  # still readable text for the normal pipeline


def test_the_old_ingredients_spelling_is_not_enough_for_the_fast_path():
    node = {k: v for k, v in FULL.items() if k != "recipeIngredient"} | {"ingredients": ["2 cups flour"]}
    assert structured.from_jsonld(node) is None


def test_only_complete_recipes_in_a_file_take_the_fast_path():
    doc = [FULL, {**FULL, "name": "No Steps", "recipeInstructions": []}, {**FULL, "name": "Second"}]
    flags = {s.name: s.structured is not None for s in converters.json_sections(json.dumps(doc).encode())}
    assert flags == {"Pumpkin Cookies": True, "No Steps": False, "Second": True}


# ---- through the Add recipes job -------------------------------------------------


def test_a_json_file_is_reviewed_not_saved_and_marked_structured(client, no_llm, pipeline):
    store, indexed = pipeline
    res = client.post(ENDPOINT, files=[("files", ("r.json", json.dumps(FULL).encode(), "application/json"))])
    done = wait(client, res.json()["job_id"])
    (item,) = done["items"]
    assert done["status"] == "done" and done["failed"] == []
    assert item["structured"] is True and item["title"] == "Pumpkin Cookies" and item["image_url"] == FULL["image"]
    assert item["tags"] == ["fall", "cookies", "easy", "dessert"] and item["dish_type"] is None
    assert store.list_for_user(USER) == [] and indexed == []  # nothing saved before commit
    assert no_llm == ["_user_model"]  # only catalog resolution for the unmatched ingredient

    out = client.post(f"{ENDPOINT}/{done['job_id']}/commit", json={"items": [{"id": item["id"]}]}).json()
    assert out["failed"] == [] and out["imported"][0]["needs_check"] >= 1  # the unmatched line is flagged for Fix now
    (saved,) = store.list_for_user(USER)
    assert saved.title == "Pumpkin Cookies" and saved.steps == ["Mix.", "Notes:", "Keeps 3 days."] and saved.servings == 24
    assert saved.dish_type is None and saved.user_id == USER and len(indexed) == 1
    assert no_llm == ["_user_model"]


def test_pasted_json_takes_the_fast_path(client, no_llm, pipeline):
    done = wait(client, start(client, text=json.dumps(FULL, indent=2)).json()["job_id"])
    (item,) = done["items"]
    assert item["structured"] is True and item["source_file"] == "Pasted JSON.json"
    assert no_llm == ["_user_model"]


def test_json_inside_a_zip_takes_the_fast_path(client, no_llm, pipeline):
    zipped = make_zip({"Drive/Desserts/pumpkin.json": json.dumps(FULL), "Drive/Desserts/notes.json": json.dumps({"hello": "world"})})
    done = wait(client, client.post(ENDPOINT, files=[("files", ("x.zip", zipped, "application/zip"))]).json()["job_id"])
    structured_items = [i for i in done["items"] if i["structured"]]
    assert [i["title"] for i in structured_items] == ["Pumpkin Cookies"] and structured_items[0]["folder_tags"] == ["desserts"]
    # (the non-recipe JSON needed the AI, which the fixture forbids, so it is reported rather than imported)
    assert any(f["path"] == "Desserts/notes.json" for f in done["failed"])


def test_incomplete_objects_in_a_file_use_the_normal_ai_path(client, pipeline):
    """Without the no-AI fixture: the incomplete recipe goes through the (mocked) AI pipeline."""
    doc = [FULL, {"@type": "Recipe", "name": "Soup Without Steps", "recipeIngredient": ["1 onion", "2 cups stock"]}]
    done = wait(client, client.post(ENDPOINT, files=[("files", ("r.json", json.dumps(doc).encode(), "application/json"))]).json()["job_id"])
    flags = {i["title"]: i["structured"] for i in done["items"]}
    assert flags["Pumpkin Cookies"] is True and flags.get("Soup Without Steps") is False
    assert len(done["items"]) == 2


def test_non_json_sources_are_never_marked_structured(client, pipeline):
    done = wait(client, start(client, text="Tomato Soup\n\nIngredients\n2 cups tomatoes\n1 onion\n\nSimmer 20 minutes.").json()["job_id"])
    assert [i["structured"] for i in done["items"]] == [False]


# ---- 60 recipes, zero AI ------------------------------------------------------------

DISHES = (
    "Apple Pie|Beef Stew|Chicken Alfredo|Lemon Bars|Black Bean Soup|Pumpkin Bread|Garlic Shrimp|Caesar Salad|Banana Pancakes|"
    "Mushroom Risotto|Peach Cobbler|Turkey Chili|Spinach Quiche|Honey Cornbread|Teriyaki Salmon|Chocolate Brownies|Tomato Basil Soup|"
    "Sesame Noodles|Blueberry Muffins|Pot Roast|Greek Salad|Cheddar Biscuits|Pad Thai|Oatmeal Cookies|Shepherd's Pie|Fish Tacos|"
    "Butternut Squash Soup|Zucchini Fritters|Maple Granola|Meatloaf|Coconut Curry|Cinnamon Rolls|Egg Fried Rice|Key Lime Pie|"
    "Stuffed Peppers|Raspberry Scones|Clam Chowder|Ratatouille|Pecan Pralines|Lentil Dal|Carrot Cake|BBQ Ribs|Lasagna|"
    "Gingerbread|Vegetable Stir Fry|Corn Chowder|Pesto Gnocchi|Crab Cakes|Rice Pudding|Falafel Wraps|Red Velvet Cake|Split Pea Soup|"
    "Eggplant Parmesan|Lemon Chicken|Pumpkin Pancakes|Tuna Casserole|Strawberry Shortcake|Hummus|Jambalaya|Waffles"
).split("|")
POOL = ["2 cups flour", "1 cup sugar", "1 cup butter", "3 eggs", "1 onion", "2 cloves garlic", "1 pound ground beef", "3 carrots", "2 cups frozen peas", "1 cup pumpkin puree", "1 teaspoon cinnamon"]


def graph_of_sixty():
    recipes = []
    for i, name in enumerate(DISHES):
        recipes.append(
            {
                "@type": "Recipe",
                "name": name,
                "recipeYield": f"{4 + i % 6} servings",
                "totalTime": f"PT{20 + i}M",
                "keywords": f"batch, dish {i}",
                "recipeCategory": "Dessert" if i % 3 == 0 else "Dinner",
                "recipeIngredient": [POOL[(i * 3 + k) % len(POOL)] for k in range(5)],
                "recipeInstructions": [{"@type": "HowToStep", "text": f"Prepare the {name.lower()}."}, {"@type": "HowToStep", "text": "Cook until done."}],
            }
        )
    return {"@context": "https://schema.org", "@graph": [{"@type": "WebSite", "name": "My Recipe Box"}, {"@type": "Person", "name": "Me"}, *recipes]}


def test_sixty_recipes_in_one_graph_import_with_zero_llm_calls(client, no_llm, pipeline):
    store, indexed = pipeline
    assert len(DISHES) == 60 and len(set(DISHES)) == 60
    started = time.time()
    res = client.post(ENDPOINT, files=[("files", ("box.json", json.dumps(graph_of_sixty()).encode(), "application/json"))])
    assert res.status_code == 200
    done = wait(client, res.json()["job_id"])
    elapsed = time.time() - started

    assert done["status"] == "done" and done["failed"] == [] and len(done["items"]) == 60
    assert all(i["structured"] for i in done["items"])
    assert no_llm == []  # the mocked AI would have raised, and would have been counted
    assert {i["title"] for i in done["items"]} == set(DISHES)
    assert elapsed < 30  # no model round trips: a whole recipe box reads in moments
    assert store.list_for_user(USER) == []  # review first

    chosen = [{"id": i["id"]} for i in done["items"]]
    out = client.post(f"{ENDPOINT}/{done['job_id']}/commit", json={"items": chosen}).json()
    assert len(out["imported"]) == 60 and out["failed"] == []
    saved = store.list_for_user(USER)
    assert len(saved) == 60 and len(indexed) == 60 and all(r.dish_type is None for r in saved)
    assert no_llm == []


def test_a_sixty_recipe_list_file_works_too(client, no_llm, pipeline):
    nodes = graph_of_sixty()["@graph"][2:]
    done = wait(client, client.post(ENDPOINT, files=[("files", ("box.json", json.dumps(nodes).encode(), "application/json"))]).json()["job_id"])
    assert len(done["items"]) == 60 and all(i["structured"] for i in done["items"]) and no_llm == []
