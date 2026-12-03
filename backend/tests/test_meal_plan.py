"""Choose recipes, step 1: meal types, duplicates and the shortlist (no AI)."""

from __future__ import annotations

import pytest

ME = {"X-User-Id": "alice"}


def _recipe(title, ingredients=("flour",), **extra):
    from app.modules.recipes.schemas import Ingredient, Recipe

    return Recipe(
        user_id="alice",
        recipe_id=extra.pop("recipe_id", title.lower().replace(" ", "-")),
        source="upload",
        title=title,
        ingredients=[Ingredient(name=n) for n in ingredients],
        **extra,
    )


def test_meal_types_guessed_from_title_and_tags_win():
    from app.modules.shop.meal_plan import meal_types

    assert meal_types(_recipe("Hootin Nanny Pancakes")) == (["breakfast"], True)
    assert meal_types(_recipe("Breakfast cake")) == (["breakfast"], True)
    assert meal_types(_recipe("Shepherds Pie")) == (["dinner"], True)
    assert meal_types(_recipe("Cloud Cookies")) == (["dessert"], True)
    assert meal_types(_recipe("Garlic Bread")) == (["side"], True)
    assert meal_types(_recipe("Taco Soup")) == (["lunch", "dinner"], True)
    assert meal_types(_recipe("Ham and Cheese Sliders")) == (["lunch", "dinner"], True)
    assert meal_types(_recipe("Yummy Yummy Smell Smell")) == (["dinner"], True)
    # Meal tags set by hand beat the title.
    tagged = _recipe("Garlic Bread", tags=["Dinner", "weeknight", "Side"])
    assert meal_types(tagged) == (["dinner", "side"], False)


def test_duplicates_count_once_keeping_the_latest_edit():
    from app.modules.shop.meal_plan import unique_recipes

    a = _recipe("Taco Soup", ("ground beef", "beans"), recipe_id="a", updated_at="2026-01-01")
    b = _recipe("taco  soup", ("beans", "ground beef"), recipe_id="b", updated_at="2026-02-01")
    c = _recipe("Taco Soup", ("ground turkey",), recipe_id="c")  # different recipe
    kept = {r.recipe_id: n for r, n in unique_recipes([a, b, c])}
    assert kept == {"b": 2, "c": 1}
    # Copies from one file match even when read slightly differently.
    d = _recipe("Cinnamon Rolls", ("flour", "yeast"), recipe_id="d", source_doc="f.pdf")
    e = _recipe("Cinnamon Rolls", ("flour", "dry yeast"), recipe_id="e", source_doc="f.pdf")
    f = _recipe("Cinnamon Rolls", ("flour", "yeast"), recipe_id="f", source_doc="g.pdf")
    assert sorted(n for _, n in unique_recipes([d, e, f])) == [1, 2]


@pytest.fixture()
def library(client):
    from app.modules.recipes.store import get_recipe_store
    from app.modules.settings.store import get_store

    store = get_recipe_store()
    for recipe in [
        _recipe("Pancakes", ("flour", "milk", "egg"), total_time_minutes=20, servings=4),
        _recipe("Pancakes", ("flour", "milk", "egg"), recipe_id="pancakes-2"),
        _recipe("Taco Soup", ("ground beef", "beans", "cilantro"), total_time_minutes=40),
        _recipe("Shepherds Pie", ("ground beef", "potato"), total_time_minutes=90),
        _recipe("Peanut Noodles", ("peanuts", "noodles")),
        _recipe("Cloud Cookies", ("sugar", "egg")),
    ]:
        store.put(recipe)
    settings = get_store().get("alice")
    settings.always_exclude_ingredients = ["peanuts"]
    get_store().save(settings)
    return client


def _shortlist(client, **body):
    payload = {"meals": {"breakfast": 1, "dinner": 3}, "servings": 2,
               "priorities": ["pantry", "share", "quick"], **body}
    return client.post("/api/shop/plan/shortlist", json=payload, headers=ME)


