"""Kroger price-check API schemas."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class KrogerPriceMatch(BaseModel):
    product_id: str | None = None
    description: str | None = None
    size: str | None = None
    regular_price: float | None = None
    promo_price: float | None = None
    image_url: str | None = None
    store_link: str


class IngredientPriceResponse(BaseModel):
    ingredient_id: str
    location_id: str
    location_name: str | None = None
    matches: list[KrogerPriceMatch] = Field(default_factory=list)


class KrogerStore(BaseModel):
    location_id: str
    name: str
    address: str = ""
    zip_code: str | None = None


class KrogerProduct(BaseModel):
    """A product as sold at one store. Built only from Kroger's response."""

    upc: str
    name: str
    brand: str = ""
    size: str = ""
    # What the shopper pays now: the promo price when there is one.
    price: float | None = None
    regular_price: float | None = None
    # None = Kroger did not report a stock level.
    in_stock: bool | None = None
    pickup: bool = False
    delivery: bool = False
    image_url: str | None = None
    page_url: str | None = None


class CartItem(BaseModel):
    upc: str = Field(pattern=r"^[0-9]{13}$")
    quantity: int = Field(ge=1, le=99)
    modality: Literal["PICKUP", "DELIVERY"] = "PICKUP"


class KrogerStatus(BaseModel):
    configured: bool
    connected: bool
    store: KrogerStore | None = None


class KrogerAuthUrl(BaseModel):
    url: str


class KrogerConnect(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=4096)


class KrogerStoreList(BaseModel):
    stores: list[KrogerStore]


class KrogerStoreSelect(BaseModel):
    location_id: str = Field(pattern=r"^[A-Za-z0-9]{1,16}$")
    zip_code: str | None = Field(default=None, pattern=r"^[0-9]{5}$")


class SaleItem(BaseModel):
    """One product in a weekly ad, from Flipp."""

    id: int
    name: str
    brand: str = ""
    # The number printed in the ad: 10.0 for "2/$10".
    ad_price: float | None = None
    # How many to buy for ad_price ("2/$10" -> 2). None without details.
    quantity: int | None = None
    # Price of one item at the deal. None when unknown or not a plain price
    # (e.g. buy one get one), so a "2/$10" is never shown as $10 each.
    price: float | None = None
    deal: str = ""  # "When you buy 2 With Card", "BUY 1, GET 1 FREE ..."
    details: str = ""  # "Select Varieties, 14-30.3 oz"
    fine_print: str = ""
    has_details: bool = False
    image_url: str | None = None
    # Deal terms read from the ad text (see flipp.deal_terms).
    coupon: bool = False  # needs a digital coupon
    min_quantity: int | None = None  # buy at least this many for the deal
    limit: int | None = None
    # "ea*" with no footnote: there may be a condition the ad text omits.
    may_have_conditions: bool = False
    # Part of a deal across several ad items, bought together ("Items must be
    # purchased in the same transaction"); the items share fine_print. The
    # amount (e.g. $15 off $60) is printed on the flyer page only.
    bundle: bool = False


class SaleMatch(BaseModel):
    """What one ad item matched among a user's recipe ingredients."""

    item: SaleItem
    # pending: not asked yet; failed: the model gave no answer for it.
    status: Literal["pending", "matched", "unmatched", "failed"] = "pending"
    ingredients: list[str] = Field(default_factory=list)  # recipe ingredient names
    search_term: str = ""  # for finding the product at Kroger
    # Ingredient name -> the term for the product it is bought as, when the
    # ad item names several ("Jif Peanut Butter or Orville Redenbacher's
    # Popcorn": peanut butter and popcorn need different searches).
    terms: dict[str, str] = Field(default_factory=dict)

    def term_for(self, ingredient: str) -> str:
        return self.terms.get(ingredient) or self.search_term


class IngredientOnSale(BaseModel):
    ingredient: str  # the line as the recipe words it
    item_ids: list[int]  # ad items (SaleMatch.item.id) it can be bought as
    # The search term for this line's product on each of those items, in
    # the same order (an item can name several products).
    terms: list[str] = Field(default_factory=list)
    # Dollars saved buying it on sale (the best of its deals); None = unknown.
    savings: float | None = None
    # The first deal as it applies to this line: the product it names
    # ("Orville Redenbacher's Popcorn" on a Jif tile) and its picture.
    deal_name: str = ""
    image_url: str | None = None


