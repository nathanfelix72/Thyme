"""Recipe planning info: prep styles + hands-on minutes (rules, AI suggestions, storage, editor)."""

from __future__ import annotations

import csv

import pytest

from app.modules.recipes import normalize, prep_style, seed_import, shared_library
from app.modules.recipes.fields import FIELDS_PROMPT, IngredientOut, RecipeFields, RecipeFieldsBatch, extract_fields, ground
from app.modules.recipes.prep_style import (
    FREEZER, MAKE_AHEAD, PREP_STYLES, PRESSURE_COOKER, QUICK, SLOW_COOKER, PrepInfo, clean_minutes, clean_styles, derive, effective, merge_ai,
)
from app.modules.recipes.schemas import Recipe, RecipeSegment
from app.modules.recipes.segment import RecipeSpan, RecipeSpanBatch
from app.modules.recipes.shared_library import SHARED_USER_ID

USER = "local-dev"


# ---- the rules ---------------------------------------------------------------------------------


@pytest.mark.parametrize("title,text,expected", [
    ("Slow Cooker Pulled Pork", "Cook on low for 8 hours.", {SLOW_COOKER}),
    ("Crock Pot Chicken", "Add everything to the crock pot.", {SLOW_COOKER}),
    ("Pot Roast", "Place in the Dutch oven and cook on low for 6-8 hours.", {SLOW_COOKER}),
    ("Pot Roast", "Cook on high for 4 hours.", {SLOW_COOKER}),
    ("Instant Pot Rice", "Seal and pressure cook for 8 minutes.", {PRESSURE_COOKER}),
    ("Pressure Cooker Beans", "Use the pressure cooker.", {PRESSURE_COOKER}),
    ("Overnight Oats", "Refrigerate overnight.", {MAKE_AHEAD}),
    ("Marinated Chicken", "Marinate in the fridge overnight, then grill.", {MAKE_AHEAD}),
    ("Cheesy Chicken Casserole", "Bake 30 min.", {MAKE_AHEAD}),
    ("Tomato Soup", "Simmer.", {MAKE_AHEAD}),
    ("Turkey Chili", "Simmer.", {MAKE_AHEAD}),
    ("Beef Stew", "Simmer.", {MAKE_AHEAD}),
    ("Banana Bread", "Wrap and freeze for up to 3 months. Freezer friendly.", {FREEZER}),
    ("Pancakes", "Cook on a griddle.", set()),
    ("Grilled Salmon", "Grill 4 minutes per side.", set()),
])
def test_style_rules(title, text, expected):
    assert set(derive(title=title, text=text, total_minutes=60, prep_minutes=20).prep_styles) == expected


def test_slow_cooker_beats_pressure_cooker_when_a_recipe_says_both():
    info = derive(title="Chili", text="Slow cooker on low 6 hours, or use an Instant Pot.")
    assert SLOW_COOKER in info.prep_styles and PRESSURE_COOKER not in info.prep_styles


def test_tags_and_dish_type_count():
    assert MAKE_AHEAD in derive(title="Dinner", tags=["casserole"]).prep_styles
    assert MAKE_AHEAD in derive(title="Dinner", dish_type="soup").prep_styles


def test_quick_means_little_hands_on_time_and_little_cooking():
    assert derive(title="Chicken Salad Wraps", text="Toss and assemble.", prep_minutes=10, total_minutes=10).prep_styles == [QUICK]
    assert derive(title="Tuna Melts", text="Broil 4 min.", prep_minutes=10, total_minutes=14).prep_styles == [QUICK]
    assert QUICK not in derive(title="Meatballs", text="Bake 25 minutes.", prep_minutes=10, total_minutes=35).prep_styles  # 25 min unattended cooking
    assert QUICK not in derive(title="Big Salad", text="Toss.", prep_minutes=30, total_minutes=30).prep_styles  # over 15 min of your time
    assert QUICK not in derive(title="Slow Cooker Salsa Chicken", text="Toss in the slow cooker.", prep_minutes=10, total_minutes=250).prep_styles


