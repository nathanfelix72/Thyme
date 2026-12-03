"""Household-size scaling: what a serving count means, grocery packages, and natural leftovers."""

from __future__ import annotations

import csv
import json
from datetime import timedelta

import pytest

from test_busy_days import MON, TUE, USER, at, cal, draft, edit, hit, meal, save  # noqa: F401  (fixtures + helpers)
from test_budget import _clean_cache, kroger, match  # noqa: F401  (fixtures)

from app.modules.budget import planning
from app.modules.calendar import busy_days
from app.modules.recipes import seed_import, servings as sv, shared_library
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.shared_library import SHARED_USER_ID


def household(client, n):
    assert client.put("/api/settings", json={"default_servings": n}).status_code == 200


# ---- what a serving count means ------------------------------------------------------------------------------


@pytest.mark.parametrize("text,people", [
    (None, True), ("", True), ("4", True), ("4-6", True), ("4 – 6", True), ("4 servings", True), ("Serves 6", True), ("6 portions", True),
    ("Makes 4 dinners", True), ("feeds the family", True), ("4 people", True),
    ("24 cookies", False), ("24 squares", False), ("12 rolls", False), ("1 (9-inch) pie crust", False), ("2 loaves", False),
    ("16 tablespoons", False), ("4 Sandwiches w/Soup", False), ("1 1/2 cups sauce", False),
])
def test_a_yield_counts_people_only_when_it_says_so_or_says_nothing(text, people):
    assert sv.yield_is_people(text) is people


@pytest.mark.parametrize("raw,expected", [("24; 24 squares", "24 squares"), ("5; 5 -6 loaves", "5 -6 loaves"), ("4; 4 -6 Servings", "4 -6 Servings"), ("12", "12"), ("", None), (None, None)])
def test_the_catalogs_yield_column_keeps_the_original_wording(raw, expected):
    assert sv.csv_yield_text(raw) == expected


def test_recipes_know_whether_their_servings_are_people():
    base = dict(user_id=USER, recipe_id="r", source="upload", title="t", servings=24)
    assert Recipe(**base).servings_are_people is True  # no wording: a number somebody typed
    assert Recipe(**base, yield_text="24 cookies").servings_are_people is False
    assert Recipe(**base, yield_text="serves 24").servings_are_people is True


# ---- package maths --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("household_size,servings,factor", [(4, 4, 1.0), (6, 4, 1.5), (2, 4, 0.5), (10, 4, 2.5), (4, 8, 0.5)])
def test_the_scale_factor_is_household_over_servings(household_size, servings, factor):
    assert sv.scale_factor(household_size, servings) == pytest.approx(factor)


@pytest.mark.parametrize("household_size,servings,people", [(None, 4, True), (4, None, True), (0, 4, True), (4, 0, True), (6, 4, False)])
def test_no_scaling_when_something_is_unknown_or_it_isnt_people(household_size, servings, people):
    assert sv.scale_factor(household_size, servings, people) == 1.0


@pytest.mark.parametrize("factor,bulk,packages", [
    (0.25, True, 1), (0.5, True, 1), (1.0, True, 1), (1.49, True, 1), (1.5, True, 2), (1.75, True, 2), (2.0, True, 2), (2.01, True, 3),
    (2.5, True, 3), (3.0, True, 3), (5.4, True, 6),
    (1.5, False, 1), (2.0, False, 1), (6.0, False, 1), (0.5, False, 1),
])
def test_bulk_ingredients_buy_ceil_of_the_factor_from_one_and_a_half(factor, bulk, packages):
    assert sv.packages_for(factor, bulk) == packages


@pytest.mark.parametrize("servings,household_size,people,dinners", [
    (8, 4, True, 2), (12, 4, True, 3), (7, 4, True, 0), (4, 4, True, 0), (6, 3, True, 2), (2, 1, True, 2),
    (8, 4, False, 0), (None, 4, True, 0), (8, None, True, 0),
])
def test_natural_leftovers_need_at_least_twice_the_households_servings(servings, household_size, people, dinners):
    assert sv.natural_dinners(servings, household_size, people) == dinners