def test_shortlist_fits_meals_and_works_out_facts(library):
    res = _shortlist(library)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["slots"] == {"breakfast": 1, "dinner": 3}
    assert "pool" not in body  # every fitting recipe stays on the server
    breakfast = body["candidates"]["breakfast"]
    assert [c["title"] for c in breakfast] == ["Pancakes"]
    assert breakfast[0]["copies"] == 2
    dinners = {c["title"]: c for c in body["candidates"]["dinner"]}
    # Peanuts are always excluded; cookies are dessert.
    assert set(dinners) == {"Taco Soup", "Shepherds Pie"}
    assert dinners["Taco Soup"]["shared"] == {"ground beef": 1}
    assert dinners["Taco Soup"]["perishables"] == ["ground beef", "cilantro"]
    assert dinners["Taco Soup"]["sale_savings"] == 0.0  # sale isn't a priority here
    notes = " ".join(body["notes"])
    assert "Only 2 recipes fit dinner for 3 meals" in notes
    assert "1 duplicate" in notes
    assert "1 left out" in notes


def test_max_minutes_and_leftovers_notes(library):
    body = _shortlist(library, max_minutes=60,
                      priorities=["variety", "quick", "pantry"]).json()
    assert [c["title"] for c in body["candidates"]["dinner"]] == ["Taco Soup"]
    notes = " ".join(body["notes"])
    # Leftovers are the planner's call, so it may fill the other dinners with them.
    assert "Only 1 recipe fit dinner for 3 meals, so some will repeat or be leftovers." in notes
    assert "no servings" in notes


@pytest.mark.parametrize("body, detail", [
    ({"priorities": ["protein"]}, "coming soon"),
    ({"priorities": ["quick", "quick"]}, "different"),
    ({"meals": {"breakfast": 0}}, "at least one"),
])
def test_bad_forms_are_refused(library, body, detail):
    res = _shortlist(library, **body)
    assert res.status_code == 400
    assert detail in res.json()["detail"]


def test_options_mark_coming_soon(library):
    body = library.get("/api/shop/plan/options", headers=ME).json()
    by_id = {p["id"]: p for p in body["priorities"]}
    assert by_id["sale"]["available"] and "leftovers" not in by_id
    assert by_id["favorites"]["available"] and not by_id["kid_friendly"]["available"]
    assert body["default_servings"] == 4


def test_seed_recipes_use_the_seed_files_meal_type():
    from app.modules.recipes.seed_import import seed_meal_tags
    from app.modules.shop.meal_plan import SEED_DOC, _seed_meals, meal_types

    assert seed_meal_tags("Dinner; Main Course") == ["dinner"]
    assert seed_meal_tags("Main Course; Soup") == ["dinner", "lunch"]
    assert seed_meal_tags("") == []
    title, tags = next(iter(_seed_meals().items()))
    seeded = _recipe(title.title(), source_doc=SEED_DOC)
    assert meal_types(seeded) == (tags, False)
    # Hand-set tags still win.
    seeded.tags = ["breakfast"]
    assert meal_types(seeded) == (["breakfast"], False)


def test_quick_dinners_count_as_lunch():
    from app.modules.shop.meal_plan import meal_types

    assert meal_types(_recipe("Chicken Picatta", total_time_minutes=30))[0] == ["dinner", "lunch"]
    assert meal_types(_recipe("Chicken Picatta", total_time_minutes=31))[0] == ["dinner"]
    assert meal_types(_recipe("Chicken Picatta"))[0] == ["dinner"]  # time unknown
    assert meal_types(_recipe("Taco Soup", total_time_minutes=20))[0] == ["lunch", "dinner"]


