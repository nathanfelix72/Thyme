"""Grocery list / store-order stubs. Kroger lives in kroger_router and
order_router; Walmart/Amazon ordering remain stubs below."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.modules.settings.store import get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.schemas import StubStatus
from app.modules.shop import flipp, flyer_offers, meal_debate, meal_plan, orders, sale_match, sale_products
from app.modules.shop.kroger_client import KrogerAuthError, KrogerError
from app.modules.shop.runs import Conflict
from app.modules.shop.schemas import (
    AddProduct,
    CartResult,
    DealProducts,
    DebateRequest,
    KrogerStore,
    MealDebate,
    MealPlanRequest,
    MealShortlist,
    PlanOptions,
    ReviseRequest,
    SaleMatches,
    WeeklyAd,
)

router = APIRouter(prefix="/api/shop", tags=["shop"])


@router.get("/weekly-ad", response_model=WeeklyAd)
def weekly_ad(user_id: str = Depends(get_current_user_id)) -> WeeklyAd:
    """This week's ad for the store chosen on the Kroger Connection tab,
    with the Kroger product for each item once the details are in."""
    ad = _weekly_ad(user_id)
    if ad.store and not ad.loading:
        # Sizes and brands come with the details, so wait for those.
        ad.products, ad.products_loading = sale_products.products_for_ad(
            ad.store.location_id, ad
        )
        ad.savings = sale_products.savings_by_item(ad.items, ad.products)
    ad.offers, ad.offers_loading = flyer_offers.offers_for(user_id, ad)
    return ad


@router.get("/sale-matches", response_model=SaleMatches)
def sale_matches(user_id: str = Depends(get_current_user_id)) -> SaleMatches:
    """Which of this week's ad items match ingredients in the user's recipes,
    and the Kroger products for those deals."""
    ad = _weekly_ad(user_id)
    result = sale_match.sale_matches(user_id, ad)
    if ad.store:
        result.products, result.products_loading = sale_products.products_for(
            ad.store.location_id, ad, result.matches
        )
        lines, savings = sale_products.price_lines(
            ad.store.location_id, ad, result.recipes
        )
        result.recipes = sale_match.rank_by_savings(lines, savings)
    return result


@router.get("/plan/options", response_model=PlanOptions)
def plan_options(user_id: str = Depends(get_current_user_id)) -> PlanOptions:
    """The priorities to choose from (some coming soon) and the usual servings."""
    return PlanOptions(
        priorities=meal_plan.PRIORITIES,
        default_servings=get_store().get(user_id).default_servings or 4,
    )


@router.post("/plan/shortlist", response_model=MealShortlist)
def plan_shortlist(
    body: MealPlanRequest, user_id: str = Depends(get_current_user_id)
) -> MealShortlist:
    """The recipes that fit each planned meal, with the facts the debate
    will use. No AI runs here. Saved, so the debate uses this same list."""
    return meal_plan.remember(user_id, body, _shortlist(user_id, body)[0])


@router.post("/plan/debate", response_model=MealDebate)
def plan_debate(
    body: DebateRequest, user_id: str = Depends(get_current_user_id)
) -> MealDebate:
    """Start the debate over a shortlist the person was shown; poll for
    the result."""
    found = meal_plan.recall(user_id, body.shortlist_id)
    if found is None:
        raise HTTPException(
            status_code=404, detail="That shortlist has expired. Find recipes again."
        )
    req, shortlist = found
    try:
        return meal_debate.start(
            user_id, req, shortlist, sale_match.user_recipes(user_id), body.request
        )
    except meal_debate.AlreadyPlanning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/plan/debate/{debate_id}/revise", response_model=MealDebate)
def plan_revise(
    debate_id: str, body: ReviseRequest, user_id: str = Depends(get_current_user_id)
) -> MealDebate:
    """Send a finished plan back to the planner with a change to make
    ("swap Thursday for something with chicken"); poll for the result."""
    try:
        found = meal_debate.revise(user_id, debate_id, body.message)
    except meal_debate.AlreadyPlanning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if found is None:
        raise HTTPException(status_code=404, detail="That plan has expired. Start again.")
    return found


@router.get("/plan/debate/{debate_id}", response_model=MealDebate)
def plan_debate_status(
    debate_id: str, user_id: str = Depends(get_current_user_id)
) -> MealDebate:
    found = meal_debate.get(user_id, debate_id)
    if found is None:
        raise HTTPException(status_code=404, detail="That plan has expired. Start again.")
    return found


def _shortlist(user_id: str, body: MealPlanRequest) -> tuple[MealShortlist, list]:
    problem = meal_plan.check(body)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    recipes = sale_match.user_recipes(user_id)
    have = {r.recipe_id for r in recipes}
    if any(f.recipe_id not in have for f in body.fixed):
        raise HTTPException(
            status_code=400,
            detail="A meal you're already making isn't in your recipes anymore. Remove it and try again.",
        )
    savings, items, store = (_plan_savings(user_id) if "sale" in body.priorities
                             else ({}, {}, ""))
    return meal_plan.shortlist(user_id, body, recipes, savings=savings,
                               sale_items=items, store=store), recipes


def _plan_savings(
    user_id: str,
) -> tuple[dict[str, float] | None, dict[str, list[tuple[str, str, float | None]]], str]:
    """Recipe id -> dollars saved this week (None while still matching);
    recipe id -> its (ingredient, ad item, saving) on sale; and the store.
    No store or no ad means no savings, not an error."""
    try:
        ad = _weekly_ad(user_id)
    except HTTPException:
        return {}, {}, ""
    result = sale_match.sale_matches(user_id, ad)
    if result.status in ("waiting_for_ad", "matching"):
        return None, {}, ""
    if ad.store is None:
        return {}, {}, ""
    _products, loading = sale_products.products_for(ad.store.location_id, ad, result.matches)
    if loading:
        return None, {}, ""
    lines, savings = sale_products.price_lines(ad.store.location_id, ad, result.recipes)
    ranked = sale_match.rank_by_savings(lines, savings)
    names = {i.id: " ".join(x for x in (i.brand, i.name) if x).strip() for i in ad.items}

    def named(line) -> str:
        item = next((i for i in ad.items if i.id == line.item_ids[0]), None)
        # The line's own product when the tile names another brand's first.
        if item is not None and line.deal_name and line.deal_name != item.name:
            return line.deal_name
        return names.get(line.item_ids[0], "")

    items = {
        r.recipe_id: [(line.ingredient, named(line), line.savings)
                      for line in r.on_sale if line.item_ids]
        for r in ranked
    }
    return {r.recipe_id: r.savings for r in ranked}, items, ad.merchant


@router.get("/deals/{item_id}/products", response_model=DealProducts)
def deal_products(
    item_id: int, q: str | None = None, user_id: str = Depends(get_current_user_id)
) -> DealProducts:
    """Products at the user's store for one deal, to pick from: those the
    tile names that fit the deal, or a search of the shopper's own."""
    ad = _weekly_ad(user_id)
    item = next((i for i in ad.items if i.id == item_id), None)
    if item is None or ad.store is None:
        raise HTTPException(status_code=404, detail="That deal isn’t in this week’s ad.")
    if q is not None and len(q.strip()) < 3:
        raise HTTPException(status_code=400, detail="Search for at least 3 letters.")
    try:
        found = sale_products.shop_choices(item, ad.store.location_id, q, ad=ad)
    except KrogerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return DealProducts(products=found)