def test_hands_on_uses_the_recipes_prep_time_else_a_style_default():
    firm = derive(title="Slow Cooker Soup", text="slow cooker", prep_minutes=15, total_minutes=300)
    assert (firm.hands_on_minutes, firm.firm) == (15, True)
    assumed = derive(title="Slow Cooker Soup", text="slow cooker", total_minutes=300)
    assert (assumed.hands_on_minutes, assumed.firm) == (prep_style.DEFAULT_HANDS_ON[SLOW_COOKER], False)
    assert derive(title="Slow Cooker Soup", text="slow cooker", prep_minutes=500, total_minutes=300).hands_on_minutes == 300  # never above total
    assert derive(title="Pancakes").hands_on_minutes is None  # nothing special: no hands-on figure


def test_the_keyword_lists_live_in_one_place():
    assert set(prep_style.STYLE_PATTERNS) >= {SLOW_COOKER, PRESSURE_COOKER, MAKE_AHEAD, FREEZER}
    assert PREP_STYLES == (SLOW_COOKER, PRESSURE_COOKER, MAKE_AHEAD, QUICK, FREEZER)


# ---- AI suggestions are validated ------------------------------------------------------------------


@pytest.mark.parametrize("raw,expected", [
    (["slow_cooker", "Make-Ahead", "freezer"], [SLOW_COOKER, MAKE_AHEAD, FREEZER]),
    (["grill", "slow cooker", "QUICK"], [SLOW_COOKER, QUICK]),  # off-list dropped; "slow cooker" normalises to slow_cooker
    ("quick", [QUICK]),
    (None, []), (5, []), ([], []), (["quick", "quick"], [QUICK]),
])
def test_clean_styles(raw, expected):
    assert clean_styles(raw) == expected


@pytest.mark.parametrize("raw,expected", [(20, 20), (20.4, 20), (0, None), (-5, None), ("20", None), (None, None), (True, None), (10**6, None)])
def test_clean_minutes(raw, expected):
    assert clean_minutes(raw) == expected


def test_ai_styles_add_to_the_rules_and_the_rules_fill_gaps():
    rules = derive(title="Pulled Pork", text="Cook on low for 8 hours.", total_minutes=500)  # slow_cooker, default hands-on
    merged = merge_ai(rules, ["freezer", "bogus"], 25, 500)
    assert merged.prep_styles == [SLOW_COOKER, FREEZER] and merged.hands_on_minutes == 25
    assert merge_ai(derive(title="Pancakes"), None, None, 30) == PrepInfo([], None, False)


def test_the_recipes_own_prep_time_beats_an_ai_guess():
    rules = derive(title="Slow Cooker Soup", text="slow cooker", prep_minutes=15, total_minutes=300)
    assert merge_ai(rules, [], 45, 300).hands_on_minutes == 15


def test_the_ai_cannot_make_a_long_recipe_quick():
    rules = derive(title="Lasagna", text="Bake.", prep_minutes=40, total_minutes=100)
    assert QUICK not in merge_ai(rules, ["quick"], 40, 100).prep_styles
    assert QUICK in merge_ai(derive(title="Wraps", text="Assemble.", prep_minutes=10, total_minutes=10), ["quick"], 10, 10).prep_styles


# ---- effective values on a recipe -------------------------------------------------------------------


def make(**kw):
    base = dict(user_id=USER, recipe_id="r1", source="upload", title="Slow Cooker Chili", total_time_minutes=360, steps=["Cook on low for 6 hours."])
    return Recipe(**{**base, **kw})


def test_unstored_values_are_derived_and_flagged_automatic():
    r = make()
    assert r.prep_styles is None and r.hands_on_minutes is None
    assert r.planning["prep_styles"] == [SLOW_COOKER, MAKE_AHEAD] and r.planning["automatic"] is True


def test_stored_values_win_even_when_empty():
    assert effective(make(prep_styles=[])).prep_styles == []  # "none apply" is respected
    r = make(prep_styles=["quick"], hands_on_minutes=12)
    assert (effective(r).prep_styles, effective(r).hands_on_minutes, r.planning["automatic"]) == ([QUICK], 12, False)


