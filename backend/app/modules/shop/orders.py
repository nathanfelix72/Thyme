"""Runs agents in the background, and adds approved items to the cart."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from app.modules.recipes.schemas import Ingredient
from app.modules.settings.store import get_store
from app.modules.shop import agent, cart, kroger_account, kroger_client, sale_hints
from app.modules.shop.kroger_client import (
    KrogerAuthError,
    KrogerCartUnknown,
    KrogerError,
)
from app.modules.shop.runs import (
    INTERRUPTED,
    Conflict,
    Item,
    Modality,
    RunError,
    cart_items,
    get_run_store,
    sellable,
)
from app.modules.shop.schemas import CartItem, KrogerProduct

logger = logging.getLogger(__name__)

MAX_ACTIVE_RUNS = 2  # per user, still searching
RETRY_BUDGET = 20  # Kroger calls for one "try again"
_THREAD = "item"  # each item gets its own graph and memory, so one name will do

# Shared by every user, so one large recipe cannot start dozens of agents.
_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="shop-agent")


def _submit(work: Callable[[], None]) -> None:
    _pool.submit(work)


def _model(user_id: str) -> Any:
    try:
        return agent.model_for(get_store().get(user_id))
    except ValueError as exc:
        # build_chat_model's own message, such as a missing API key.
        raise RunError(f"{exc} Check AI settings.") from exc
    except Exception as exc:  # noqa: BLE001 — provider SDKs vary
        logger.warning("shop agent model setup failed: %s", type(exc).__name__)
        raise RunError("The AI model could not be set up. Check AI settings.") from exc


def _work(
    run_id: str, pos: int, ticket: int, retries: int, search: Callable[[], Any]
) -> None:
    """Run one agent and always save something, so no item is left searching."""
    try:
        result, snapshot = search()
    except Exception as exc:  # noqa: BLE001 — the item must still be closed out
        logger.warning("shop agent crashed: %s", type(exc).__name__)
        result, snapshot = INTERRUPTED, None
    result = {**result, "retries": max(retries, result.get("retries", 0))}
    get_run_store().save_result(run_id, pos, ticket, result, snapshot)


def start_run(
    user_id: str,
    recipe: agent.ShopContext,
    ingredients: list[Ingredient],
    modality: Modality,
) -> str:
    settings = get_store().get(user_id)
    if not settings.kroger_refresh_token:
        raise KrogerAuthError("Connect your Kroger account on the Kroger Connection tab of your Profile.")
    if not settings.kroger_store:
        raise Conflict("Choose a preferred store on the Kroger Connection tab of your Profile.")
    model = _model(user_id)
    store = get_run_store()
    if store.active_runs(user_id) >= MAX_ACTIVE_RUNS:
        raise Conflict("Wait for your current searches to finish first.")

    sales = sale_hints.for_order(user_id, ingredients)
    # Preferences and store always come from saved settings, never the request.
    context = replace(
        recipe,
        location_id=settings.kroger_store["location_id"],
        shopping_preference=settings.shopping_preference,
        excluded=list(settings.always_exclude_ingredients or []),
        sale_hints={str(pos): sale.note for pos, sale in sales.by_pos.items()},
        sale_deals={str(pos): sale.deals for pos, sale in sales.by_pos.items()},
        sales_checked=sales.checked,
        budget=agent.CallBudget(),
    )
    run_id = store.create(user_id, context, ingredients, modality)

    def queue(pos: int, ingredient: Ingredient) -> None:
        def search() -> Any:
            graph = agent.build_agent(model, context, InMemorySaver())
            result = agent.start(
                graph,
                _THREAD,
                ingredient,
                preference=context.shopping_preference,
                sale=context.sale_hints.get(str(pos), ""),
            )
            return result, agent.snapshot(graph, _THREAD)

        def work() -> None:
            try:
                ticket = store.begin_search(run_id, pos)
            except RunError:
                return  # no longer waiting
            _work(run_id, pos, ticket, 0, search)

        _submit(work)

    for pos, ingredient in enumerate(ingredients):
        queue(pos, ingredient)
    return run_id


def retry_item(user_id: str, run_id: str, pos: int, version: int, note: str) -> None:
    model = _model(user_id)
    store = get_run_store()
    run = store.get(user_id, run_id)
    ticket, saved = store.start_retry(user_id, run_id, pos, version)
    item = run.items[pos]
    retries = (item.result or {}).get("retries", 0) + 1
    context = replace(run.context, budget=agent.CallBudget(RETRY_BUDGET))

    def search() -> Any:
        graph = agent.build_agent(model, context, InMemorySaver())
        if saved:
            agent.restore(graph, _THREAD, saved)
            result = agent.retry(graph, _THREAD, note)
        else:
            result = agent.start(
                graph,
                _THREAD,
                item.ingredient,
                note,
                context.shopping_preference,
                context.sale_hints.get(str(pos), ""),
            )
        return result, agent.snapshot(graph, _THREAD)

    _submit(lambda: _work(run_id, pos, ticket, retries, search))


def search_products(
    user_id: str, run_id: str, pos: int, term: str
) -> list[KrogerProduct]:
    """The person's own search. What they are shown becomes choosable."""
    store = get_run_store()
    run = store.get(user_id, run_id)
    if pos not in {i.pos for i in run.items}:
        store.offer(user_id, run_id, pos, [])  # raises the usual not-found
    products = kroger_client.search_products(term, run.context.location_id, limit=12)
    store.offer(user_id, run_id, pos, products)
    return products


