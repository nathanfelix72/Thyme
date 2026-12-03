"""Scoring a plan on each priority, and the swaps code finds (no AI)."""

from __future__ import annotations

import pytest


def _c(rid, meal="dinner", **facts):
    from app.modules.shop.schemas import MealCandidate

    return MealCandidate(recipe_id=rid, title=rid.title(), meal_types=[meal],
                         meal_types_guessed=False, **facts)


def _p(day, rid, meal="dinner", leftovers=None):
    from app.modules.shop.schemas import PlannedMeal

    return PlannedMeal(day=day, meal=meal, recipe_id=rid, title=rid.title(),
                       leftovers_from_day=leftovers)


def _short(*candidates, dinners=3):
    from app.modules.shop.schemas import MealShortlist

    short = MealShortlist(slots={"dinner": dinners})
    for c in candidates:
        short.candidates.setdefault(c.meal_types[0], []).append(c)
    return short


def _scores(plan, short, priorities):
    from app.modules.shop.meal_plan import score_plan

    card = score_plan(plan, short, priorities)
    return card, {p.id: p for p in card.priorities}


def test_sale_is_scored_against_the_best_the_shortlist_allows():
    short = _short(_c("soup", sale_savings=1.0), _c("pie", sale_savings=0.0),
                   _c("chili", sale_savings=6.0), _c("tacos", sale_savings=3.0))
    _, s = _scores([_p(1, "soup"), _p(2, "pie")], short, ["sale"])
    # Two recipes cooked: the best two save $9, this plan $1.
    assert s["sale"].score == pytest.approx(11.1)
    assert s["sale"].detail == "$1.00 saved"
    # Leftovers don't count a recipe's savings twice.
    _, s = _scores([_p(1, "chili"), _p(2, "chili", leftovers=1)], short, ["sale"])
    assert s["sale"].score == 100.0


def test_unmeasurable_priorities_are_left_out_of_the_total():
    short = _short(_c("soup", sale_savings=None, total_time_minutes=30),
                   _c("pie", sale_savings=None, total_time_minutes=90))
    card, s = _scores([_p(1, "soup")], short, ["sale", "quick", "calendar"])
    assert s["sale"].score is None and "aren't matched" in s["sale"].detail
    assert s["calendar"].score is None
    assert s["quick"].score == 100.0
    assert card.total == 100.0  # quick alone


def test_total_weighs_priorities_3_3_2_1():
    short = _short(_c("soup", total_time_minutes=30, sale_savings=0.0, pantry=["salt"]),
                   _c("pie", total_time_minutes=90, sale_savings=5.0, pantry=[]))
    # Quickest (quick 100), saves nothing (sale 0), uses the only pantry item (100).
    card, s = _scores([_p(1, "soup")], short, ["quick", "sale", "pantry"])
    assert [(p.weight, p.score) for p in card.priorities] == [(3, 100.0), (3, 0.0), (2, 100.0)]
    assert card.total == pytest.approx((3 * 100 + 0 + 2 * 100) / 8, abs=0.1)


def test_quick_share_use_up_and_specialty():
    short = _short(
        _c("soup", total_time_minutes=20, ingredients=["beef", "beans"],
           amounts={"beef": "1 lb"}),
        _c("pie", total_time_minutes=80, ingredients=["beef", "potato"],
           amounts={"beef": "1 lb", "potato": "2"}),
        _c("salad", total_time_minutes=10, ingredients=["lettuce", "saffron"]),
    )
    _, s = _scores([_p(1, "soup"), _p(2, "pie")], short,
                   ["quick", "share", "use_up", "avoid_specialty"])
    assert s["quick"].detail == "50 min on average"
    # The quickest two average 15 min and the slowest two 50: this is the slowest.
    assert s["quick"].score == 0.0
    assert s["share"].detail == "2 of 4 ingredients used by more than one meal"
    assert s["share"].score == 50.0
    assert s["avoid_specialty"].detail == "2 ingredients used by only one meal"


