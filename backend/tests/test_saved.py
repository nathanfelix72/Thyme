""""Save for later": the bookmark on a recipe mark, its endpoints, and the planner trying saved recipes."""

from __future__ import annotations

from datetime import timedelta

from test_busy_days import MON, TUE, TZ, USER, cal, hit, meal, save  # noqa: F401  (fixtures + helpers)

from app.modules.calendar import plan_settings
from app.modules.calendar.agent import run_agent
from app.modules.calendar.schemas import PlanSettings
from app.modules.recipes import marks


def week(*offsets, **kw):
    return PlanSettings(dates=[MON + timedelta(days=i) for i in offsets], **kw)


def library(cal, count=8):
    for i in range(count):
        save(f"r{i}", f"Dinner {i}")
        cal.hits.append(hit(f"r{i}", f"Dinner {i}", score=0.9 - i / 100))


# ---- the store ----------------------------------------------------------------------------------------------

def test_save_unsave_and_list_newest_first(tmp_data):
    store = marks.LocalRecipeMarkStore(tmp_data / "marks") if False else marks.get_recipe_mark_store()
    assert marks.RecipeMark(user_id="u", recipe_id="r").saved is False  # records from before default to not saved
    marks.set_saved("u", "me", "a", True, store)
    marks.set_saved("u", "shared", "thyme-b", True, store)
    first = store.get("u", "me#a").saved_at
    marks.set_saved("u", "me", "a", True, store)  # saving again keeps its place
    assert store.get("u", "me#a").saved_at == first
    assert [m.recipe_id for m in marks.saved_marks("u", store)] == ["thyme-b", "a"]
    marks.set_saved("u", "shared", "thyme-b", False, store)
    assert [m.recipe_id for m in marks.saved_marks("u", store)] == ["a"]
    assert store.get("u", "shared#thyme-b").saved_at is None


def test_rating_a_saved_recipe_takes_it_out_of_saved(tmp_data):
    marks.set_saved("u", "me", "a", True)
    marks.set_notes("u", "me", "a", "looks good")
    assert marks.set_rating("u", "me", "a", None).removed_from_saved is False  # clearing stars isn't trying it
    result = marks.set_rating("u", "me", "a", 4)
    assert result.removed_from_saved is True and result.saved is False and result.notes == "looks good"
    assert marks.saved_marks("u") == []
    assert marks.set_rating("u", "me", "a", 5).removed_from_saved is False


# ---- the endpoints ------------------------------------------------------------------------------------------

def test_saved_endpoints(client):
    save("a", "Dinner A")
    assert client.put("/api/recipes/marks/me/nope/saved", json={"saved": True}).status_code == 404
    assert client.put("/api/recipes/marks/me/a/saved", json={"saved": True}).json()["saved"] is True
    assert [r["recipe_id"] for r in client.get("/api/recipes/marks/saved").json()["saved"]] == ["a"]
    assert client.get("/api/recipes/marks").json()["marks"][0]["saved"] is True
    rated = client.put("/api/recipes/marks/me/a/rating", json={"rating": 5}).json()
    assert rated["removed_from_saved"] is True and rated["saved"] is False
    client.put("/api/recipes/marks/me/a/saved", json={"saved": True})  # Undo
    assert client.get("/api/recipes/marks/saved").json()["saved"][0]["recipe_id"] == "a"
    assert client.put("/api/recipes/marks/me/a/saved", json={"saved": False}).json()["saved"] is False
    assert client.get("/api/recipes/marks/saved").json() == {"saved": []}


# ---- the planner --------------------------------------------------------------------------------------------

def saved(*ids):
    for recipe_id in ids:
        marks.set_saved(USER, "me", recipe_id, True)


def picked(plan):
    return [m["recipe_id"] for m in plan["meals"] if m.get("saved_pick")]


def test_the_planner_includes_saved_recipes_when_asked(cal):
    library(cal)
    for i, title in enumerate(["Saved Soup", "Saved Pasta", "Saved Stew"]):
        save(f"s{i}", title)
        saved(f"s{i}")
    assert picked(run_agent(USER, "Plan my dinners", TZ, [], week(0, 1))["data"]) == []  # only when asked
    two = run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, aims=["calendar", "saved"]))["data"]
    assert picked(two) == ["s2"]  # a short week gets one, the newest saved
    five = run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, 2, 3, 4, aims=["calendar", "saved"]))["data"]
    assert sorted(picked(five)) == ["s1", "s2"] and five["saved_requested"] is True
    assert len({m["recipe_id"] for m in five["meals"]}) == 5


def test_a_saved_recipe_must_fit_the_night_and_the_cook_limit(cal):
    library(cal)
    save("long", "Saved Roast", minutes=110)
    save("quick", "Saved Wrap", minutes=20)
    saved("quick", "long")  # the long one is newest
    cal.busy[MON] = [("06:00", "20:00")]
    plan = run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, aims=["calendar", "saved"], max_minutes=30))["data"]
    assert picked(plan) == ["quick"]
    assert meal(plan, TUE)["recipe_id"] == "quick"  # not the night with no time


def test_the_prompt_can_ask_for_something_saved():
    for text in ["include something I saved", "Dinners this week, try one of my saved recipes", "use a saved recipe"]:
        assert plan_settings.asks_for_saved(text), text
    for text in ["Dinners Monday to Friday", "save money this week", "I saved room for dessert"]:
        assert not plan_settings.asks_for_saved(text), text


def test_a_saved_dessert_or_breakfast_is_not_planned_for_dinner(cal):
    library(cal)
    save("waffles", "Saved Waffles", minutes=20, tags=("breakfast",))
    save("soup", "Saved Soup", minutes=20)
    saved("soup", "waffles")
    plan = run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, aims=["calendar", "saved"]))["data"]
    assert picked(plan) == ["soup"]


def test_an_untagged_saved_recipe_still_counts_as_a_dinner(cal):
    library(cal)
    save("mine", "My Own Dish", minutes=20, tags=())
    saved("mine")
    assert picked(run_agent(USER, "Plan my dinners", TZ, [], week(0, 1, aims=["calendar", "saved"]))["data"]) == ["mine"]
