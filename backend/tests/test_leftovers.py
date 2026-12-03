"""Leftover-aware planning: leftovers in the pantry, use-by dates, leftovers nights, perishables."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from test_busy_days import MON, TUE, WED, USER, at, cal, draft, edit, hit, meal, save  # noqa: F401  (fixtures + helpers)
from test_budget import _clean_cache, kroger, match  # noqa: F401  (fixtures)

from app.modules import pantry
from app.modules.budget import planning
from app.modules.calendar import busy_days
from app.modules.recipes.schemas import Recipe

TODAY = date(2030, 3, 1)
TH = MON + timedelta(days=3)


def household(client, n):
    assert client.put("/api/settings", json={"default_servings": n}).status_code == 200


def leftover(title="Zuppa Toscana", servings=4, *, made=TODAY, use_by=None, available_on=None, recipe_id=None):
    return pantry.add_leftover(USER, title=title, servings=servings, recipe_id=recipe_id, made_on=made, use_by=use_by, available_on=available_on)


# ---- creating leftovers -----------------------------------------------------------------------------------


def test_a_leftover_is_a_pantry_item_with_servings_and_a_use_by_date(tmp_data):
    item = leftover()
    assert (item["name"], item["quantity"], item["category"], item["kind"]) == ("Leftover Zuppa Toscana", "4 servings", "leftovers", "leftover")
    assert item["servings"] == 4 and item["made_on"] == "2030-03-01" and item["available_on"] is None
    assert item["use_by"] == (TODAY + timedelta(days=pantry.LEFTOVER_USE_BY_DAYS)).isoformat() == "2030-03-04"


def test_the_use_by_default_is_a_named_constant_and_can_be_changed(tmp_data, monkeypatch):
    assert pantry.LEFTOVER_USE_BY_DAYS == 3
    assert leftover(use_by=date(2030, 3, 10))["use_by"] == "2030-03-10"
    monkeypatch.setattr(pantry, "LEFTOVER_USE_BY_DAYS", 5)
    assert leftover("Chili", made=TODAY)["use_by"] == "2030-03-06"


@pytest.mark.parametrize("title,servings", [("", 4), ("  ", 4), ("Soup", 0), ("Soup", 100), ("Soup", -1)])
def test_bad_leftovers_are_rejected(tmp_data, title, servings):
    with pytest.raises(ValueError):
        pantry.add_leftover(USER, title=title, servings=servings)
    assert pantry.list_items(USER, include_leftovers=True) == []


def test_saving_the_same_meals_leftovers_again_updates_instead_of_adding(tmp_data):
    a = leftover(servings=4, recipe_id="r1")
    b = leftover(servings=2, recipe_id="r1")
    assert a["id"] == b["id"] and len(pantry.list_items(USER, include_leftovers=True)) == 1 and b["servings"] == 2
    leftover(servings=3, recipe_id="r1", made=TODAY + timedelta(days=7))  # another day: another batch
    assert len(pantry.list_items(USER, include_leftovers=True)) == 2


def test_leftovers_are_not_ingredients(client):
    leftover()
    pantry.add_item(USER, "Eggs")
    assert [i["name"] for i in pantry.list_items(USER)] == ["Eggs"]  # what every ingredient lookup sees
    assert {i["name"] for i in pantry.list_items(USER, include_leftovers=True)} == {"Eggs", "Leftover Zuppa Toscana"}
    # Find's "only what's in my pantry" sees an empty ingredient pantry when all you have is leftovers.
    pantry.remove_item(USER, pantry.list_items(USER)[0]["id"])
    res = client.post("/api/rag/search", json={"include_web": False, "pantry_only": True}).json()
    assert res["pantry_empty"] is True


# ---- the API ------------------------------------------------------------------------------------------------


def test_the_api_creates_lists_edits_and_removes_leftovers(client):
    made = client.post("/api/pantry/leftovers", json={"title": "Chili", "servings": 5, "made_on": "2030-03-01"})
    assert made.status_code == 200
    item = made.json()
    assert item["name"] == "Leftover Chili" and item["servings"] == 5 and item["use_by"] == "2030-03-04" and item["kind"] == "leftover"
    listed = client.get("/api/pantry?today=2030-03-02").json()["items"]
    assert [i["id"] for i in listed] == [item["id"]] and listed[0]["expired"] is False
    patched = client.patch(f"/api/pantry/{item['id']}", json={"servings": 3, "use_by": "2030-03-09"}).json()
    assert patched["servings"] == 3 and patched["quantity"] == "3 servings" and patched["use_by"] == "2030-03-09"
    assert client.patch("/api/pantry/nope", json={"servings": 2}).status_code == 404
    assert client.patch(f"/api/pantry/{item['id']}", json={"servings": 0}).status_code == 422
    assert client.delete(f"/api/pantry/{item['id']}").status_code == 200
    assert client.get("/api/pantry").json()["items"] == []


def test_expired_and_not_yet_made_leftovers_are_flagged(client):
    client.post("/api/pantry/leftovers", json={"title": "Old", "servings": 4, "made_on": "2030-02-20"})  # use by 2030-02-23
    pantry.add_leftover(USER, title="Planned", servings=4, made_on=date(2030, 3, 5), available_on=date(2030, 3, 5))
    flags = {i["name"]: (i["expired"], i["expected"]) for i in client.get("/api/pantry?today=2030-03-02").json()["items"]}
    assert flags == {"Leftover Old": (True, False), "Leftover Planned": (False, True)}


def test_ordinary_pantry_items_are_unchanged(client):
    item = client.post("/api/pantry", json={"name": "Rice", "quantity": "2 cups"}).json()
    assert item["kind"] is None and item["servings"] is None and item["expired"] is False


def test_eating_leftovers_uses_up_the_households_servings(client):
    household(client, 4)
    item = leftover(servings=6)
    left = client.post(f"/api/pantry/leftovers/{item['id']}/use", json={}).json()["remaining"]
    assert left["servings"] == 2
    assert client.post(f"/api/pantry/leftovers/{item['id']}/use", json={}).json()["remaining"] is None  # 2 left < 4: all gone
    assert pantry.list_items(USER, include_leftovers=True) == []
    assert client.post("/api/pantry/leftovers/nope/use", json={}).json()["remaining"] is None


def test_leftovers_a_plan_will_make_are_added_for_the_day_they_are_made(client):
    household(client, 4)
    save("big", "Big Pot Chili", servings=8)
    res = client.post("/api/pantry/leftovers/expected", json={"recipe_id": "big", "meal_date": "2030-03-05"}).json()
    assert res["created"] is True
    item = res["item"]
    assert item["name"] == "Leftover Big Pot Chili" and item["servings"] == 4  # 8 - household of 4
    assert (item["available_on"], item["made_on"], item["use_by"]) == ("2030-03-05", "2030-03-05", "2030-03-08")
    again = client.post("/api/pantry/leftovers/expected", json={"recipe_id": "big", "meal_date": "2030-03-05"}).json()
    assert again["item"]["id"] == item["id"] and len(pantry.list_items(USER, include_leftovers=True)) == 1  # approving twice doesn't duplicate


@pytest.mark.parametrize("servings,yield_text", [(4, None), (3, None), (None, None), (24, "24 cookies")])
def test_no_expected_leftovers_when_there_is_nothing_extra(client, servings, yield_text):
    household(client, 4)
    save("r", "Dish", servings=servings, yield_text=yield_text)
    assert client.post("/api/pantry/leftovers/expected", json={"recipe_id": "r", "meal_date": "2030-03-05"}).json() == {"created": False, "item": None}
    assert client.post("/api/pantry/leftovers/expected", json={"recipe_id": "ghost", "meal_date": "2030-03-05"}).json()["created"] is False
    assert pantry.list_items(USER, include_leftovers=True) == []


def test_usable_leftovers_respect_servings_dates_and_order(tmp_data):
    leftover("Soon", 4, made=TODAY, use_by=date(2030, 3, 6))
    leftover("Later", 6, made=TODAY, use_by=date(2030, 3, 9))
    leftover("Small", 2, made=TODAY, use_by=date(2030, 3, 9))  # not enough for 4
    leftover("Old", 4, made=TODAY, use_by=date(2030, 3, 2))  # expired by the 5th
    leftover("Tomorrow", 4, made=TODAY, use_by=date(2030, 3, 9), available_on=date(2030, 3, 6))  # not made yet on the 5th
    names = lambda day: [i["name"] for i in pantry.usable_leftovers(USER, day, 4)]  # noqa: E731
    assert names(date(2030, 3, 5)) == ["Leftover Soon", "Leftover Later"]  # soonest use-by first
    assert names(date(2030, 3, 6)) == ["Leftover Soon", "Leftover Later", "Leftover Tomorrow"]
    assert names(date(2030, 3, 7)) == ["Leftover Later", "Leftover Tomorrow"]  # Soon expired
    assert names(date(2030, 3, 10)) == []


# ---- the planner: a leftovers night -----------------------------------------------------------------------------------


def busy_tuesday(cal):
    cal.busy[TUE] = [("06:00", "23:00")]


def test_a_busy_day_offers_the_leftovers_you_have_and_costs_nothing(client, cal, kroger):
    household(client, 4)
    save("n1", "Lemon Chicken", ingredients=["chicken_breast"], servings=4)
    cal.hits = [hit("n1", "Lemon Chicken")]
    item = leftover("Zuppa Toscana", 4, made=MON - timedelta(days=1), use_by=TUE + timedelta(days=1))
    busy_tuesday(cal)
    plan = draft(MON, days=2)
    tue = meal(plan, TUE)
    assert tue["plan_mode"] == "pantry_leftovers" and tue["pantry_item_id"] == item["id"] and tue["events"] == []
    assert tue["meal_name"] == "Leftover Zuppa Toscana" and tue["servings"] == 4 and "recipe_id" not in tue
    ids = [o["id"] for o in tue["busy_options"]]
    assert f"pantry_leftovers:{item['id']}" in ids and ids[-1] == "skip"
    assert "batch" not in meal(plan, MON)  # the double-batch way isn't needed: it's preferred only when nothing is in the pantry
    assert plan["budget"]["meals"][0]["recipe_id"] == "n1" and len(plan["budget"]["meals"]) == 1  # the leftovers night adds no line and no cost


def test_without_pantry_leftovers_nothing_changes(client, cal):
    save("n1", "Lemon Chicken")
    cal.hits = [hit("n1", "Lemon Chicken")]
    busy_tuesday(cal)
    tue = meal(draft(MON, days=2), TUE)
    assert tue["plan_mode"] == "leftovers" and "pantry_item_id" not in tue  # the earlier double-batch option, as before


@pytest.mark.parametrize("kwargs", [
    dict(servings=2),  # not enough for a household of 4
    dict(use_by=MON),  # already expired by Tuesday
    dict(available_on=TUE + timedelta(days=1)),  # not made until after Tuesday
])
def test_leftovers_that_will_not_do_are_ignored(client, cal, kwargs):
    household(client, 4)
    leftover("Zuppa Toscana", **{"servings": 4, "use_by": TUE + timedelta(days=2), **kwargs})
    busy_tuesday(cal)
    plan = draft(TUE, days=1)
    assert meal(plan, TUE)["status"] in ("unavailable", "no_matching_recipe")


def test_one_leftover_is_used_for_only_one_night(client, cal):
    household(client, 4)
    leftover("Zuppa Toscana", 4, made=MON, use_by=WED + timedelta(days=1))
    cal.busy[TUE] = [("06:00", "23:00")]
    cal.busy[WED] = [("06:00", "23:00")]
    plan = draft(TUE, days=2)
    modes = {meal(plan, TUE)["plan_mode"], meal(plan, WED).get("plan_mode")}
    assert "pantry_leftovers" in modes and sum(m.get("plan_mode") == "pantry_leftovers" for m in plan["meals"]) == 1


def test_a_soon_to_expire_leftover_beats_a_slow_cooker(client, cal):
    household(client, 4)
    save("sc", "Slow Cooker Chili", minutes=360, styles=["slow_cooker"], hands_on=20)
    leftover("Zuppa Toscana", 4, made=MON, use_by=TUE)  # last day
    cal.busy[TUE] = [("13:00", "20:00")]
    tue = meal(draft(TUE, days=1), TUE)
    assert tue["plan_mode"] == "pantry_leftovers"
    assert "slow_cooker:sc" in [o["id"] for o in tue["busy_options"]]  # the other way is still there to switch to


@pytest.mark.parametrize("text", ["use leftovers on Tuesday", "Use the leftovers for Tuesday", "use my leftover soup on Tuesday", "leftovers night on Tuesday", "use the Zuppa leftovers on Tuesday"])
def test_chat_phrases_for_a_leftovers_night(text):
    assert busy_days.parse(text) == ("pantry_leftovers", "Tuesday")


def test_make_tuesday_leftovers_is_still_the_double_batch_command():
    assert busy_days.parse("make Tuesday leftovers") == ("leftovers", "Tuesday")
    assert busy_days.parse("leftovers for Tuesday") == ("leftovers", "Tuesday")


def test_use_leftovers_on_a_day_switches_it_over(client, cal):
    household(client, 4)
    save("n1", "Lemon Chicken")
    save("n2", "Beef Tacos", minutes=30)
    cal.hits = [hit("n1", "Lemon Chicken"), hit("n2", "Beef Tacos", 30, 0.8)]
    plan = draft(MON, days=2)
    assert meal(plan, TUE)["status"] == "proposed"
    item = leftover("Zuppa Toscana", 4, made=MON - timedelta(days=1), use_by=TUE + timedelta(days=2))
    result = edit(plan, "use leftovers on Tuesday")
    tue = meal(result.plan, TUE)
    assert tue["status"] == "busy_day" and tue["plan_mode"] == "pantry_leftovers" and tue["pantry_item_id"] == item["id"]
    assert "leftovers night" in result.message and "Zuppa Toscana" in result.message and "No cooking" in result.message
    assert meal(result.plan, MON)["status"] == "proposed"  # nothing else changed
    switched = edit(result.plan, "skip Tuesday").plan  # and it can be switched away again
    assert meal(switched, TUE)["plan_mode"] == "skip"


def test_use_leftovers_with_none_to_use_says_so_and_changes_nothing(client, cal):
    household(client, 4)
    save("n1", "Lemon Chicken")
    cal.hits = [hit("n1", "Lemon Chicken")]
    plan = draft(MON, days=2)
    result = edit(plan, "use leftovers on Monday")
    assert "don't have leftovers" in result.message and result.plan == plan


def test_a_normal_day_before_the_use_by_date_gets_an_offer_not_a_change(client, cal):
    household(client, 4)
    save("n1", "Lemon Chicken")
    save("n2", "Beef Tacos", minutes=30)
    save("n3", "Pesto Pasta", minutes=25)
    cal.hits = [hit("n1", "Lemon Chicken"), hit("n2", "Beef Tacos", 30, 0.8), hit("n3", "Pesto Pasta", 25, 0.7)]
    item = leftover("Zuppa Toscana", 4, made=MON - timedelta(days=1), use_by=WED)
    plan = draft(MON, days=3)
    assert [m["status"] for m in plan["meals"]] == ["proposed"] * 3  # no meal was replaced
    assert plan["leftover_offers"] == [{"item_id": item["id"], "name": "Leftover Zuppa Toscana", "servings": 4, "use_by": WED.isoformat(), "date": TUE.isoformat()}]


def test_no_offer_when_it_is_expired_too_small_outside_the_window_or_a_busy_day_has_it(client, cal):
    household(client, 4)
    save("n1", "Lemon Chicken")
    save("n2", "Beef Tacos", minutes=30)
    cal.hits = [hit("n1", "Lemon Chicken"), hit("n2", "Beef Tacos", 30, 0.8)]
    leftover("Small", 2, made=MON, use_by=TUE)
    leftover("Late", 4, made=MON, use_by=MON + timedelta(days=20))
    leftover("Gone", 4, made=MON - timedelta(days=9), use_by=MON - timedelta(days=1))
    assert "leftover_offers" not in draft(MON, days=2)
    # a busy day takes the leftover as an option, so it isn't also offered on a normal day
    cal.busy[TUE] = [("06:00", "23:00")]
    item = leftover("Zuppa Toscana", 4, made=MON - timedelta(days=1), use_by=WED)
    plan = draft(MON, days=3)
    assert meal(plan, TUE)["status"] == "busy_day" and item["id"] not in [o["item_id"] for o in plan.get("leftover_offers", [])]


# ---- perishables ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name,category,perishable", [
    ("fresh basil", "herb", True), ("basil", "herb", True), ("cilantro", None, True), ("spinach", None, True), ("baby spinach", "vegetable", True),
    ("tomatoes", None, True), ("avocado", "produce", True), ("milk", "dairy", True), ("heavy cream", None, True), ("sour cream", "dairy", True),
    ("cheddar cheese", "cheese", True), ("eggs", "egg", True), ("coconut milk", None, True), ("chicken broth", "broth", True), ("vegetable stock", None, True),
    ("carrots", "vegetables", True), ("apples", "fruit", True),
    ("dried basil", "herb", False), ("dried oregano", "herb", False), ("garlic powder", "spice", False), ("canned tomatoes", "canned_vegetables", False),
    ("diced tomatoes", None, False), ("tomato paste", None, False), ("sun-dried tomatoes", None, False), ("frozen peas", None, False),
    ("olive oil", "oil", False), ("rice", "grain", False), ("spaghetti", "pasta", False), ("flour", "baking", False), ("balsamic vinegar", None, False),
    ("bbq sauce", "sauce", False), ("ranch dressing", "dairy", False), ("chicken breast", "poultry", False), ("black beans", None, False),
])
def test_what_counts_as_perishable(name, category, perishable):
    assert planning.is_perishable(name, category) is perishable


def test_the_perishable_bonus_is_a_named_constant():
    assert planning.PERISHABLE_INGREDIENT_BONUS > 0 and "dairy" in planning.PERISHABLE_CATEGORIES and "produce" in planning.PERISHABLE_CATEGORIES


@pytest.fixture()
def shop(kroger):
    for term, price in {"basil": 2.0, "chicken breast": 10.0, "olive oil": 6.0, "tomato": 1.0}.items():
        kroger.by_term[term] = [match(term, regular=price)]
    save("plan", "Basil Chicken", ingredients=["basil", "chicken_breast"])
    save("herby", "Basil Pasta", ingredients=["basil", "olive_oil"])  # reuses the perishable basil
    save("meaty", "Chicken Salad", ingredients=["chicken_breast", "olive_oil"])  # reuses non-perishable chicken
    return kroger


def test_a_recipe_is_credited_for_perishables_the_plan_already_bought(shop):
    session, _ = planning.open_session(USER)
    assert session.perishable_share_bought("herby", ["plan"]) == pytest.approx(2.0 / 8.0)  # basil's $2 of the recipe's $8
    assert session.perishable_share_bought("meaty", ["plan"]) == 0.0  # chicken is shared but not perishable
    assert session.perishable_share_bought("herby", []) == 0.0  # nothing bought yet


def test_the_bonus_adds_to_the_shared_ingredient_weight(shop, monkeypatch):
    class Rng:
        def choices(self, population, weights, k):
            self.weights = list(weights)
            return [population[0]]

    def weights(bonus):
        monkeypatch.setattr(planning, "PERISHABLE_INGREDIENT_BONUS", bonus)
        session, _ = planning.open_session(USER)
        session.weekly = 100.0
        session.plan_ids = ["plan"]
        rng = Rng()
        session.picker(2, rng)([{"recipe_id": "herby", "status": "proposed"}, {"recipe_id": "meaty", "status": "proposed"}])
        return rng.weights

    off, on = weights(0.0), weights(1.0)
    assert on[0] > off[0]  # the basil recipe gains
    assert on[1] == pytest.approx(off[1])  # the chicken recipe doesn't: its shared ingredient isn't perishable
    assert on[0] - off[0] == pytest.approx(2 * (2.0 / 8.0))  # rank weight 2 x the bonus x its perishable share