def test_perishables_early_and_variety():
    short = _short(
        _c("fish tacos", ingredients=["fish"], perishables=["fish"], cuisine="Mexican"),
        _c("burritos", ingredients=["beans"], cuisine="Mexican"),
        _c("curry", ingredients=["lentils"], cuisine="Indian"),
    )
    early = [_p(1, "fish tacos"), _p(2, "curry"), _p(3, "burritos")]
    late = [_p(1, "burritos"), _p(2, "curry"), _p(3, "fish tacos")]
    _, s = _scores(early, short, ["perishables_early", "variety"])
    assert s["perishables_early"].score == 100.0
    assert s["variety"].score == 100.0  # Mexican on days 1 and 3 isn't nearby
    _, s = _scores(late, short, ["perishables_early"])
    assert s["perishables_early"].score == 0.0
    together = [_p(1, "fish tacos"), _p(2, "burritos"), _p(3, "curry")]
    _, s = _scores(together, short, ["variety"])
    assert s["variety"].score == 50.0  # 1 of 2 nearby pairs repeats
    assert s["variety"].detail == "1 nearby repeat of a protein or cuisine"


def test_swaps_put_the_biggest_gain_first_one_slot_per_recipe():
    from app.modules.shop.meal_plan import best_swaps

    short = _short(_c("soup", sale_savings=1.0), _c("pie", sale_savings=0.0),
                   _c("chili", sale_savings=6.0), _c("tacos", sale_savings=3.0))
    swaps = best_swaps("sale", [_p(1, "soup"), _p(2, "pie")], short, ["sale"])
    # Chili is offered once, where it gains most (replacing pie); tacos
    # then takes the other slot.
    assert [(w.day, w.recipe_id, w.replaces) for w in swaps] == [
        (2, "chili", "Pie"), (1, "tacos", "Soup")]
    assert swaps[0].gain == pytest.approx(66.7)
    assert swaps[0].total_change == swaps[0].gain  # sale is the only priority


def test_swaps_leave_leftovers_alone_and_report_the_cost_to_the_total():
    from app.modules.shop.meal_plan import best_swaps

    short = _short(
        _c("soup", sale_savings=0.0, total_time_minutes=20),
        _c("pie", sale_savings=0.0, total_time_minutes=30),
        _c("roast", sale_savings=8.0, total_time_minutes=180),
    )
    plan = [_p(1, "soup"), _p(2, "soup", leftovers=1), _p(3, "pie")]
    # use_up and pantry can't be measured here, so quick (3) and sale (1) count.
    swaps = best_swaps("sale", plan, short, ["quick", "use_up", "pantry", "sale"])
    assert [(w.day, w.recipe_id) for w in swaps] == [(3, "roast")]
    assert swaps[0].gain == 100.0
    assert swaps[0].total_change < 0  # quick (weight 3) loses more than sale (1) gains


def test_no_swaps_for_an_unmeasured_priority():
    from app.modules.shop.meal_plan import best_swaps

    short = _short(_c("soup"), _c("pie"))
    assert best_swaps("calendar", [_p(1, "soup")], short, ["calendar"]) == []


def test_optimize_finds_the_best_scoring_plan():
    from app.modules.shop.meal_plan import optimize, score_plan

    short = _short(_c("soup", sale_savings=1.0), _c("pie", sale_savings=0.0),
                   _c("chili", sale_savings=6.0), _c("tacos", sale_savings=3.0), dinners=2)
    plan = optimize([(1, "dinner"), (2, "dinner")], short, ["sale"])
    assert {p.recipe_id for p in plan} == {"chili", "tacos"}
    assert score_plan(plan, short, ["sale"]).total == 100.0
    assert all(p.leftovers_from_day is None for p in plan)  # leftovers: the agent's call