# --- cart ---


def _remember(user_id: str, lines: list[cart.Line], source: str, unknown: bool = False) -> None:
    """Save to the Thyme cart. Kroger already has these, so a failure here
    must not look like the add failed: that invites adding them twice."""
    try:
        cart.record(user_id, lines, source, unknown)
    except Exception:  # noqa: BLE001
        logger.exception("could not save items to the Thyme cart")


def _run_lines(items: list[Item]) -> list[cart.Line]:
    return [
        (item.product, item.quantity, item.ingredient.name) for item in items if item.product
    ]


@dataclass
class AddOutcome:
    added: int = 0
    sent_back: int = 0
    unknown: int = 0
    message: str = ""


def _what_changed(item: Item, now: KrogerProduct, modality: Modality) -> str | None:
    shown = item.product
    if not sellable(now, modality):
        return f"It’s no longer available for {modality.lower()}."
    if shown is None or shown.price != now.price:
        was = f"${shown.price:.2f}" if shown and shown.price is not None else "unknown"
        new = f"${now.price:.2f}" if now.price is not None else "unknown"
        return f"The price changed from {was} to {new}."
    if shown.size != now.size:
        return f"The size changed from {shown.size} to {now.size}."
    return None


def add_approved(user_id: str, run_id: str) -> AddOutcome:
    """Send exactly the approved items to Kroger, at most once."""
    store = get_run_store()
    run = store.get(user_id, run_id)
    # Before claiming, so a sign-in problem leaves everything untouched.
    token = kroger_account.user_access_token(user_id)

    claimed = store.claim_approved(user_id, run_id)
    if not claimed:
        raise Conflict("There are no approved items to add.")

    ready = list(claimed)
    changed: list[tuple[Item, KrogerProduct, str]] = []
    try:
        current = {
            upc: kroger_client.get_product(upc, run.context.location_id)
            for upc in {item.upc for item in claimed if item.upc}
        }
        for item in claimed:
            now = current[item.upc or ""]
            why = _what_changed(item, now, run.modality)
            if why:
                changed.append((item, now, why))
        back = {item.pos for item, _, _ in changed}
        ready = [item for item in claimed if item.pos not in back]
        lines = cart_items(ready, run.modality)
        for item, now, why in changed:
            store.send_back(run_id, item, now, why)
    except Exception:
        # Nothing has been sent yet. Items already sent back are left pending,
        # because settle only touches rows that are still claimed.
        store.settle(run_id, claimed, "approved")
        raise

    if not ready:
        return AddOutcome(
            sent_back=len(changed),
            message="Nothing was added: prices or stock changed. Please review.",
        )

    try:
        kroger_client.add_to_cart(token, lines)
    except KrogerCartUnknown as exc:
        store.settle(run_id, ready, "unknown")
        _remember(user_id, _run_lines(ready), run.context.recipe_title or "Recipe", unknown=True)
        return AddOutcome(
            unknown=len(ready), sent_back=len(changed), message=str(exc)
        )
    except KrogerError as exc:
        # Refused or never connected, so definitely not added.
        if isinstance(exc, KrogerAuthError):
            kroger_account.forget(user_id)
        store.settle(run_id, ready, "approved")
        raise
    except BaseException:
        # Unexpected, possibly after sending. Never risk adding twice.
        store.settle(run_id, ready, "unknown")
        raise

    store.settle(run_id, ready, "added")
    _remember(user_id, _run_lines(ready), run.context.recipe_title or "Recipe")
    message = f"Added {len(ready)} item{'s' if len(ready) != 1 else ''} to your cart."
    if changed:
        message += f" {len(changed)} changed and need another look."
    return AddOutcome(added=len(ready), sent_back=len(changed), message=message)


def add_product(
    user_id: str, location_id: str, upc: str, quantity: int, modality: Modality
) -> AddOutcome:
    """Add one product the shopper picked from a deal, sent at most once.
    The click is the approval; the product is checked again first."""
    token = kroger_account.user_access_token(user_id)
    now = kroger_client.get_product(upc, location_id)
    if not sellable(now, modality):
        raise Conflict(f"{now.name} isn’t available for {modality.lower()} right now.")
    line = CartItem(upc=upc, quantity=quantity, modality=modality)
    try:
        kroger_client.add_to_cart(token, [line])
    except KrogerCartUnknown as exc:
        _remember(user_id, [(now, quantity, None)], "Weekly ad", unknown=True)
        return AddOutcome(unknown=quantity, message=str(exc))
    except KrogerAuthError:
        kroger_account.forget(user_id)
        raise
    _remember(user_id, [(now, quantity, None)], "Weekly ad")
    return AddOutcome(added=quantity, message=f"Added {quantity} × {now.name} to your cart.")