def _candidates(n=60):
    """n dinners: savings on every third, times rising, servings varied."""
    from app.modules.shop.schemas import MealCandidate

    return [
        MealCandidate(
            recipe_id=f"r{i:02}", title=f"Recipe {i:02}", meal_types=["dinner"],
            meal_types_guessed=False, total_time_minutes=10 + i,
            servings=2 + i % 7, cuisine=["italian", "mexican", "thai", None][i % 4],
            sale_savings=float(i) if i % 3 == 0 else 0.0,
            pantry=["salt"] if i % 5 == 0 else [],
        )
        for i in range(n)
    ]


def test_priorities_nominate_the_shortlist_by_rank():
    import random
    from collections import Counter

    from app.modules.shop.meal_plan import SHORTLIST, nominate

    picked = nominate(_candidates(), ["sale", "quick", "pantry"], random.Random(1))
    assert len(picked) == SHORTLIST
    assert len({c.recipe_id for c in picked}) == SHORTLIST
    counts = Counter(c.picked_for for c in picked)
    assert counts == {"sale": 10, "quick": 10, "pantry": 6, "random": 4}
    # Sale picks the biggest savings; quick the shortest times left over.
    sale = sorted((c.sale_savings for c in picked if c.picked_for == "sale"), reverse=True)
    assert sale == [57.0 - 3 * n for n in range(10)]
    quick = [c.total_time_minutes for c in picked if c.picked_for == "quick"]
    assert quick == sorted(quick) and max(quick) < 25
    assert all(c.pantry for c in picked if c.picked_for == "pantry")


def test_no_sale_priority_no_longer_means_alphabetical():
    import random

    from app.modules.shop.meal_plan import nominate

    picked = nominate(_candidates(), ["quick", "variety", "perishables_early"],
                      random.Random(2))
    titles = sorted(c.title for c in picked)
    assert titles != [f"Recipe {i:02}" for i in range(30)]
    # Quick picks the shortest; variety spreads across cuisines.
    quick = [c.total_time_minutes for c in picked if c.picked_for == "quick"]
    assert quick == list(range(10, 20))
    variety = [c.cuisine for c in picked if c.picked_for == "variety"]
    assert len(set(variety)) == 4


def test_unused_picks_go_to_random_and_small_lists_keep_everything():
    import random
    from collections import Counter

    from app.modules.shop.meal_plan import nominate

    # Only 4 recipes are on sale, so sale's spare picks become random ones.
    found = _candidates()
    for c in found:
        c.sale_savings = 1.0 if c.recipe_id in {"r01", "r02", "r03", "r04"} else 0.0
    counts = Counter(c.picked_for for c in nominate(found, ["sale"], random.Random(3)))
    assert counts["sale"] == 4 and sum(counts.values()) == 30

    few = nominate(_candidates(10), ["sale", "quick", "pantry"], random.Random(4))
    assert [c.title for c in few] == [f"Recipe {i:02}" for i in range(10)]


def test_fits_my_calendar_is_coming_soon(library):
    by_id = {p["id"]: p for p in
             library.get("/api/shop/plan/options", headers=ME).json()["priorities"]}
    assert not by_id["calendar"]["available"]
    res = _shortlist(library, priorities=["calendar"])
    assert res.status_code == 400 and "coming soon" in res.json()["detail"]


def test_use_up_favors_measured_perishables():
    import random

    import random

    from app.modules.shop.meal_plan import nominate

    found = _candidates()
    for c in found:
        # Only these measure a perishable with known package sizes, so only
        # they can be added up to whole packages. Rice keeps.
        c.packages = ({"heavy cream": 4.0, "rice": 6.0} if c.recipe_id in {"r05", "r06", "r07"}
                      else {"rice": 6.0})
    picked = nominate(found, ["use_up"], random.Random(5))
    assert {c.recipe_id for c in picked if c.picked_for == "use_up"} == {"r05", "r06", "r07"}