def test_optimize_moves_perishables_early_and_reuses_only_when_short():
    from app.modules.shop.meal_plan import optimize

    short = _short(_c("fish", ingredients=["fish"], perishables=["fish"]),
                   _c("beans", ingredients=["beans"]), _c("rice", ingredients=["rice"]))
    plan = optimize([(1, "dinner"), (2, "dinner"), (3, "dinner")], short, ["perishables_early"])
    assert plan[0].recipe_id == "fish"
    assert len({p.recipe_id for p in plan}) == 3
    # One recipe for two dinners: it's cooked twice rather than leaving a gap.
    few = _short(_c("soup"), dinners=2)
    assert [p.recipe_id for p in optimize([(1, "dinner"), (2, "dinner")], few, ["quick"])] == [
        "soup", "soup"]


def test_optimize_and_swaps_keep_the_meals_being_made():
    from app.modules.shop.meal_plan import best_swaps, optimize

    short = _short(_c("soup", sale_savings=0.0), _c("chili", sale_savings=6.0),
                   _c("tacos", sale_savings=3.0), dinners=2)
    plan = optimize([(1, "dinner"), (2, "dinner")], short, ["sale"],
                    fixed={(1, "dinner"): "soup"})
    assert [p.recipe_id for p in plan] == ["soup", "chili"]
    # Without the fixed soup, chili and tacos would be best; soup stays.
    swaps = best_swaps("sale", plan, short, ["sale"], fixed={(1, "dinner")})
    assert all(w.day != 1 for w in swaps)


def test_use_up_buys_the_sizes_that_waste_least():
    from app.modules.shop.meal_plan import shopping

    # Serves 2: each makes one batch for the two of us.
    short = _short(
        _c("picatta", servings=2, packages={"chicken breast": 24.0, "heavy cream": 4.0}),
        _c("alfredo", servings=2, packages={"chicken breast": 32.0, "heavy cream": 4.0}),
        _c("stir fry", servings=2, packages={"chicken breast": 16.0}),
    )
    short.servings = 2
    # 1.5 + 2 lb = 3.5 lb of chicken: a 2 lb and a 1.5 lb pack, none left.
    # 8 fl oz of cream: the half pint, none left.
    _, s = _scores([_p(1, "picatta"), _p(2, "alfredo")], short, ["use_up"])
    assert s["use_up"].score == 100.0
    assert s["use_up"].detail == "every perishable package used up"
    buys = {b.item: b for b in shopping([_p(1, "picatta"), _p(2, "alfredo")], short)}
    assert buys["chicken breast"].buy == "2 lb + 1.5 lb"
    assert (buys["heavy cream"].buy, buys["heavy cream"].left) == ("1 cup", "0 fl oz")

    # Cream once: 4 of 8 fl oz left, half the cream wasted.
    _, s = _scores([_p(1, "picatta"), _p(2, "stir fry")], short, ["use_up"])
    assert s["use_up"].detail == "left over: 4 fl oz heavy cream"
    assert s["use_up"].score == pytest.approx(75.0)  # chicken 0, cream 0.5 wasted

    # Four people: twice the recipe, so twice the amounts.
    short.servings = 4
    buys = {b.item: b for b in shopping([_p(1, "picatta")], short)}
    assert buys["chicken breast"].need == "3 lb" and buys["chicken breast"].buy == "3 lb"


def test_the_package_table():
    from types import SimpleNamespace as Line

    from app.modules.shop import packages

    assert packages.find("boneless skinless chicken thighs").name == "chicken thigh"
    assert packages.find("fresh cilantro, chopped").name == "cilantro"
    assert packages.find("saffron") is None
    uses = packages.uses([
        Line(name="chicken breasts", quantity="2", unit=""),  # two breasts, ~8 oz each
        Line(name="heavy cream", quantity="1/2", unit="cup"),
        Line(name="black beans", quantity="1", unit="can"),
        Line(name="garlic", quantity="3", unit="cloves"),
    ])
    assert uses == {"chicken breast": 16.0, "heavy cream": 4.0, "black bean": 15.0}
    # 7 eggs: a dozen leaves 5, the fewest any mix of cartons can.
    assert packages.buy("egg", 7).packages == (12.0,)
    assert packages.buy("egg", 13).packages == (18.0,)
    # 3.5 lb of chicken: 2 + 1.5 lb, nothing left; not a 5 lb pack.
    assert packages.buy("chicken breast", 56).packages == (32.0, 24.0)


