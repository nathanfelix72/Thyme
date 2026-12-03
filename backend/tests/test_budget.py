"""Budget: saved settings + recipe cost estimates. Kroger is always mocked."""

from __future__ import annotations

import pytest

from app.modules.recipes.schemas import Ingredient, Recipe

USER = "local-dev"  # ALLOW_ANON user in the `client` fixture


# --------------------------------------------------------------------------
# helpers / fixtures
# --------------------------------------------------------------------------


def match(description="Product", size="1 ct", regular=None, promo=None):
    return {
        "product_id": description,
        "description": description,
        "size": size,
        "regular_price": regular,
        "promo_price": promo,
        "image_url": None,
        "store_link": "https://example.test",
    }


def as_product(m):
    """A match dict (see match()) as the KrogerProduct kroger_client.search_products returns."""
    from app.modules.shop.schemas import KrogerProduct

    return KrogerProduct(
        upc="0001111012345",
        name=m["description"],
        size=m["size"] or "",
        price=m["promo_price"] or m["regular_price"],
        regular_price=m["regular_price"],
    )


class FakeKroger:
    """Stands in for kroger_client.search_products; records every call."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.by_term: dict[str, list | Exception] = {}

    def __call__(self, term, location_id, limit=5):
        self.calls.append((term, location_id))
        result = self.by_term.get(term, [])
        if isinstance(result, Exception):
            raise result
        return [as_product(m) for m in result]


def kroger_error(message="Could not reach Kroger. Try again shortly."):
    from app.modules.shop.kroger_client import KrogerError

    return KrogerError(message)


def select_store(location_id, name="Test Market"):
    from app.modules.settings.store import get_store

    store = get_store()
    settings = store.get(USER)
    settings.kroger_store = {"location_id": location_id, "name": name, "address": "1 Main St"}
    store.save(settings)


@pytest.fixture(autouse=True)
def _clean_cache():
    from app.modules.budget import pricing

    pricing.clear_cache()
    yield
    pricing.clear_cache()


@pytest.fixture()
def kroger(client, monkeypatch):
    """Kroger configured, a store selected, search_products mocked."""
    from app.modules.shop import kroger_client

    fake = FakeKroger()
    monkeypatch.setattr(kroger_client, "configured", lambda: True)
    monkeypatch.setattr(kroger_client, "search_products", fake)
    select_store("store-1")
    return fake


def save_recipe(ingredients, servings=4, recipe_id="r1"):
    from app.modules.recipes.store import get_recipe_store

    recipe = Recipe(
        user_id=USER,
        recipe_id=recipe_id,
        source="upload",
        title="Test Recipe",
        servings=servings,
        ingredients=ingredients,
    )
    get_recipe_store().put(recipe)
    return recipe


def ing(name, ingredient_id=None):
    return Ingredient(name=name, ingredient_id=ingredient_id)


def cost(client, recipe_id="r1"):
    return client.get(f"/api/budget/recipe/{recipe_id}/cost")


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------


def test_settings_empty_returns_null_amount(client):
    res = client.get("/api/budget/settings")
    assert res.status_code == 200
    assert res.json() == {"amount": None, "period": "weekly"}


def test_settings_roundtrip(client):
    res = client.put("/api/budget/settings", json={"amount": 125.5, "period": "monthly"})
    assert res.status_code == 200
    assert res.json() == {"amount": 125.5, "period": "monthly"}
    assert client.get("/api/budget/settings").json() == {"amount": 125.5, "period": "monthly"}
    client.put("/api/budget/settings", json={"amount": 80, "period": "weekly"})
    assert client.get("/api/budget/settings").json() == {"amount": 80.0, "period": "weekly"}


def test_settings_zero_is_allowed(client):
    assert client.put("/api/budget/settings", json={"amount": 0, "period": "weekly"}).status_code == 200
    assert client.get("/api/budget/settings").json()["amount"] == 0.0


@pytest.mark.parametrize(
    "body",
    [
        {"amount": -1, "period": "weekly"},
        {"amount": 10, "period": "daily"},
        {"amount": 10},
        {"period": "weekly"},
        {"amount": "lots", "period": "weekly"},
    ],
)
def test_settings_validation(client, body):
    assert client.put("/api/budget/settings", json=body).status_code == 422


def test_settings_are_per_user(tmp_data):
    from app.modules.budget.schemas import BudgetSettings
    from app.modules.budget.store import LocalBudgetStore

    store = LocalBudgetStore()
    store.put("alice", BudgetSettings(amount=50, period="weekly"))
    assert store.get("alice").amount == 50
    assert store.get("bob").amount is None


def test_store_selection(tmp_data, monkeypatch):
    from app.modules.budget import store
    from app.modules.shared import config

    assert isinstance(store.get_budget_store(), store.LocalBudgetStore)
    monkeypatch.setattr(config, "MONGO_URI", "mongodb://example")
    monkeypatch.setattr(store, "_mongo_collection", lambda: object())
    assert isinstance(store.get_budget_store(), store.MongoBudgetStore)


# --------------------------------------------------------------------------
# price selection
# --------------------------------------------------------------------------


def test_effective_price_prefers_promo_when_positive():
    from app.modules.budget.pricing import effective_price

    assert effective_price(match(regular=5.0, promo=3.5)) == 3.5
    assert effective_price(match(regular=5.0, promo=0)) == 5.0
    assert effective_price(match(regular=5.0, promo=None)) == 5.0
    assert effective_price(match(regular=None, promo=None)) is None
    assert effective_price(match(regular=0, promo=0)) is None


def test_cheapest_match_uses_effective_price():
    from app.modules.budget.pricing import cheapest_match

    matches = [
        match("pricey", regular=6.0),
        match("on sale", regular=5.0, promo=2.0),
        match("no price"),
        match("mid", regular=3.0),
    ]
    assert cheapest_match(matches)["description"] == "on sale"
    assert cheapest_match([match("none")]) is None
    assert cheapest_match([]) is None


# --------------------------------------------------------------------------
# recipe cost: availability + errors
# --------------------------------------------------------------------------


def test_cost_unknown_recipe_404(client, kroger):
    assert cost(client, "nope").status_code == 404


def test_cost_unavailable_when_kroger_not_configured(client, monkeypatch):
    from app.modules.shop import kroger_client

    save_recipe([ing("butter", "butter")])
    monkeypatch.setattr(kroger_client, "configured", lambda: False)
    res = cost(client)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "unavailable"
    assert "configured" in body["message"]
    assert body["total"] is None and body["lines"] == []


def test_cost_unavailable_when_no_store_selected(client, monkeypatch):
    from app.modules.shop import kroger_client

    fake = FakeKroger()
    monkeypatch.setattr(kroger_client, "configured", lambda: True)
    monkeypatch.setattr(kroger_client, "search_products", fake)
    save_recipe([ing("butter", "butter")])
    res = cost(client)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "unavailable"
    assert "store" in body["message"].lower()
    assert fake.calls == []


# --------------------------------------------------------------------------
# recipe cost: pricing
# --------------------------------------------------------------------------


def test_cost_totals_cheapest_match_and_flags_sales(client, kroger):
    kroger.by_term["butter"] = [
        match("Fancy Butter", "16 oz", regular=6.0),
        match("Store Butter", "1 lb", regular=4.0),
    ]
    kroger.by_term["garlic"] = [match("Garlic Bulb", "3 ct", regular=2.5, promo=1.5)]
    save_recipe([ing("butter", "butter"), ing("garlic", "garlic")], servings=4)

    body = cost(client).json()
    assert body["status"] == "ok"
    assert body["location_id"] == "store-1"
    assert body["location_name"] == "Test Market"
    assert body["total"] == 5.5
    assert body["servings"] == 4
    assert body["cost_per_serving"] == 1.38  # 5.5 / 4, rounded
    butter, garlic = body["lines"]
    assert (butter["name"], butter["product"], butter["size"], butter["price"]) == (
        "butter", "Store Butter", "1 lb", 4.0,
    )
    assert butter["on_sale"] is False and butter["in_pantry"] is False
    assert garlic["price"] == 1.5 and garlic["on_sale"] is True
    assert garlic["regular_price"] == 2.5
    assert body["unpriced"] == []
    assert ("butter", "store-1") in kroger.calls  # first alias is the search term


def test_cost_uses_default_servings_when_recipe_has_none(client, kroger):
    from app.modules.settings.store import get_store

    kroger.by_term["butter"] = [match("Butter", regular=8.0)]
    store = get_store()
    settings = store.get(USER)
    settings.default_servings = 2
    store.save(settings)
    save_recipe([ing("butter", "butter")], servings=None)
    body = cost(client).json()
    assert body["servings"] == 2
    assert body["cost_per_serving"] == 4.0


def test_cost_pantry_items_flagged_and_excluded(client, kroger):
    from app.modules import pantry

    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    kroger.by_term["garlic"] = [match("Garlic", regular=1.0)]
    pantry.add_item(USER, "Butter")
    save_recipe([ing("butter", "butter"), ing("garlic", "garlic")])

    body = cost(client).json()
    assert body["total"] == 1.0
    by_name = {line["name"]: line for line in body["lines"]}
    assert by_name["butter"]["in_pantry"] is True
    assert by_name["butter"]["price"] is None
    assert by_name["garlic"]["in_pantry"] is False
    # Pantry items aren't looked up at all.
    assert [term for term, _ in kroger.calls] == ["garlic"]


def test_cost_pantry_matches_by_name_even_without_catalog_id(client, kroger):
    from app.modules import pantry

    pantry.add_item(USER, "Black pepper")
    save_recipe([ing("black pepper")])
    body = cost(client).json()
    assert body["lines"][0]["in_pantry"] is True
    assert body["unpriced"] == []
    assert body["total"] == 0.0
    assert kroger.calls == []


def test_cost_unpriced_reasons(client, kroger):
    kroger.by_term["butter"] = []  # Kroger found nothing
    kroger.by_term["garlic"] = [match("Garlic")]  # found, but no price
    kroger.by_term["onion"] = [match("Onion", regular=1.25)]
    save_recipe(
        [
            ing("butter", "butter"),
            ing("garlic", "garlic"),
            ing("onion", "onion"),
            ing("mystery spice"),  # no catalog id
            ing("ghost", "not_in_catalog"),
        ]
    )
    body = cost(client).json()
    assert body["total"] == 1.25
    assert [line["name"] for line in body["lines"]] == ["onion"]
    reasons = {u["name"]: u["reason"] for u in body["unpriced"]}
    assert reasons["butter"] == "No Kroger matches found"
    assert reasons["garlic"] == "No price listed for any Kroger match"
    assert reasons["mystery spice"] == "Not matched to the ingredient catalog"
    assert reasons["ghost"] == "Ingredient not found in the catalog"


def test_cost_kroger_http_error_is_unpriced_not_a_crash(client, kroger):
    kroger.by_term["butter"] = kroger_error("Kroger's request limit was reached. Try again later.")
    kroger.by_term["garlic"] = kroger_error()
    kroger.by_term["onion"] = [match("Onion", regular=1.0)]
    save_recipe([ing("butter", "butter"), ing("garlic", "garlic"), ing("onion", "onion")])

    res = cost(client)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["total"] == 1.0
    reasons = {u["name"]: u["reason"] for u in body["unpriced"]}
    assert reasons["butter"] == "Kroger lookup failed: Kroger's request limit was reached. Try again later."
    assert reasons["garlic"] == "Kroger lookup failed: Could not reach Kroger. Try again shortly."


def test_cost_same_ingredient_twice_counts_one_package(client, kroger):
    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    save_recipe([ing("butter", "butter"), ing("melted butter", "butter")])
    body = cost(client).json()
    assert body["total"] == 4.0
    assert len(body["lines"]) == 1
    assert len(kroger.calls) == 1


# --------------------------------------------------------------------------
# cache
# --------------------------------------------------------------------------


def test_cost_lookups_are_cached(client, kroger):
    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    save_recipe([ing("butter", "butter")])
    first = cost(client).json()
    second = cost(client).json()
    assert first == second
    assert len(kroger.calls) == 1


def test_cost_cache_is_per_store(client, kroger):
    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    save_recipe([ing("butter", "butter")])
    cost(client)
    select_store("store-2")
    cost(client)
    assert kroger.calls == [("butter", "store-1"), ("butter", "store-2")]


def test_cost_cache_expires_after_24_hours(client, kroger, monkeypatch):
    from app.modules.budget import pricing

    now = [1_000_000.0]
    monkeypatch.setattr(pricing, "_now", lambda: now[0])
    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    save_recipe([ing("butter", "butter")])

    cost(client)
    now[0] += pricing.CACHE_TTL_SECONDS - 60
    cost(client)
    assert len(kroger.calls) == 1
    now[0] += 120
    cost(client)
    assert len(kroger.calls) == 2


def test_cost_http_errors_are_not_cached(client, kroger):
    kroger.by_term["butter"] = kroger_error()
    save_recipe([ing("butter", "butter")])
    assert cost(client).json()["unpriced"][0]["reason"].startswith("Kroger lookup failed")

    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    body = cost(client).json()
    assert body["total"] == 4.0
    assert len(kroger.calls) == 2


def test_cost_empty_results_are_cached(client, kroger):
    kroger.by_term["butter"] = []
    save_recipe([ing("butter", "butter")])
    cost(client)
    cost(client)
    assert len(kroger.calls) == 1


# --------------------------------------------------------------------------
# shared helpers
# --------------------------------------------------------------------------


def test_kroger_search_term_rule():
    from app.modules.shared.kroger_terms import kroger_search_term

    assert kroger_search_term("olive_oil", ["extra virgin olive oil", "olive oil"]) == "extra virgin olive oil"
    assert kroger_search_term("olive_oil", []) == "olive oil"
    assert kroger_search_term("olive_oil", None) == "olive oil"


def test_ingredient_price_endpoint_uses_shared_term_rule(client, kroger):
    # /api/ingredients/{id}/price searches with the same term the budget does.
    kroger.by_term["butter"] = [match("Butter", regular=4.0)]
    res = client.get("/api/ingredients/butter/price")
    assert res.status_code == 200
    assert kroger.calls == [("butter", "store-1")]


def test_pantry_match_helpers():
    from app.modules.pantry_match import ingredient_in_pantry, pantry_coverage

    pantry_items = [{"id": "1", "name": "Scallions"}, {"id": "2", "name": "Olive Oil"}]
    ids = {"scallions": None, "olive oil": "olive_oil"}
    assert ingredient_in_pantry(ing("green onions"), pantry_items, ids)  # alias table
    assert ingredient_in_pantry(ing("evoo", "olive_oil"), pantry_items, ids)  # by catalog id
    assert not ingredient_in_pantry(ing("butter", "butter"), pantry_items, ids)
    assert not ingredient_in_pantry(ing("anything"), [], {})

    recipe = Recipe(
        user_id=USER,
        recipe_id="x",
        source="upload",
        title="t",
        ingredients=[ing("green onions"), ing("butter", "butter")],
        ingredient_ids=["butter"],
    )
    assert pantry_coverage(recipe, pantry_items, ids) == ["Scallions"]


def test_prices_are_saved_and_survive_a_restart(tmp_path, monkeypatch):
    from app.modules.budget import pricing
    from app.modules.shared import config
    from app.modules.shop import kroger_client
    from app.modules.shop.schemas import KrogerProduct

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(pricing, "_persist", True)
    monkeypatch.setattr(pricing, "_loaded", True)
    monkeypatch.setattr(pricing, "_cache", {})
    asked = []
    monkeypatch.setattr(kroger_client, "search_products", lambda term, loc, limit=5: asked.append(term) or [
        KrogerProduct(upc="1", name="Kroger Milk", size="1 gal", price=3.0, regular_price=3.0)])
    pricing.lookup_matches("milk", "milk", "store-1")
    pricing._save()  # what the timer does
    # A restart: nothing in memory, the saved file read once.
    monkeypatch.setattr(pricing, "_cache", {})
    monkeypatch.setattr(pricing, "_loaded", False)
    assert pricing.is_cached("milk", "store-1")
    assert pricing.lookup_matches("milk", "milk", "store-1")[0]["description"] == "Kroger Milk"
    assert asked == ["milk"]
    # Old prices aren't used.
    monkeypatch.setattr(pricing, "_cache", {})
    monkeypatch.setattr(pricing, "_loaded", False)
    monkeypatch.setattr(pricing, "_now", lambda: __import__("time").time() + pricing.CACHE_TTL_SECONDS + 1)
    assert not pricing.is_cached("milk", "store-1")