class RecipeOnSale(BaseModel):
    recipe_id: str
    title: str
    ingredient_count: int
    deal_count: int  # different ad items its on-sale lines can be bought as
    # Dollars saved buying one of each on-sale ingredient: each line's best
    # deal, each deal counted once.
    savings: float = 0.0
    on_sale: list[IngredientOnSale]


class SaleMatches(BaseModel):
    flyer_id: int
    merchant: str
    valid_from: str
    valid_to: str
    # no_recipes / waiting_for_ad: nothing to do yet; matching: ask again shortly.
    status: Literal["no_recipes", "waiting_for_ad", "matching", "done"] = "done"
    ingredient_count: int = 0
    error: str | None = None
    matches: list[SaleMatch] = Field(default_factory=list)
    # Recipes with at least one ingredient on sale, most on sale first.
    recipes: list[RecipeOnSale] = Field(default_factory=list)
    # Kroger products for each matched deal, by ad item id, best first.
    products: dict[int, list[KrogerProduct]] = Field(default_factory=dict)
    products_loading: bool = False


class FlyerLayout(BaseModel):
    """Where the flyer's page images are: 256px tiles at
    https://f.wishabi.net/{path}{zoom}_{x}_{y}.jpg, rows counted from the
    bottom. At zoom z one pixel is resolutions[z] flyer units; item
    positions are in flyer units."""

    path: str
    width: float
    height: float
    resolutions: list[float]


class FlyerOffer(BaseModel):
    """An offer printed on the flyer's artwork rather than on one item,
    e.g. "Save $15 when you spend $60 on select baby items"."""

    headline: str
    kind: Literal["spend_save", "buy_save", "percent_off"]
    spend: float | None = None  # dollars to spend
    save: float | None = None  # dollars off
    buy_count: int | None = None  # items to buy
    percent: float | None = None
    applies_to: str = ""
    fine_print: str = ""
    item_ids: list[int] = Field(default_factory=list)  # ad items it covers


class WeeklyAd(BaseModel):
    flyer_id: int
    merchant: str
    valid_from: str
    valid_to: str
    # False until every item has its deal details.
    complete: bool = True
    # True while details are being fetched: ask again shortly.
    loading: bool = False
    store: KrogerStore | None = None
    items: list[SaleItem] = Field(default_factory=list)
    # Kroger products for each item (by item id, best first), the dollars
    # saved on each where known, and whether more are still being found.
    products: dict[int, list[KrogerProduct]] = Field(default_factory=dict)
    savings: dict[int, float] = Field(default_factory=dict)
    products_loading: bool = False
    # Offers read from the flyer's banners, each with the items it covers.
    offers: list[FlyerOffer] = Field(default_factory=list)
    offers_loading: bool = False
    # Where the page images are; used on the server only.
    layout: FlyerLayout | None = Field(default=None, exclude=True)


class DealProducts(BaseModel):
    """Products to pick from for one weekly-ad deal."""

    products: list[KrogerProduct]


class AddProduct(BaseModel):
    """One product the shopper picked, to add to their Kroger cart."""

    upc: str = Field(pattern=r"^[0-9]{13}$")
    quantity: int = Field(default=1, ge=1, le=99)
    modality: Literal["PICKUP", "DELIVERY"] = "PICKUP"


class CartResult(BaseModel):
    added: int
    unknown: int  # sent, but Kroger never said whether it was added
    message: str


# --- Choose recipes (meal-plan debate) ---


class Priority(BaseModel):
    id: str
    label: str
    group: str
    available: bool  # False: shown greyed out, "coming soon"


class PlanOptions(BaseModel):
    priorities: list[Priority]
    default_servings: int = 4


class FixedMeal(BaseModel):
    """A meal the person is already making: the plan keeps it."""

    day: int = Field(ge=1, le=14)
    meal: Literal["breakfast", "lunch", "dinner"]
    recipe_id: str = Field(min_length=1, max_length=200)


# What every plan aims for, most important first (weighted 3, 3, 2, 1):
# use what's in the fridge, waste nothing bought, buy on sale, use staples.
PLAN_PRIORITIES = ["fridge", "use_up", "sale", "pantry"]