def test_the_pantry_is_used_before_buying():
    from types import SimpleNamespace as Line

    from app.modules.shop import packages
    from app.modules.shop.meal_plan import shopping

    assert packages.on_hand("Greek yogurt", "16 oz")[1] == 16.0
    assert packages.on_hand("cucumber", "2")[1] == 2.0
    assert packages.on_hand("chicken breasts", "1 1/2 lb")[1] == 24.0
    assert packages.on_hand("heavy cream", "some")[1] is None
    assert packages.on_hand("pumpkin", "16 oz") is None  # not in the table
    assert packages.uses([Line(name="greek yogurt", quantity="1", unit="cup")]) == {
        "greek yogurt": 8.0}

    short = _short(
        _c("bowls", servings=2, packages={"greek yogurt": 8.0, "chicken breast": 16.0},
           pantry=["greek yogurt"], fridge=["greek yogurt"]),
        _c("parfait", servings=2, packages={"greek yogurt": 12.0}, pantry=["greek yogurt"],
           fridge=["greek yogurt"]),
        _c("tacos", servings=2, packages={"chicken breast": 16.0}),
    )
    short.servings = 2
    short.fridge = ["greek yogurt"]
    short.on_hand = {"greek yogurt": 16.0}
    # 20 oz of yogurt, 16 in the fridge: buy one 5.3 oz cup, not a tub.
    buys = {b.item: b for b in shopping([_p(1, "bowls"), _p(2, "parfait")], short)}
    assert (buys["greek yogurt"].have, buys["greek yogurt"].buy) == ("1 lb", "5.3 oz")
    _, s = _scores([_p(1, "bowls"), _p(2, "parfait")], short, ["fridge"])
    assert s["fridge"].score == 100.0  # all 16 oz used, starting day 1
    assert s["fridge"].detail == "uses up what's in your fridge"
    # Only half the yogurt, on the last day: less credit.
    _, s = _scores([_p(1, "tacos"), _p(2, "tacos"), _p(3, "bowls")], short, ["fridge"])
    assert s["fridge"].score == pytest.approx(37.5)  # 0.5 used x 0.75 for day 3
    assert s["fridge"].detail == "not used up: greek yogurt"
    # The pantry covers it all: nothing to buy, the rest left over.
    buys = {b.item: b for b in shopping([_p(1, "bowls")], short)}
    assert (buys["greek yogurt"].buy, buys["greek yogurt"].left) == ("", "8 oz")

    _, s = _scores([_p(1, "tacos")], _short(_c("tacos")), ["fridge"])
    assert s["fridge"].score is None


def test_groceries_list_every_ingredient_to_buy_first():
    from app.modules.shop.meal_plan import groceries

    short = _short(
        _c("picatta", servings=2, ingredients=["chicken breast", "capers", "salt"],
           packages={"chicken breast": 24.0}, amounts={"capers": "2 tbsp", "salt": "1 tsp"},
           pantry=["salt"], sale_items=[("chicken breast", "Kroger Chicken Breast", 2.0)]),
        _c("stir fry", servings=2, ingredients=["chicken breast", "capers"],
           packages={"chicken breast": 16.0}, amounts={"capers": "1 tbsp"}),
        dinners=2)
    short.servings = 2
    rows = {r.name: r for r in groceries([_p(1, "picatta"), _p(2, "stir fry")], short)}
    chicken = rows["chicken breast"]
    assert chicken.recipes == ["Picatta", "Stir Fry"] and chicken.perishable
    assert chicken.need == "2.5 lb" and chicken.buy and chicken.on_sale == "Kroger Chicken Breast"
    assert rows["capers"].buy == "2 tbsp + 1 tbsp"
    # The pantry covers salt: listed last, nothing to buy.
    assert rows["salt"].have == "some" and rows["salt"].buy == ""
    assert list(rows)[-1] == "salt"