def test_a_stored_hands_on_with_derived_styles():
    assert effective(make(hands_on_minutes=40)).hands_on_minutes == 40


def test_old_stored_recipes_still_load_and_planning_is_not_saved(tmp_data):
    from app.modules.recipes.store import LocalRecipeStore

    legacy = Recipe.model_validate({"user_id": USER, "recipe_id": "old", "source": "upload", "title": "Old"})
    assert legacy.prep_styles is None
    store = LocalRecipeStore(root=tmp_data / "recipes")
    store.put(make())
    on_disk = (tmp_data / "recipes").rglob("*.json")
    assert all('"planning"' not in p.read_text() for p in on_disk)
    assert store.get(USER, "r1").prep_styles is None


def test_invalid_stored_styles_are_cleaned():
    assert make(prep_styles=["slow_cooker", "teleporter"]).prep_styles == [SLOW_COOKER]


# ---- the AI metadata call (no extra call) ----------------------------------------------------------------

SEG = RecipeSegment(title="Chili", raw_text="Chili\n1 lb beef\n1 can beans\nSimmer on low for 6 hours in the slow cooker.",
                    ingredient_lines=["1 lb beef", "1 can beans"], step_lines=["Simmer on low for 6 hours in the slow cooker."])
INGS = [IngredientOut(line=2, quantity="1", unit="lb", name="beef"), IngredientOut(line=3, quantity="1", unit="can", name="beans")]


def test_grounding_validates_ai_prep_styles_and_minutes():
    got = ground(SEG, RecipeFields(recipe=1, ingredients=INGS, prep_styles=["slow_cooker", "Quick", "teleport"], hands_on_minutes=20))
    assert got.prep_styles == [SLOW_COOKER, QUICK] and got.hands_on_minutes == 20
    bad = ground(SEG, RecipeFields(recipe=1, ingredients=INGS, prep_styles=None, hands_on_minutes=-3))
    assert bad.prep_styles == [] and bad.hands_on_minutes is None


def test_the_prompt_asks_for_both_fields_with_every_style():
    assert "prep_styles" in FIELDS_PROMPT and "hands_on_minutes" in FIELDS_PROMPT
    assert all(s in FIELDS_PROMPT for s in PREP_STYLES) and "__PREP_STYLES__" not in FIELDS_PROMPT
    FIELDS_PROMPT.format(feedback="", recipes="x")


def test_still_one_ai_call():
    calls = []

    def invoke(prompt, schema):
        calls.append(schema)
        return RecipeFieldsBatch(recipes=[RecipeFields(recipe=1, ingredients=INGS, prep_styles=["slow_cooker"], hands_on_minutes=15)])

    result = extract_fields([SEG], invoke, max_chars=8000, workers=1, progress=lambda e: None)
    assert calls == [RecipeFieldsBatch] and result.llm_calls == 1
    assert result.by_index[0].prep_styles == [SLOW_COOKER]


def test_the_import_pipeline_stores_ai_plus_rules(monkeypatch):
    from app.modules.recipes.service import _from_segment

    def fake(user_id, prompt, schema, **kw):
        if schema is RecipeSpanBatch:
            return RecipeSpanBatch(recipes=[RecipeSpan(title="Chili", title_line=1)])
        return RecipeFieldsBatch(recipes=[RecipeFields(recipe=1, ingredients=INGS, prep_styles=["freezer", "nonsense"], hands_on_minutes=25)])

    monkeypatch.setattr(normalize, "_invoke_structured", fake)
    [(seg, meta)] = normalize.normalize_document("u1", SEG.raw_text)
    assert meta.prep_styles == [FREEZER] and meta.hands_on_minutes == 25
    recipe = _from_segment("u1", seg, meta, source="upload")
    assert FREEZER in recipe.prep_styles and SLOW_COOKER in recipe.prep_styles  # AI suggestion + the "slow cooker" rule
    assert recipe.hands_on_minutes == 25