@router.post("/cart", response_model=CartResult)
def add_to_cart(body: AddProduct, user_id: str = Depends(get_current_user_id)) -> CartResult:
    """Add one picked product to the user's Kroger cart, at most once."""
    saved = get_store().get(user_id).kroger_store
    if not saved:
        raise HTTPException(
            status_code=400,
            detail="Choose a store on the Kroger Connection tab of your Profile.",
        )
    try:
        done = orders.add_product(
            user_id, KrogerStore(**saved).location_id, body.upc, body.quantity, body.modality
        )
    except (Conflict, KrogerAuthError) as exc:
        # Not 401: that would look like being signed out of Thyme.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KrogerError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return CartResult(added=done.added, unknown=done.unknown, message=done.message)


def _weekly_ad(user_id: str) -> WeeklyAd:
    saved = get_store().get(user_id).kroger_store
    store = KrogerStore(**saved) if saved else None
    if not store:
        raise HTTPException(
            status_code=400,
            detail="Choose a store on the Kroger Connection tab of your Profile.",
        )
    zip_code = store.zip_code or flipp.zip_from_address(store.address)
    if not zip_code:
        raise HTTPException(
            status_code=400,
            detail="Your saved Kroger store is missing its ZIP code. Re-select it on the Kroger Connection tab.",
        )
    try:
        ad = flipp.weekly_ad(zip_code, store.name)
    except flipp.FlippError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    ad.store = store
    return ad


@router.get("", response_model=StubStatus)
def shop_root() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="Grocery list and store-order adapters will live here.",
    )


@router.get("/list", response_model=StubStatus)
def grocery_list() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="TODO: build grocery list from the week plan.",
    )


@router.post("/order", response_model=StubStatus)
def place_order() -> StubStatus:
    return StubStatus(
        module="shop",
        detail="TODO: place orders with Walmart, Amazon, or Sam's Club.",
    )
