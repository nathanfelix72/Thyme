"""Matching weekly-ad items to recipe ingredients (model and ad faked)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

ALICE = {"X-User-Id": "alice"}
INGREDIENTS = ["avocado", "ground beef", "heavy cream", "Water", "Worcestershire sauce"]


def _item(id_, name, **extra):
    from app.modules.shop.schemas import SaleItem

    return SaleItem(id=id_, name=name, has_details=True, **extra)


def _ad(items, loading=False):
    from app.modules.shop.schemas import WeeklyAd

    end = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    return WeeklyAd(
        flyer_id=10, merchant="Kroger", valid_from="", valid_to=end,
        loading=loading, items=items,
    )


def _answer(*picks, item=1, term=""):
    from app.modules.shop.sale_match import _BatchAnswer, _ItemAnswer, _Pick

    return _BatchAnswer(answers=[_ItemAnswer(
        item=item,
        ingredients=[_Pick(number=n, name=name) for n, name in picks],
        search_term=term,
    )])


@pytest.fixture()
def matcher(tmp_data, monkeypatch):
    from app.modules.shop import flipp, sale_match

    monkeypatch.setattr(sale_match, "_memory", {})
    monkeypatch.setattr(sale_match, "_spawn", lambda target: target())
    monkeypatch.setattr(
        sale_match, "recipe_ingredient_names", lambda _uid: list(state.ingredients)
    )

    class State:
        ingredients = [n for n in INGREDIENTS if n != "Water"]
        prompts: list[str] = []
        answer = None  # function(prompt) -> _BatchAnswer
        ad = _ad([_item(1, "Kroger 80% Lean Ground Beef", details="16 oz")])

    state = State()

    def invoke(_uid, prompt):
        state.prompts.append(prompt)
        if isinstance(state.answer, Exception):
            raise state.answer
        return state.answer(prompt)

    monkeypatch.setattr(sale_match, "_invoke", invoke)
    monkeypatch.setattr(flipp, "weekly_ad", lambda _zip, _name: state.ad)
    return state


def _save_store():
    from app.modules.settings.store import get_store

    store = get_store()
    settings = store.get("alice")
    settings.kroger_store = {
        "location_id": "01400390", "name": "Kroger - Test",
        "address": "1 Main St, Cincinnati, OH 45202",
    }
    store.save(settings)


def _get(client):
    """The answer once matching has run: the first request starts it (run
    inline here) and the next one reports the results."""
    client.get("/api/shop/sale-matches", headers=ALICE)
    return client.get("/api/shop/sale-matches", headers=ALICE)


def test_matches_an_item_and_cleans_the_search_term(client, matcher):
    _save_store()
    matcher.answer = lambda _p: _answer((2, "ground beef"), term="Kroger, 80/20 Ground Beef!")
    data = _get(client).json()
    assert data["status"] == "done"
    assert data["ingredient_count"] == 4
    [match] = data["matches"]
    assert match["status"] == "matched"
    assert match["ingredients"] == ["ground beef"]
    assert match["search_term"] == "kroger 80 20 ground"  # at most 4 words
    # The prompt offers only the recipe ingredients, numbered.
    assert "2: ground beef" in matcher.prompts[0]


def test_number_and_name_must_agree(client, matcher):
    _save_store()
    # Number 3 is heavy cream, so this slip is dropped; 99 is out of range.
    matcher.answer = lambda _p: _answer((3, "ground beef"), (99, "ground beef"))
    [match] = _get(client).json()["matches"]
    assert match["status"] == "unmatched"
    assert match["ingredients"] == []


def test_pick_must_share_a_word_with_the_ad(client, matcher):
    _save_store()
    matcher.ad = _ad([_item(1, "Kroger or Private Selection Bacon", details="12-16 oz")])
    matcher.answer = lambda _p: _answer((4, "Worcestershire sauce"))
    [match] = _get(client).json()["matches"]
    assert match["status"] == "unmatched"


def test_products_in_the_details_count(client, matcher):
    _save_store()
    matcher.ad = _ad([_item(1, "Red Baron Pizza", details="or Medium Avocados, 4 ct")])
    matcher.answer = lambda _p: _answer((1, "avocado"), term="avocados")
    [match] = _get(client).json()["matches"]
    assert match["ingredients"] == ["avocado"]


def test_batches_and_saves_results(client, matcher, tmp_data, monkeypatch):
    from app.modules.shop import sale_match

    _save_store()
    matcher.ingredients = ["item"]
    matcher.ad = _ad([_item(i, f"Item {i}") for i in range(1, 26)])
    matcher.answer = _all_unmatched
    data = _get(client).json()
    assert len(matcher.prompts) == 2  # 20 + 5
    assert {m["status"] for m in data["matches"]} == {"unmatched"}
    assert list((tmp_data / "flipp" / "matches").glob("10-*.json"))

    # After a restart the saved copy is used, with no new model calls.
    monkeypatch.setattr(sale_match, "_memory", {})
    _get(client)
    assert len(matcher.prompts) == 2


def _all_unmatched(prompt):
    from app.modules.shop.sale_match import _BatchAnswer, _ItemAnswer

    count = prompt.count(": Item ")
    return _BatchAnswer(answers=[_ItemAnswer(item=n) for n in range(1, count + 1)])


def test_skipped_and_failed_items_are_retried_later(client, matcher, tmp_data):
    from app.modules.shop import sale_match

    _save_store()
    matcher.answer = RuntimeError("model down")
    data = _get(client).json()
    assert data["matches"][0]["status"] == "failed"
    assert data["error"]
    assert not (tmp_data / "flipp" / "matches").exists()

    _get(client)
    assert len(matcher.prompts) == 1  # too soon to try again

    matcher.answer = lambda _p: _answer((2, "ground beef"))
    next(iter(sale_match._memory.values())).last_attempt -= sale_match._RETRY_SECONDS + 1
    data = _get(client).json()
    assert data["matches"][0]["status"] == "matched"
    assert data["error"] is None


def test_items_sharing_no_word_skip_the_model(client, matcher):
    _save_store()
    matcher.ad = _ad([
        _item(1, "Charmin Toilet Paper", details="12 mega rolls"),
        _item(2, "Kroger Ground Beef", details="16 oz"),
    ])
    matcher.answer = lambda _p: _answer((2, "ground beef"))
    data = _get(client).json()
    assert [m["status"] for m in data["matches"]] == ["unmatched", "matched"]
    [prompt] = matcher.prompts
    assert "Charmin" not in prompt


def test_only_new_ingredients_are_checked(client, matcher, tmp_data, monkeypatch):
    from app.modules.shop import sale_match
    from app.modules.shop.sale_match import _BatchAnswer, _ItemAnswer, _Pick

    _save_store()
    matcher.ad = _ad([
        _item(1, "Kroger Ground Beef", details="16 oz"),
        _item(2, "Hass Avocados", details="4 ct"),
        _item(3, "Fresh Strawberries", details="1 lb"),
    ])
    matcher.answer = lambda _p: _BatchAnswer(answers=[
        _ItemAnswer(item=1, ingredients=[_Pick(number=2, name="ground beef")]),
        _ItemAnswer(item=2),
    ])
    _get(client)
    assert len(matcher.prompts) == 1

    # A recipe adds strawberries: only that ingredient, and only the item
    # sharing a word with it, are asked about.
    matcher.ingredients = matcher.ingredients + ["strawberries"]
    matcher.answer = lambda _p: _answer((1, "strawberries"), term="strawberries")
    data = _get(client).json()
    assert len(matcher.prompts) == 2
    ingredient_list, items = matcher.prompts[1].split("Ad items")
    assert "1: strawberries" in ingredient_list and "2:" not in ingredient_list
    assert "Strawberries" in items and "Avocados" not in items
    by_id = {m["item"]["id"]: m for m in data["matches"]}
    assert by_id[1]["ingredients"] == ["ground beef"]
    assert by_id[3]["ingredients"] == ["strawberries"]

    # Saved with the new ingredient: a restart asks nothing more.
    monkeypatch.setattr(sale_match, "_memory", {})
    _get(client)
    assert len(matcher.prompts) == 2


def test_removed_ingredients_drop_out_without_the_model(client, matcher):
    _save_store()
    matcher.answer = lambda _p: _answer((2, "ground beef"), term="ground beef")
    _get(client)
    matcher.ingredients = ["avocado", "heavy cream"]
    [match] = _get(client).json()["matches"]
    assert match["status"] == "unmatched"
    assert match["ingredients"] == [] and match["search_term"] == ""
    assert len(matcher.prompts) == 1


def test_waits_for_the_ad_details(client, matcher):
    _save_store()
    matcher.ad = _ad([_item(1, "Ground Beef")], loading=True)
    data = _get(client).json()
    assert data["status"] == "waiting_for_ad"
    assert matcher.prompts == []


def test_no_recipes(client, matcher):
    _save_store()
    matcher.ingredients = []
    assert _get(client).json()["status"] == "no_recipes"
    assert matcher.prompts == []


def test_one_name_per_ingredient_and_no_water(monkeypatch):
    from types import SimpleNamespace

    from app.modules.recipes import store as recipe_store
    from app.modules.shop.sale_match import recipe_ingredient_names

    recipes = [SimpleNamespace(ingredients=[
        SimpleNamespace(name=n) for n in [
            "Warm  water", "ice", "Onion", "onion", "chopped onion",
            "onion diced small", "ice cream",
        ]
    ])]
    fake = SimpleNamespace(list_for_user=lambda _uid: recipes)
    monkeypatch.setattr(recipe_store, "get_recipe_store", lambda: fake)
    # Wordings of one ingredient count once, under the shortest.
    assert recipe_ingredient_names("alice") == ["ice cream", "Onion"]


def test_deal_terms():
    from app.modules.shop.flipp import deal_terms

    def terms(**kw):
        t = deal_terms(_item(1, "X", **kw))
        return t.min_quantity, t.limit, t.coupon, t.may_have_conditions

    assert terms(deal="BUY 3, GET 3 FREE with card", fine_print="Limit 12 Packages") == (6, 12, False, False)
    assert terms(deal="BUY 1, GET 1 FREE of equal or lesser value") == (2, None, False, False)
    assert terms(deal="ea* with card", fine_print="*When you buy any 5 or more participating items") == (5, None, False, False)
    assert terms(deal="When you buy 2 With Card") == (2, None, False, False)
    assert terms(deal="ea with digital coupon") == (None, None, True, False)
    assert terms(deal="ea* with card") == (None, None, False, True)
    # An extra saving for buying two is not a condition of the ad price.
    assert terms(deal="ea* with card · SAVE an extra $10 when you buy 2",
                 fine_print="*Participating item selection may vary") == (None, None, False, False)
    assert terms(quantity=3, ad_price=5.0, deal="With Card") == (3, None, False, False)


def test_bundle_deals():
    from app.modules.shop.flipp import deal_terms

    baby = "*Offer valid 12/2-12/8. Includes baby diapers, wipes, training pants, "         "food and snacks. Discount applied at checkout with card. Items must be "         "purchased in the same transaction."
    assert deal_terms(_item(1, "Pampers", deal="ea* with card", fine_print=baby)).bundle
    # "Same transaction" with a count is a plain minimum, not a bundle.
    pizza = deal_terms(_item(2, "DiGiorno", deal="When you buy 2 With Card",
                             fine_print="When you buy 2 or more in the same transaction"))
    assert pizza.min_quantity == 2 and not pizza.bundle
    assert not deal_terms(_item(3, "Milk", deal="With Card")).bundle


def test_recipes_on_sale_groups_wordings_and_ranks():
    from types import SimpleNamespace

    from app.modules.shop.sale_match import recipes_on_sale
    from app.modules.shop.schemas import SaleMatch

    def recipe(rid, title, *names):
        return SimpleNamespace(recipe_id=rid, title=title, ingredients=[
            SimpleNamespace(name=n) for n in names
        ])

    recipes = [
        recipe("a", "Tacos", "ground beef", "chopped onion", "salt", "Ground  Beef"),
        recipe("b", "Onion Soup", "onion diced small", "water", "butter"),
        recipe("c", "Cookies", "flour", "sugar"),
    ]
    beef = _item(1, "Kroger Ground Beef")
    onions = _item(2, "White Onions")
    matches = [
        SaleMatch(item=beef, status="matched", ingredients=["ground beef"]),
        # The model saw the group's shortest wording, "chopped onion".
        SaleMatch(item=onions, status="matched", ingredients=["Chopped Onion"]),
        SaleMatch(item=_item(3, "Paper Towels"), status="unmatched"),
    ]
    out = recipes_on_sale(recipes, matches)
    assert [r.title for r in out] == ["Tacos", "Onion Soup"]
    assert [(i.ingredient, i.item_ids) for i in out[0].on_sale] == [
        ("ground beef", [1]), ("chopped onion", [2]),
    ]
    assert out[1].on_sale[0].ingredient == "onion diced small"
    assert out[0].deal_count == 2  # the repeated beef line counts once
    assert out[1].ingredient_count == 3 and out[1].deal_count == 1


def test_rank_by_savings_counts_each_line_and_deal_once():
    from app.modules.shop.sale_match import rank_by_savings
    from app.modules.shop.schemas import IngredientOnSale, RecipeOnSale

    def recipe(title, *lines, count=10):
        on_sale = [IngredientOnSale(ingredient=n, item_ids=ids, terms=["t"] * len(ids))
                   for n, ids in lines]
        return RecipeOnSale(
            recipe_id=title, title=title, ingredient_count=count,
            deal_count=len({i for _, ids in lines for i in ids}), on_sale=on_sale,
        )

    # beef, patties, oil; 4 is unknown
    savings = {(1, "t"): 2.0, (2, "t"): 0.5, (3, "t"): 0.3}
    burgers = recipe(
        "Burgers",
        ("ground beef", [1, 2]),  # best deal only: 2.00
        ("lean ground beef", [1]),  # same deal again: not counted twice
        ("oil", [3]),
    )
    staples = recipe("Staples", ("oil", [3]), ("milk", [4]), ("onion", [2]), count=3)
    out = rank_by_savings([staples, burgers], savings)
    assert [(r.title, r.savings) for r in out] == [("Burgers", 2.3), ("Staples", 0.8)]
    assert [line.savings for line in out[1].on_sale] == [0.3, None, 0.5]


def test_deal_savings():
    from app.modules.shop.sale_products import deal_savings
    from app.modules.shop.schemas import KrogerProduct, SaleMatch

    def match(id_, price):
        return SaleMatch(item=_item(id_, "X", price=price), status="matched")

    def product(regular):
        return [KrogerProduct(upc="0" * 13, name="P", regular_price=regular)]

    matches = [match(1, 4.99), match(2, 3.79), match(3, None), match(4, 1.0)]
    products = {1: product(6.99), 2: product(3.69), 3: product(5.0)}
    assert deal_savings(matches, products) == {1: 2.0, 2: 0.0}


def test_deal_savings_per_pound_and_multipacks():
    from app.modules.shop.sale_products import deal_savings
    from app.modules.shop.schemas import KrogerProduct, SaleMatch

    def match(id_, price, deal, details=""):
        item = _item(id_, "X", price=price, deal=deal, details=details)
        return SaleMatch(item=item, status="matched")

    def product(regular, size):
        return [KrogerProduct(upc="0" * 13, name="P", regular_price=regular, size=size)]

    matches = [
        match(1, 4.99, "/LB With Digital Coupon", "Sold in a 3 lb Roll"),  # beef
        match(2, 1.27, "/LB With Digital Coupon"),  # apples
        match(3, 1.0, "WITH CARD", "4.5-5.3 oz"),  # one yogurt cup
        match(4, 2.99, "lb with card"),  # pork, sold by weight
        match(5, 1.27, "lb with card"),  # spiral ham
    ]
    products = {
        1: product(19.79, "3 lb"),  # $6.60 a pound
        2: product(6.0, "4 ct"),  # can't compare to a pound price
        3: product(5.49, "4 ct / 5.3 oz"),  # a 4-pack
        4: product(5.99, "by weight"),
        5: product(5.0, "12 oz"),  # $6.67 a pound: probably not the same ham
    }
    assert deal_savings(matches, products) == {1: 1.61, 4: 3.0}


def test_optional_lines_are_not_shopped_for():
    from types import SimpleNamespace

    from app.modules.shop.sale_match import _ingredient_groups, recipes_on_sale
    from app.modules.shop.schemas import SaleMatch

    recipe = SimpleNamespace(recipe_id="r1", title="Rice", ingredients=[
        SimpleNamespace(name=n) for n in [
            "rice", "Optional: 1 tablespoon butter or oil", "cilantro (optional)",
            "green onions, optional for garnish",
        ]
    ])
    assert list(_ingredient_groups([recipe]).values()) == ["rice"]
    matches = [
        SaleMatch(item=_item(1, "Challenge Butter"), status="matched",
                  ingredients=["Optional: 1 tablespoon butter or oil"]),
        SaleMatch(item=_item(2, "Rice"), status="matched", ingredients=["rice"]),
    ]
    [found] = recipes_on_sale([recipe], matches)
    assert [line.ingredient for line in found.on_sale] == ["rice"]
    assert found.ingredient_count == 1  # optional lines don't count


def test_saved_matches_never_asks_the_model(client, matcher):
    from app.modules.shop import sale_match

    _save_store()
    matcher.answer = lambda _p: _answer((2, "ground beef"), term="ground beef")
    assert sale_match.saved_matches("alice", matcher.ad) is None  # not matched yet
    assert matcher.prompts == []
    _get(client)
    asked = len(matcher.prompts)
    [match] = sale_match.saved_matches("alice", matcher.ad)
    assert match.status == "matched" and match.ingredients == ["ground beef"]
    assert len(matcher.prompts) == asked
    # After a restart, the saved copy on disk is used.
    sale_match._memory.clear()
    assert sale_match.saved_matches("alice", matcher.ad)[0].status == "matched"


def test_saved_matches_waits_for_a_running_pass(client, matcher, monkeypatch):
    from app.modules.shop import sale_match

    _save_store()
    held = []
    monkeypatch.setattr(sale_match, "_spawn", held.append)
    matcher.answer = lambda _p: _answer((2, "ground beef"), term="ground beef")
    client.get("/api/shop/sale-matches", headers=ALICE)
    assert held  # a pass is running
    assert sale_match.saved_matches("alice", matcher.ad) is None


def test_items_without_details_wait_then_check_every_ingredient(client, matcher):
    from app.modules.shop.schemas import SaleItem

    _save_store()
    beef = _item(1, "Kroger 80% Lean Ground Beef", details="16 oz")
    bare = SaleItem(id=2, name="Haas Avocados", has_details=False)
    matcher.ad = _ad([beef, bare])
    matcher.answer = lambda _p: _answer((2, "ground beef"), term="ground beef")
    data = _get(client).json()
    assert data["status"] == "done"
    statuses = {m["item"]["id"]: m["status"] for m in data["matches"]}
    assert statuses == {1: "matched", 2: "pending"}  # not matched on a bare name
    assert len(matcher.prompts) == 1 and "Haas" not in matcher.prompts[0]

    # The details arrive: that item alone is checked, against every ingredient.
    matcher.ad = _ad([beef, _item(2, "Haas Avocados", details="Large, each")])
    matcher.answer = lambda _p: _answer((1, "avocado"), term="avocados")
    data = _get(client).json()
    assert data["status"] == "done"
    statuses = {m["item"]["id"]: m["status"] for m in data["matches"]}
    assert statuses == {1: "matched", 2: "matched"}
    second = matcher.prompts[1]
    assert "1: Haas Avocados |" in second and "Answer for all 1 ad items" in second
    assert "1: avocado" in second and "heavy cream" in second  # every ingredient


def test_each_ingredient_keeps_the_term_for_its_own_product(client, matcher):
    """A tile naming two products: each ingredient searches for its own."""
    from app.modules.shop.sale_match import _BatchAnswer, _ItemAnswer, _Pick

    _save_store()
    matcher.ad = _ad([_item(1, "Kroger Ground Beef", details="16 oz or Kroger Heavy Cream, 1 pt")])
    matcher.answer = lambda _p: _BatchAnswer(answers=[_ItemAnswer(
        item=1,
        ingredients=[
            _Pick(number=2, name="ground beef", search_term="kroger ground beef"),
            _Pick(number=3, name="heavy cream", search_term="Kroger Heavy Cream!"),
        ],
        search_term="kroger ground beef",
    )])
    [match] = _get(client).json()["matches"]
    assert match["ingredients"] == ["ground beef", "heavy cream"]
    assert match["search_term"] == "kroger ground beef"
    assert match["terms"] == {"heavy cream": "kroger heavy cream"}


def test_a_tile_of_two_products_is_two_savings_in_one_recipe():
    """Peanut butter popcorn: Jif and the popcorn on one tile both save."""
    from types import SimpleNamespace

    from app.modules.shop.sale_match import rank_by_savings, recipes_on_sale
    from app.modules.shop.schemas import SaleMatch

    recipe = SimpleNamespace(recipe_id="p", title="Peanut Butter Popcorn", ingredients=[
        SimpleNamespace(name="creamy peanut butter"), SimpleNamespace(name="microwave popcorn"),
    ])
    tile = _item(1, "Jif Peanut Butter", details="28 oz or Orville Redenbacher's Popcorn, 6 ct")
    match = SaleMatch(item=tile, status="matched",
                      ingredients=["creamy peanut butter", "microwave popcorn"],
                      search_term="jif peanut butter",
                      terms={"microwave popcorn": "orville redenbacher popcorn"})
    [found] = recipes_on_sale([recipe], [match])
    assert [(line.item_ids, line.terms) for line in found.on_sale] == [
        ([1], ["jif peanut butter"]), ([1], ["orville redenbacher popcorn"]),
    ]
    savings = {(1, "jif peanut butter"): 1.5, (1, "orville redenbacher popcorn"): 1.0}
    [ranked] = rank_by_savings([found], savings)
    assert ranked.savings == 2.5
    assert [line.savings for line in ranked.on_sale] == [1.5, 1.0]


def test_an_unfinished_pass_carries_on_after_a_restart(client, matcher, tmp_data, monkeypatch):
    """Each batch's work is saved as it's done: a restart (or a failed
    batch) doesn't throw away what was already checked."""
    from app.modules.shop import sale_match

    _save_store()
    matcher.ingredients = ["item"]
    matcher.ad = _ad([_item(i, f"Item {i}") for i in range(1, 26)])

    def first_batch_only(prompt):
        if len(matcher.prompts) > 1:
            raise RuntimeError("model down")
        return _all_unmatched(prompt)

    matcher.answer = first_batch_only
    data = _get(client).json()
    assert len(matcher.prompts) == 2  # 20 checked, then 5 failed
    assert sum(m["status"] == "unmatched" for m in data["matches"]) == 20
    # What was checked is on disk: after a restart, hints use it too.
    sale_match._memory.clear()
    saved = sale_match.saved_matches("alice", matcher.ad)
    assert sum(m.status == "unmatched" for m in saved) == 20

    # After a restart only the 5 left are asked about, right away.
    monkeypatch.setattr(sale_match, "_memory", {})
    matcher.answer = _all_unmatched
    data = _get(client).json()
    assert len(matcher.prompts) == 3
    assert matcher.prompts[-1].count(": Item ") == 5
    assert {m["status"] for m in data["matches"]} == {"unmatched"}
    assert data["status"] == "done" and data["error"] is None
    sale_match._memory.clear()
    assert len(sale_match.saved_matches("alice", matcher.ad)) == 25


def test_batches_are_asked_at_the_same_time(client, matcher):
    """A pass takes about as long as one batch, not all of them in turn."""
    import threading

    _save_store()
    matcher.ingredients = ["item"]
    matcher.ad = _ad([_item(i, f"Item {i}") for i in range(1, 26)])
    both = threading.Barrier(2, timeout=5)  # times out unless the 2 batches overlap

    def together(prompt):
        both.wait()
        return _all_unmatched(prompt)

    matcher.answer = together
    data = _get(client).json()
    assert len(matcher.prompts) == 2
    assert {m["status"] for m in data["matches"]} == {"unmatched"}
    assert data["error"] is None