def test_with_the_model_down_the_rules_still_fill_the_fields(monkeypatch):
    from app.modules.recipes.service import _from_segment

    monkeypatch.setattr(normalize, "_invoke_structured", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("offline")))
    [(seg, meta)] = normalize.normalize_document("u1", SEG.raw_text)
    recipe = _from_segment("u1", seg, meta, source="upload")
    assert SLOW_COOKER in recipe.prep_styles and recipe.hands_on_minutes


# ---- the Thyme library ---------------------------------------------------------------------------------------

HEADER = ["recipe_id", "name", "description", "ingredients", "instructions", "prep_time", "cook_time", "total_time", "servings",
          "meal_type", "cuisine", "category", "tags", "source_name", "source_url", "image_url"]
ROWS = [
    ["S1", "Slow Cooker Chicken Tacos", "", "1 lb chicken; 1 jar salsa", "Cook on low for 6 hours.", "10", "360", "370", "6", "dinner", "", "", "", "Blog", "http://x/1", ""],
    ["S2", "Chicken Salad Wraps", "", "2 cups chicken; 4 tortillas", "Toss and assemble.", "10", "", "10", "4", "dinner", "", "", "", "Blog", "http://x/2", ""],
    ["S3", "Pancakes", "", "1 cup flour; 1 egg", "Cook on a griddle.", "10", "10", "20", "4", "breakfast", "", "", "", "Blog", "http://x/3", ""],
]


def test_the_catalog_stores_prep_info_and_the_version_was_bumped(tmp_data, monkeypatch):
    path = tmp_data / "starter.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows(ROWS)
    monkeypatch.setattr(seed_import, "CSV_PATH", path)
    import app.modules.rag.index as index

    monkeypatch.setattr(index, "index_recipes", lambda uid, recs: len(recs))
    monkeypatch.setattr(index, "index_recipe", lambda uid, rec: None)
    monkeypatch.setattr(index, "delete_from_index_many", lambda uid, ids: None)
    monkeypatch.setattr(index, "index_count", lambda uid: 10_000)
    shared_library._invalidate()
    from app.modules.recipes.store import LocalRecipeStore

    store = LocalRecipeStore(root=tmp_data / "recipes")
    shared_library.ensure_shared_catalog(store)
    by_title = {r.title: r for r in store.list_for_user(SHARED_USER_ID)}
    tacos = by_title["Slow Cooker Chicken Tacos"]
    assert tacos.prep_styles == [SLOW_COOKER] and tacos.hands_on_minutes == 10  # the CSV's prep_time
    assert by_title["Chicken Salad Wraps"].prep_styles == [QUICK]
    assert by_title["Pancakes"].prep_styles == [] and by_title["Pancakes"].hands_on_minutes is None
    assert seed_import.CATALOG_VERSION >= 5 and tacos.catalog_version == seed_import.CATALOG_VERSION


# ---- the editor's API --------------------------------------------------------------------------------------------


def saved(client):
    from app.modules.recipes.store import get_recipe_store

    get_recipe_store().put(make())
    return client


def test_editing_styles_and_hands_on_minutes(client):
    saved(client)
    res = client.put("/api/recipes/r1", json={"prep_styles": ["make_ahead", "freezer"], "hands_on_minutes": 30})
    assert res.status_code == 200
    body = res.json()
    assert body["prep_styles"] == [MAKE_AHEAD, FREEZER] and body["hands_on_minutes"] == 30
    assert body["planning"] == {"prep_styles": [MAKE_AHEAD, FREEZER], "hands_on_minutes": 30, "automatic": False}
    none_apply = client.put("/api/recipes/r1", json={"prep_styles": []}).json()
    assert none_apply["prep_styles"] == [] and none_apply["planning"]["prep_styles"] == []
    auto = client.put("/api/recipes/r1", json={"prep_styles": None}).json()
    assert auto["prep_styles"] is None and auto["planning"]["automatic"] is True and SLOW_COOKER in auto["planning"]["prep_styles"]


@pytest.mark.parametrize("bad", [{"prep_styles": ["teleport"]}, {"hands_on_minutes": 0}, {"hands_on_minutes": 100000}])
def test_bad_values_are_rejected(client, bad):
    saved(client)
    assert client.put("/api/recipes/r1", json=bad).status_code == 422