def test_shared_counts_only_shortlisted_recipes(client):
    from app.modules.recipes.store import get_recipe_store
    from app.modules.shop.meal_plan import SHORTLIST

    store = get_recipe_store()
    for i in range(SHORTLIST + 10):
        store.put(_recipe(f"Rice Bowl {i:02}", ("rice", f"topping {i}"),
                          total_time_minutes=20 + i, tags=["dinner"]))
    body = _shortlist(client, meals={"dinner": 3}, priorities=["quick"]).json()
    dinners = body["candidates"]["dinner"]
    assert len(dinners) == SHORTLIST
    # Shared with the other shortlisted recipes, not all 40.
    assert {c["shared"]["rice"] for c in dinners} == {SHORTLIST - 1}


def test_meals_being_made_are_on_the_shortlist_and_checked(library):
    # Cloud Cookies is a dessert, so it's never a dinner candidate on its own.
    body = _shortlist(library, fixed=[{"day": 2, "meal": "dinner", "recipe_id": "cloud-cookies"}])
    assert body.status_code == 200, body.text
    dinners = {c["title"]: c for c in body.json()["candidates"]["dinner"]}
    assert dinners["Cloud Cookies"]["picked_for"] == "fixed"

    res = _shortlist(library, fixed=[{"day": 9, "meal": "dinner", "recipe_id": "taco-soup"}])
    assert res.status_code == 400 and "Plan more dinners" in res.json()["detail"]
    res = _shortlist(library, fixed=[{"day": 1, "meal": "dinner", "recipe_id": "nope"}])
    assert res.status_code == 400 and "isn't in your recipes" in res.json()["detail"]
    twice = [{"day": 1, "meal": "dinner", "recipe_id": "taco-soup"},
             {"day": 1, "meal": "dinner", "recipe_id": "shepherds-pie"}]
    assert _shortlist(library, fixed=twice).status_code == 400


def test_the_calendar_says_which_meals_to_plan(library):
    from app.modules.shop.meal_plan import plan_slots
    from app.modules.shop.schemas import MealPlanRequest

    cal = [{"day": 1, "meal": "dinner"}, {"day": 3, "meal": "dinner"},
           {"day": 3, "meal": "lunch"}, {"day": 7, "meal": "dinner"}]
    req = MealPlanRequest(slots=cal)
    assert req.meals == {"dinner": 3, "lunch": 1}
    assert plan_slots(req) == [(1, "dinner"), (3, "lunch"), (3, "dinner"), (7, "dinner")]
    # Without the calendar, meal n goes on day n.
    assert plan_slots(MealPlanRequest(meals={"dinner": 2})) == [(1, "dinner"), (2, "dinner")]

    body = _shortlist(library, slots=cal, fixed=[{"day": 7, "meal": "dinner",
                                                   "recipe_id": "taco-soup"}])
    assert body.status_code == 200, body.text
    assert body.json()["days"] == 7
    off = _shortlist(library, slots=cal, fixed=[{"day": 2, "meal": "dinner",
                                                  "recipe_id": "taco-soup"}])
    assert off.status_code == 400 and "isn't on the calendar" in off.json()["detail"]
    twice = _shortlist(library, slots=cal + cal[:1])
    assert twice.status_code == 400


def test_the_request_picks_recipes_first(library, monkeypatch):
    from app.modules.rag import service

    def offline(*_a, **_k):
        raise RuntimeError("no index")

    monkeypatch.setattr(service, "search", offline)  # plain word matches instead
    body = _shortlist(library, request="Something with potatoes that packs well").json()
    dinners = body["candidates"]["dinner"]
    assert dinners[0]["title"] == "Shepherds Pie"
    assert dinners[0]["picked_for"] == "request"
    assert all(c["picked_for"] != "request" for c in dinners[1:])
    # Words that say nothing about a recipe ("something", "well") match nothing.
    plain = _shortlist(library, request="Something that packs well").json()
    assert all(c["picked_for"] != "request" for c in plain["candidates"]["dinner"])


def test_request_picks_take_spots_from_the_priorities():
    import random

    from app.modules.shop.meal_plan import nominate

    found = _candidates()
    picked = nominate(found, ["sale", "quick", "share"], random.Random(1), limit=25)
    assert len(picked) == 25


