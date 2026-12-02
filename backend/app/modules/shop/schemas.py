"""Kroger price-check API schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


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


class IngredientOnSale(BaseModel):
    ingredient: str  # the line as the recipe words it
    item_ids: list[int]  # ad items (SaleMatch.item.id) it can be bought as
    # Dollars saved buying it on sale (the best of its deals); None = unknown.
    savings: float | None = None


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