# ---- the budget -----------------------------------------------------------------------------------------------------------


@pytest.fixture()
def shop(kroger):
    for term, price in {"chicken breast": 10.0, "olive oil": 6.0, "cheddar cheese": 5.0}.items():
        kroger.by_term[term] = [match(term, regular=price)]
    return kroger


def cost_of(recipe_id, **meal_kw):
    out = planning.estimate_plan_cost(USER, [{"recipe_id": recipe_id, "date": "d", "meal_name": "Dish", **meal_kw}])
    return out, {g["name"]: g for g in out["grocery"]}


@pytest.mark.parametrize("people,packages_bulk,total", [(4, 1, 21.0), (2, 1, 21.0), (5, 1, 21.0), (6, 2, 36.0), (8, 2, 36.0), (9, 3, 51.0), (12, 3, 51.0)])
def test_household_size_decides_how_many_packages_of_bulk_ingredients(client, shop, people, packages_bulk, total):
    save("z", "Chicken Bake", servings=4, ingredients=["chicken_breast", "cheddar_cheese", "olive_oil"])  # 10 + 5 bulk, 6 oil (not bulk)
    household(client, people)
    out, lines = cost_of("z")
    assert lines["chicken_breast"]["multiplier"] == lines["cheddar_cheese"]["multiplier"] == packages_bulk
    assert lines["olive_oil"]["multiplier"] == 1  # oil is never multiplied
    assert out["estimated_total"] == total
    assert lines["chicken_breast"]["price"] == 10.0 * packages_bulk


def test_a_scaled_meal_reports_its_scale_factor(client, shop):
    save("z", "Chicken Bake", servings=4, ingredients=["chicken_breast"])
    household(client, 6)
    out, _ = cost_of("z")
    assert out["meals"][0]["scale"] == 1.5
    household(client, 4)
    assert "scale" not in cost_of("z")[0]["meals"][0]


def test_recipes_without_a_usable_serving_count_are_not_scaled(client, shop):
    household(client, 12)
    save("none", "No Servings", servings=None, ingredients=["chicken_breast"])
    save("cookies", "Big Batch", servings=24, ingredients=["chicken_breast"], yield_text="24 cookies")
    assert cost_of("none")[1]["chicken_breast"]["multiplier"] == 1
    assert cost_of("cookies")[1]["chicken_breast"]["multiplier"] == 1
    save("people", "Party Dish", servings=24, ingredients=["chicken_breast"])  # 24 people-servings for a household of 12: factor .5
    assert cost_of("people")[1]["chicken_breast"]["multiplier"] == 1


def test_a_double_batch_and_a_bigger_household_compose(client, shop):
    save("z", "Chicken Bake", servings=4, ingredients=["chicken_breast", "olive_oil"])
    household(client, 6)  # 1.5 x double = 3 packages of the bulk ingredient
    out, lines = cost_of("z", batch="double")
    assert lines["chicken_breast"]["multiplier"] == 3 and lines["olive_oil"]["multiplier"] == 1 and out["estimated_total"] == 36.0
    household(client, 2)  # 0.5 x double = 1: a recipe for four, doubled, for two people is just the recipe
    assert cost_of("z", batch="double")[1]["chicken_breast"]["multiplier"] == 1
    household(client, 4)
    assert cost_of("z", batch="double")[1]["chicken_breast"]["multiplier"] == 2  # unchanged from before household scaling


