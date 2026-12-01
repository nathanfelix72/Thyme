"""Shopping run endpoints. Every one is scoped to the signed-in user."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field, StringConstraints

from app.modules.recipes.ingredients import load_ingredient_table
from app.modules.recipes.schemas import Ingredient
from app.modules.settings.store import get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shop import orders
from app.modules.shop.agent import (
    MAX_NOTE,
    MAX_RETRIES,
    ShopContext,
    describe_coverage,
    ingredient_text,
)
from app.modules.shop.allergens import (
    allergen_hits,
    allergen_labels,
    allergens_in,
    claimed_free,
)
from app.modules.shop.catalog import excluded_match, is_house_brand, unit_price
from app.modules.shop.kroger_client import KrogerAuthError, KrogerError
from app.modules.shop.runs import (
    MAX_INGREDIENTS,
    MAX_QUANTITY,
    Conflict,
    Item,
    Modality,
    Run,
    RunError,
    RunNotFound,
    get_run_store,
)
from app.modules.shop.schemas import KrogerProduct

router = APIRouter(prefix="/api/shop/runs", tags=["shop"])

UserId = Annotated[str, Depends(get_current_user_id)]
RunId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
Pos = Annotated[int, Path(ge=0, lt=MAX_INGREDIENTS)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]


# --- requests ---


class IngredientIn(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    quantity: Annotated[str, StringConstraints(max_length=40)] | None = None
    unit: Annotated[str, StringConstraints(max_length=40)] | None = None


class StartRun(BaseModel):
    """No store, user or preferences here: those come from saved settings."""

    title: Text = ""
    servings: int | None = Field(default=None, ge=1, le=100)
    ingredients: list[IngredientIn] = Field(min_length=1, max_length=MAX_INGREDIENTS)
    all_ingredients: list[Text] = Field(default_factory=list, max_length=100)
    steps: list[Annotated[str, StringConstraints(max_length=4000)]] = Field(
        default_factory=list, max_length=100
    )
    raw_text: Annotated[str, StringConstraints(max_length=40000)] = ""
    modality: Modality = "PICKUP"


class CheckedIngredient(BaseModel):
    name: Annotated[str, StringConstraints(max_length=1000)]
    ingredient_id: Annotated[str, StringConstraints(max_length=300)] | None = None


class AllergyCheck(BaseModel):
    ingredients: list[CheckedIngredient] = Field(max_length=500)


class Decision(BaseModel):
    version: int


class Change(Decision):
    upc: str = Field(pattern=r"^[0-9]{13}$")
    quantity: int = Field(ge=1, le=MAX_QUANTITY)


class Retry(Decision):
    note: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=MAX_NOTE)
    ] = ""


class Search(BaseModel):
    term: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=80)
    ]


# --- responses ---


class ProductView(KrogerProduct):
    unit_price: str | None = None
    store_brand: bool = False
    # The user's excluded ingredient that this product's name mentions.
    excluded_because: str | None = None
    # The user's allergens its name points to. Empty never means safe.
    allergens: list[str] = Field(default_factory=list)


class StepView(BaseModel):
    """One thing the agent did, for showing its work."""

    tool: str
    detail: str = ""
    error: bool = False


class CoverageView(BaseModel):
    """Package math done in code, for the product and quantity on screen."""

    enough: bool
    packages_needed: int
    share: float
    total_price: float | None = None
    need: str
    have: str
    estimate: bool  # the agent's amount, because the recipe's was unusable


class NeedView(BaseModel):
    food: str = ""
    form: str = ""
    amount: float | None = None
    unit: str = ""
    must_have: list[str] = Field(default_factory=list)
    uncertain: str = ""


class ItemView(BaseModel):
    pos: int
    ingredient: str
    status: str
    version: int
    agent_status: str | None = None
    reason: str = ""
    note: str | None = None
    product: ProductView | None = None
    quantity: int = 1
    alternatives: list[ProductView] = Field(default_factory=list)
    retries_left: int = MAX_RETRIES
    steps: list[StepView] = Field(default_factory=list)
    need: NeedView | None = None
    coverage: CoverageView | None = None
    # About the agent's own pick, so empty once the person chooses another.
    confidence: str | None = None
    quantity_reason: str = ""
    tradeoff: str = ""
    better_deal: str = ""
    alternative_notes: dict[str, str] = Field(default_factory=dict)


class RunView(BaseModel):
    id: str
    title: str
    modality: Modality
    searching: bool
    approved_total: float
    items: list[ItemView]


class AllergyCheckResult(BaseModel):
    allergies: list[str]  # every allergen the person avoids
    hits: list[list[str]]  # per ingredient, in the order sent


class ProductList(BaseModel):
    products: list[ProductView]


class AddResult(BaseModel):
    added: int
    sent_back: int
    unknown: int
    message: str
    run: RunView


def _product(product: KrogerProduct, ctx: ShopContext) -> ProductView:
    text = f"{product.brand} {product.name}"
    return ProductView(
        allergens=allergen_hits(text, ctx.allergies),
        **product.model_dump(),
        unit_price=unit_price(product),
        store_brand=is_house_brand(product),
        excluded_because=excluded_match(text, ctx.excluded),
    )


def _step(entry: dict[str, Any]) -> StepView:
    args = entry.get("args") or {}
    detail = args.get("term") or args.get("note") or args.get("reason") or ""
    if entry.get("tool") == "state_need":
        detail = args.get("food") or ""
    if entry.get("error"):
        detail = entry.get("result") or ""
    return StepView(
        tool=str(entry.get("tool") or "unknown"),
        detail=str(detail)[:200],
        error=bool(entry.get("error")),
    )


def _item(item: Item, ctx: ShopContext) -> ItemView:
    result = item.result or {}
    suggested = [result.get("product"), *result.get("alternatives", [])]
    upcs = dict.fromkeys(p["upc"] for p in suggested if p)
    # The reason is about the agent's own pick, so hide it beside another product.
    picked = (result.get("product") or {}).get("upc")
    own = item.upc in (None, picked)
    reason = result.get("reason") or "" if own else ""
    need = result.get("need")
    covered = (
        describe_coverage(item.ingredient, need, item.product, item.quantity)
        if item.product
        else None
    )
    # It explains one number, so it is stale once that number changes.
    same_quantity = own and item.quantity == result.get("quantity")
    return ItemView(
        pos=item.pos,
        ingredient=ingredient_text(item.ingredient),
        status=item.status,
        version=item.version,
        agent_status=result.get("status"),
        reason=reason,
        note=item.note,
        product=_product(item.product, ctx) if item.product else None,
        quantity=item.quantity,
        alternatives=[
            _product(item.offered[upc], ctx)
            for upc in upcs
            if upc != item.upc and upc in item.offered
        ],
        retries_left=max(0, MAX_RETRIES - result.get("retries", 0)),
        steps=[_step(entry) for entry in result.get("trace", [])],
        need=NeedView(**need) if need else None,
        coverage=CoverageView(**covered) if covered else None,
        confidence=result.get("confidence") if own else None,
        quantity_reason=result.get("quantity_reason", "") if same_quantity else "",
        tradeoff=result.get("tradeoff", "") if own else "",
        better_deal=result.get("better_deal", "") if own else "",
        alternative_notes=result.get("alternative_notes", {}) if own else {},
    )


def _view(run: Run, ctx: ShopContext) -> RunView:
    total = sum(
        item.product.price * item.quantity
        for item in run.items
        if item.status == "approved" and item.product and item.product.price
    )
    return RunView(
        id=run.id,
        title=run.context.recipe_title,
        modality=run.modality,
        searching=any(i.status in ("queued", "searching") for i in run.items),
        approved_total=round(total, 2),
        items=[_item(item, ctx) for item in run.items],
    )


def _load(user_id: str, run_id: str) -> RunView:
    run = get_run_store().get(user_id, run_id)
    return _view(run, orders.current_context(user_id, run))


@contextmanager
def _http_errors() -> Iterator[None]:
    try:
        yield
    except RunNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except (Conflict, KrogerAuthError) as exc:
        # Not 401: that would look like being signed out of Thyme.
        raise HTTPException(409, str(exc)) from exc
    except RunError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KrogerError as exc:
        raise HTTPException(502, str(exc)) from exc


# --- endpoints ---


@router.post("", response_model=RunView, status_code=201)
def start(body: StartRun, user_id: UserId) -> RunView:
    recipe = ShopContext(
        location_id="",
        recipe_title=body.title,
        servings=body.servings,
        ingredients=body.all_ingredients,
        steps=body.steps,
        raw_text=body.raw_text,
    )
    ingredients = [Ingredient(**i.model_dump()) for i in body.ingredients]
    with _http_errors():
        run_id = orders.start_run(user_id, recipe, ingredients, body.modality)
        return _load(user_id, run_id)


@router.post("/allergy-check", response_model=AllergyCheckResult)
def allergy_check(body: AllergyCheck, user_id: UserId) -> AllergyCheckResult:
    """Which recipe ingredients to leave unchecked. Uses the catalog too."""
    allergies = list(get_store().get(user_id).allergies or [])
    table = load_ingredient_table() if allergies else {}
    hits = []
    for row in body.ingredients:
        listed = table.get(row.ingredient_id or "", {}).get("allergens", [])
        found = allergens_in(row.name) | (set(listed) - claimed_free(row.name))
        hits.append(allergen_labels([a for a in allergies if a in found]))
    return AllergyCheckResult(allergies=allergen_labels(allergies), hits=hits)


@router.get("/{run_id}", response_model=RunView)
def get_run(run_id: RunId, user_id: UserId) -> RunView:
    with _http_errors():
        return _load(user_id, run_id)


@router.post("/{run_id}/items/{pos}/approve", response_model=RunView)
def approve(run_id: RunId, pos: Pos, body: Decision, user_id: UserId) -> RunView:
    with _http_errors():
        get_run_store().approve(user_id, run_id, pos, body.version)
        return _load(user_id, run_id)


@router.post("/{run_id}/items/{pos}/skip", response_model=RunView)
def skip(run_id: RunId, pos: Pos, body: Decision, user_id: UserId) -> RunView:
    with _http_errors():
        get_run_store().skip(user_id, run_id, pos, body.version)
        return _load(user_id, run_id)


@router.post("/{run_id}/items/{pos}/reopen", response_model=RunView)
def reopen(run_id: RunId, pos: Pos, body: Decision, user_id: UserId) -> RunView:
    with _http_errors():
        get_run_store().reopen(user_id, run_id, pos, body.version)
        return _load(user_id, run_id)


@router.post("/{run_id}/items/{pos}/change", response_model=RunView)
def change(run_id: RunId, pos: Pos, body: Change, user_id: UserId) -> RunView:
    with _http_errors():
        get_run_store().change(
            user_id, run_id, pos, body.version, upc=body.upc, quantity=body.quantity
        )
        return _load(user_id, run_id)


@router.post("/{run_id}/items/{pos}/retry", response_model=RunView)
def retry(run_id: RunId, pos: Pos, body: Retry, user_id: UserId) -> RunView:
    with _http_errors():
        orders.retry_item(user_id, run_id, pos, body.version, body.note)
        return _load(user_id, run_id)


@router.post("/{run_id}/items/{pos}/search", response_model=ProductList)
def search(run_id: RunId, pos: Pos, body: Search, user_id: UserId) -> ProductList:
    with _http_errors():
        found = orders.search_products(user_id, run_id, pos, body.term)
        ctx = orders.current_context(user_id, get_run_store().get(user_id, run_id))
        return ProductList(products=[_product(p, ctx) for p in found])


@router.post("/{run_id}/add", response_model=AddResult)
def add(run_id: RunId, user_id: UserId) -> AddResult:
    """Takes no items: only what is recorded as approved can be sent."""
    with _http_errors():
        done = orders.add_approved(user_id, run_id)
        return AddResult(**vars(done), run=_load(user_id, run_id))