class PlanSlot(BaseModel):
    """One meal on the calendar that needs planning."""

    day: int = Field(ge=1, le=14)
    meal: Literal["breakfast", "lunch", "dinner"]


class MealPlanRequest(BaseModel):
    # "breakfast" / "lunch" / "dinner" -> how many of each to plan. Worked
    # out from `slots` when the calendar sends them.
    meals: dict[Literal["breakfast", "lunch", "dinner"], int] = Field(default_factory=dict)
    # The calendar: exactly which day's meals to plan (day 1 = start_date).
    # Without it, meal n of each kind goes on day n.
    slots: list[PlanSlot] = Field(default_factory=list, max_length=42)
    servings: int = Field(default=4, ge=1, le=24)
    max_minutes: int | None = Field(default=None, ge=5, le=24 * 60)
    priorities: list[str] = Field(
        default_factory=lambda: list(PLAN_PRIORITIES), min_length=1, max_length=4
    )
    # For "Fits my calendar": the plan's first day and the person's time zone.
    start_date: date | None = None
    timezone: str | None = Field(default=None, max_length=64)
    # Meals the person is already making; the rest of the plan fits around them.
    fixed: list[FixedMeal] = Field(default_factory=list, max_length=42)
    # "Anything else this week?": matching recipes join the shortlist.
    request: str = Field(default="", max_length=500)
    # What these meals may cost (None: the person's weekly budget, if any).
    # Strict: code refuses a plan over it.
    budget: float | None = Field(default=None, gt=0, lt=100000, allow_inf_nan=False)
    strict_budget: bool = False

    @model_validator(mode="after")
    def _count_slots(self) -> "MealPlanRequest":
        if self.slots:
            counts: dict = {}
            for s in self.slots:
                counts[s.meal] = counts.get(s.meal, 0) + 1
            self.meals = counts
        return self

    @field_validator("meals")
    @classmethod
    def _counts(cls, meals: dict[str, int]) -> dict[str, int]:
        if any(n < 0 or n > 14 for n in meals.values()):
            raise ValueError("Plan 0 to 14 of each meal.")
        return meals


class MealCandidate(BaseModel):
    recipe_id: str
    title: str
    meal_types: list[str]
    meal_types_guessed: bool  # from the title, not tags set by hand
    total_time_minutes: int | None = None
    servings: int | None = None
    cuisine: str | None = None
    ingredients: list[str] = Field(default_factory=list)  # needed, not optional
    pantry: list[str] = Field(default_factory=list)  # pantry items it uses
    fridge: list[str] = Field(default_factory=list)  # of those, the perishable ones
    sale_savings: float | None = None  # None: the ad isn't matched yet
    rating: int | None = None  # the person's stars, 1-5 (unrated: None)
    # One meal of it for the household at the person's store (shop/plan_cost.py);
    # None until priced, or when it can't be.
    cost: float | None = None
    # Its ingredients on sale: (ingredient, the ad item, dollars saved or None).
    sale_items: list[tuple[str, str, float | None]] = Field(default_factory=list)
    perishables: list[str] = Field(default_factory=list)
    # Ingredient -> amount the recipe uses ("2 lb"), when the recipe says.
    amounts: dict[str, str] = Field(default_factory=dict)
    # Ingredient -> how many other shortlisted recipes also use it.
    shared: dict[str, int] = Field(default_factory=dict)
    # Package-table item -> amount one batch uses, in the item's base unit
    # (oz, fl oz or a count); see shop/packages.py.
    packages: dict[str, float] = Field(default_factory=dict)
    copies: int = 1  # times this recipe is saved in the library
    # Why it's on the shortlist: the priority id that nominated it, "random"
    # (a few for variety), or "fits" (few enough recipes that all are in).
    picked_for: str = "fits"


class MealShortlist(BaseModel):
    # Saved on the server; Choose my meals plans from exactly this list.
    shortlist_id: str = ""
    slots: dict[str, int]
    servings: int = 4  # people each meal feeds
    days: int = 0  # the plan's last day
    # Package-table item -> how much the pantry has (base units), when the
    # pantry gives an amount; and the pantry's perishables by name.
    on_hand: dict[str, float] = Field(default_factory=dict)
    fridge: list[str] = Field(default_factory=list)
    store: str = ""  # whose weekly ad the sales are from ("Smith's")
    candidates: dict[str, list[MealCandidate]] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    # Every recipe that fits each meal (the candidates are picked from
    # these). Kept on the server for the planner's search_recipes; never
    # sent to the page.
    pool: dict[str, list[MealCandidate]] = Field(default_factory=dict, exclude=True)