def test_a_shared_ingredient_takes_the_larger_package_count(client, shop):
    save("a", "Chicken Bake", servings=4, ingredients=["chicken_breast", "cheddar_cheese"])
    save("b", "Cheese Plate", servings=4, ingredients=["cheddar_cheese"])
    household(client, 9)  # a plan for 9 people: 2.25 -> 3 packages each
    out = planning.estimate_plan_cost(USER, [{"recipe_id": "a", "date": "d1"}, {"recipe_id": "b", "date": "d2"}])
    assert {g["name"]: g["multiplier"] for g in out["grocery"]} == {"chicken_breast": 3, "cheddar_cheese": 3}  # cheddar is bought once, in 3 packages


# ---- catalog + imports keep the wording ------------------------------------------------------------------------------------


def test_the_catalog_keeps_the_yield_wording_only_when_the_count_came_from_it(shared_catalog):
    store = shared_catalog
    got = {r.recipe_id: r for r in store.list_for_user(SHARED_USER_ID)}
    assert (got["thyme-R1"].servings, got["thyme-R1"].yield_text, got["thyme-R1"].servings_are_people) == (4, None, True)  # the servings column
    assert (got["thyme-R2"].servings, got["thyme-R2"].yield_text, got["thyme-R2"].servings_are_people) == (24, "24 squares", False)  # the yield column
    assert (got["thyme-R3"].servings, got["thyme-R3"].yield_text, got["thyme-R3"].servings_are_people) == (6, "6 servings", True)  # the page's recipeYield
    assert got["thyme-R4"].servings is None and got["thyme-R4"].yield_text is None


@pytest.fixture()
def shared_catalog(tmp_data, monkeypatch):
    from test_shared_library import HEADER  # noqa: F401

    header = ["recipe_id", "name", "ingredients", "instructions", "total_time", "servings", "yield", "source_url"]
    rows = [
        ["R1", "Pasta", "1 lb pasta", "Boil.", "20", "4", "", "http://x/1"],
        ["R2", "Brownies", "1 cup flour", "Bake.", "40", "", "24; 24 squares", "http://x/2"],
        ["R3", "Stew", "1 lb beef", "Simmer.", "60", "", "", "http://x/3"],
        ["R4", "Mystery", "1 egg", "Cook.", "10", "", "", "http://x/4"],
    ]
    path = tmp_data / "c.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    monkeypatch.setattr(seed_import, "CSV_PATH", path)
    (tmp_data / "catalog_instructions.json").write_text(json.dumps({"R3": {"status": "missing", "yield": "6 servings"}}))
    import app.modules.rag.index as index

    monkeypatch.setattr(index, "index_recipes", lambda uid, recs: len(recs))
    monkeypatch.setattr(index, "index_recipe", lambda uid, rec: None)
    monkeypatch.setattr(index, "delete_from_index_many", lambda uid, ids: None)
    monkeypatch.setattr(index, "index_count", lambda uid: 10_000)
    shared_library._invalidate()
    from app.modules.recipes.store import LocalRecipeStore

    store = LocalRecipeStore(root=tmp_data / "recipes")
    shared_library.ensure_shared_catalog(store)
    return store


def test_the_json_fast_path_keeps_the_yield_wording():
    from app.modules.recipes.structured import _yield_text, parse_servings

    assert (parse_servings("24 cookies"), _yield_text("24 cookies")) == (24, "24 cookies")
    assert (parse_servings(["4", "4 servings"]), _yield_text(["4", "4 servings"])) == (4, "4 / 4 servings")
    assert _yield_text("a few") is None and _yield_text(None) is None


# ---- natural leftovers ------------------------------------------------------------------------------------------------------


def test_meals_that_make_enough_for_two_dinners_are_marked(client, cal):
    save("big", "Big Pot Chili", servings=8)
    save("small", "Small Dish", servings=4)
    save("cookies", "Cookie Dinner", servings=24, yield_text="24 cookies")
    from app.modules.calendar import busy_days as bd

    plan = {"meals": [{"date": "2030-03-04", "status": "proposed", "recipe_id": rid} for rid in ("big", "small", "cookies")]}
    plan["meals"][1]["date"], plan["meals"][2]["date"] = "2030-03-05", "2030-03-06"
    household(client, 4)
    bd.finalize(plan, USER)
    assert [m.get("makes_dinners") for m in plan["meals"]] == [2, None, None]
    household(client, 2)
    bd.finalize(plan, USER)
    assert [m.get("makes_dinners") for m in plan["meals"]] == [4, 2, None]  # for two people a recipe for 4 is already two dinners