def test_recipes_for_other_meals_can_still_be_found(library):
    """Only dinners on the calendar: breakfasts aren't suggested, but the
    planner can still search for them. Desserts never."""
    from app.modules.shop import meal_plan

    body = _shortlist(library, meals={"dinner": 2}).json()
    assert "Pancakes" not in {c["title"] for c in body["candidates"]["dinner"]}
    _, _, short = meal_plan._saved[body["shortlist_id"]]
    pooled = {c.title for found in short.pool.values() for c in found}
    assert "Pancakes" in pooled and "Cloud Cookies" not in pooled


def test_ratings_reach_the_shortlist(library, monkeypatch):
    """5 stars: always on the shortlist, marked a favorite. "Not for me"
    (0 stars): never planned."""
    from app.modules.shop import meal_plan

    monkeypatch.setattr(meal_plan, "_ratings", lambda _uid: {"taco-soup": 5, "shepherds-pie": 0})
    body = _shortlist(library).json()
    dinners = {c["recipe_id"]: c for c in body["candidates"]["dinner"]}
    assert "shepherds-pie" not in dinners
    assert dinners["taco-soup"]["rating"] == 5
    assert dinners["taco-soup"]["picked_for"] == "favorites"
    assert any("left out" in n for n in body["notes"])


def test_drinks_basics_and_toast_are_not_guessed_as_dinner():
    from app.modules.shop.meal_plan import meal_types

    assert meal_types(_recipe("Mango Lassi")) == (["snack"], True)
    assert meal_types(_recipe("Hard-Boiled Eggs: A No-Fail Method")) == (["side"], True)
    assert meal_types(_recipe("How to Toast Nuts in the Microwave")) == (["side"], True)
    assert meal_types(_recipe("Quick Pickles")) == (["side"], True)
    assert meal_types(_recipe("Cream Cheese & Veggie Toast for One")) == (["breakfast", "lunch"], True)
    assert meal_types(_recipe("Pumpkin French Toast")) == (["breakfast"], True)
    assert meal_types(_recipe("Pesto Pasta")) == (["dinner"], True)


def _protein_meal(title, ingredients, day, leftovers=None):
    from app.modules.shop.schemas import MealCandidate, PlannedMeal

    c = MealCandidate(recipe_id=title, title=title, meal_types=["dinner"],
                      meal_types_guessed=False, ingredients=list(ingredients))
    return c, PlannedMeal(day=day, meal="dinner", recipe_id=title, title=title,
                          leftovers_from_day=leftovers)


def test_three_dinners_in_a_row_of_one_protein_is_a_streak():
    from app.modules.shop.meal_plan import protein_streaks, proteins

    a, pa = _protein_meal("Chicken Tacos", ["chicken breast", "tortillas"], 1)
    b, pb = _protein_meal("Beef Stew", ["chicken broth", "stew beef"], 2)
    c, pc = _protein_meal("Chicken Curry", ["chicken thighs"], 3)
    d, pd = _protein_meal("Steak Salad", ["flank steak"], 4)
    assert proteins(b) == {"beef"} and proteins(d) == {"beef"}
    by_id = {x.recipe_id: x for x in (a, b, c, d)}
    assert protein_streaks([pa, pb, pc, pd], by_id) == []  # broth isn't chicken
    # Leftovers count: they're eaten too.
    left = pa.model_copy(update={"day": 2, "leftovers_from_day": 1})
    assert protein_streaks([pa, left, pc, pd], by_id) == [("chicken", [1, 2, 3])]
    assert protein_streaks([pa, pb, pd.model_copy(update={"day": 3})], by_id) == []
    assert protein_streaks([pa, pb, pd.model_copy(update={"day": 3}),
                            pd.model_copy(update={"day": 4, "leftovers_from_day": 3})],
                           by_id) == [("beef", [2, 3, 4])]