class PriorityScore(BaseModel):
    id: str
    label: str
    rank: int  # 1 = the person's first priority
    weight: int  # how much it counts toward the total
    # 0-100, higher is better (sale, quick and pantry: against the best the
    # shortlist allows). None when the facts to measure it are missing (no
    # cook times, sale not matched yet).
    score: float | None = None
    detail: str = ""  # the measure in its own units: "$8.50 saved"


class PackageBuy(BaseModel):
    """What to buy of one ingredient so the plan wastes least."""

    item: str
    need: str  # "3.5 lb"
    have: str = ""  # in the pantry already: "1 lb"
    buy: str  # "2 lb + 1.5 lb", or "" when the pantry covers it
    left: str  # "0 oz"
    left_share: float  # left / bought, 0-1
    perishable: bool


class GroceryItem(BaseModel):
    """One line of the plan's shopping list."""

    name: str
    recipes: list[str] = Field(default_factory=list)  # titles that use it
    need: str = ""  # "3.5 lb", or the recipes' own amounts
    have: str = ""  # "1 lb", or "some" when the pantry has it without an amount
    buy: str = ""  # "2 lb + 1.5 lb", or the amount; "" when the pantry covers it
    left: str = ""  # left over after buying whole packages
    on_sale: str = ""  # the ad item, when it's on sale
    perishable: bool = False


class PlanScore(BaseModel):
    total: float | None = None  # weighted 0-100 over the scored priorities
    priorities: list[PriorityScore] = Field(default_factory=list)


class PlanSwap(BaseModel):
    """One change code found that raises a priority's score."""

    day: int
    meal: str
    recipe_id: str  # cook this there instead
    title: str
    replaces: str  # the title it replaces
    gain: float  # points on the priority asked about
    total_change: float | None = None  # points on the weighted total


class DebateRequest(BaseModel):
    """Plan from a shortlist the person was shown (MealShortlist.shortlist_id)."""

    shortlist_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    # "Anything else this week?": the person's own words, for the agent.
    request: str = Field(default="", max_length=500)


class ReviseRequest(BaseModel):
    """Send a finished plan back to the planner with a change to make."""

    message: str = Field(min_length=1, max_length=500)


class ChatTurn(BaseModel):
    role: Literal["person", "planner"]
    text: str


class PlannedMeal(BaseModel):
    day: int  # 1 = the plan's first day
    meal: str  # breakfast / lunch / dinner
    recipe_id: str
    title: str
    leftovers_from_day: int | None = None  # eaten from an earlier day's cooking
    batches: float = 1.0  # times the recipe to make (leftovers and servings)
    why: str = ""


class AgentStep(BaseModel):
    """One tool call the planner agent made."""

    tool: str
    text: str  # what it did, in words
    thought: str = ""  # what the planner said before it, if anything


class MealDebate(BaseModel):
    debate_id: str
    status: Literal["running", "done", "failed"] = "running"
    stage: str = ""  # what is happening now, for the page
    error: str | None = None
    steps: list[AgentStep] = Field(default_factory=list)
    plan: list[PlannedMeal] = Field(default_factory=list)
    summary: str = ""
    trade_offs: list[str] = Field(default_factory=list)
    # The app's optimized plan and the current one, scored by code.
    draft_score: PlanScore | None = None
    score: PlanScore | None = None
    # What the person asked for and what the planner answered, in order.
    chat: list[ChatTurn] = Field(default_factory=list)
    # Whole packages to buy for the plan, and what's left of each.
    packages: list[PackageBuy] = Field(default_factory=list)
    groceries: list[GroceryItem] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    cost: float = 0.0  # dollars, estimated from the tokens used
    # The plan priced at the person's store (budget/planning.py's estimate,
    # without its grocery list); None when prices can't be looked up.
    budget: dict[str, Any] | None = None
    # Meals the planner left out (eating out, away): {"day", "meal", "reason"}.
    skipped: list[dict[str, Any]] = Field(default_factory=list)