def busy_tuesday(cal, *, servings):
    save("big", "Big Pot Chili", minutes=40, servings=servings)
    cal.hits = [hit("big", "Big Pot Chili")]
    cal.busy[TUE] = [("06:00", "23:00")]


def test_a_busy_day_uses_a_recipe_that_already_makes_enough_without_doubling(client, cal, shop):
    busy_tuesday(cal, servings=8)
    household(client, 4)
    plan = draft(MON, days=2)
    mon, tue = meal(plan, MON), meal(plan, TUE)
    assert tue["plan_mode"] == "leftovers" and tue["leftovers_of"] == "big" and tue["natural"] is True and tue["events"] == []
    assert "batch" not in mon and "events" not in mon and mon["duration_minutes"] == 40  # no double batch, no extra time
    assert mon["natural_leftovers"] is True and mon["leftovers_for"] == TUE.isoformat() and mon["makes_dinners"] == 2
    option = next(o for o in tue["busy_options"] if o["kind"] == "leftovers")
    assert option["natural"] is True


def test_natural_leftovers_cost_nothing_extra(client, cal, shop):
    save("big", "Big Pot Chili", minutes=40, servings=8, ingredients=["chicken_breast"])
    cal.hits = [hit("big", "Big Pot Chili")]
    cal.busy[TUE] = [("06:00", "23:00")]
    household(client, 4)
    plan = draft(MON, days=2)
    assert meal(plan, TUE)["plan_mode"] == "leftovers"
    b = plan["budget"]
    assert b["status"] == "ok" and b["estimated_total"] == 10.0  # one package: serves 8, household of 4
    assert [(m["date"], m["cost"]) for m in b["meals"]] == [(MON.isoformat(), 10.0), (TUE.isoformat(), 0.0)]


def test_a_recipe_that_does_not_make_enough_is_doubled_as_before(client, cal, shop):
    busy_tuesday(cal, servings=4)
    household(client, 4)
    mon = meal(draft(MON, days=2), MON)
    assert mon["batch"] == "double" and mon["duration_minutes"] == 50 and "natural_leftovers" not in mon


def test_natural_leftovers_can_be_switched_off_and_back(client, cal, shop):
    busy_tuesday(cal, servings=8)
    save("q", "Chicken Wraps", minutes=15, styles=["quick"], hands_on=15)
    cal.busy[TUE] = [("13:00", "17:20")]
    household(client, 4)
    plan = draft(MON, days=2)
    plan = edit(plan, "quick meal for Tuesday").plan
    assert meal(plan, TUE)["plan_mode"] == "quick" and "natural_leftovers" not in meal(plan, MON) and "leftovers_for" not in meal(plan, MON)
    plan = edit(plan, "make Tuesday leftovers").plan
    assert meal(plan, TUE)["natural"] is True and meal(plan, MON)["natural_leftovers"] is True


def test_the_natural_leftovers_choice_is_dropped_if_the_meal_changes(client, cal, shop):
    busy_tuesday(cal, servings=8)
    household(client, 4)
    plan = draft(MON, days=2)
    plan["meals"][0] = {"date": MON.isoformat(), "day": "Monday", "status": "proposed", "recipe_id": "other", "meal_name": "Tacos",
                        "duration_minutes": 30, "start": at(MON, "17:00").isoformat(), "end": at(MON, "17:30").isoformat()}
    busy_days.finalize(plan, USER)
    assert meal(plan, TUE)["plan_mode"] == "skip" and "Leftovers were removed" in meal(plan, TUE)["busy_note"]
