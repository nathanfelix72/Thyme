"""What's on sale for each ingredient of a recipe order, told to the agent.

When a recipe is ordered, each ingredient on sale in this week's ad gets a
note: the deal, the term that finds it at Kroger, and the products on the
deal. The agent still searches and chooses (it can only pick products it
was shown), but prefers the sale product when it fits the recipe.

Only already-saved matches and products are used: starting an order never
waits for, or pays for, matching the ad.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.modules.recipes.schemas import Ingredient
from app.modules.settings.store import get_store
from app.modules.shop import flipp, sale_match, sale_products
from app.modules.shop.schemas import KrogerProduct, KrogerStore, SaleItem, SaleMatch

logger = logging.getLogger(__name__)

_PRODUCTS_SHOWN = 3


def _deal_text(item: SaleItem) -> str:
    price = f"${item.price:.2f}" if item.price is not None else ""
    return " ".join(part for part in (item.name, price, item.deal) if part)


def hint(deals: list[tuple[SaleMatch, list[KrogerProduct]]]) -> str:
    """The note for one ingredient."""
    lines = []
    for match, products in deals:
        line = f'- {_deal_text(match.item)}. Search "{match.search_term}" to find it.'
        if products:
            names = "; ".join(
                f"{p.name}{f' ({p.size})' if p.size else ''}"
                for p in products[:_PRODUCTS_SHOWN]
            )
            line += f" Products on the deal: {names}."
        lines.append(line)
    return (
        "On sale this week at the person's store:\n"
        + "\n".join(lines)
        + "\nPrefer a product on sale when it fits what the recipe needs; "
        "otherwise choose as usual."
    )


@dataclass
class OrderSale:
    """What's on sale for one ingredient of an order."""

    note: str  # told to the agent
    deals: list[dict[str, Any]]  # saved with the order, see sale_label


def _deal(match: SaleMatch, products: list[KrogerProduct]) -> dict[str, Any]:
    return {
        "item": match.item.model_dump(),
        "search_term": match.search_term,
        "upcs": [p.upc for p in products],
    }


def sale_label(product: KrogerProduct, deals: list[dict[str, Any]]) -> str | None:
    """"On sale: Kroger Cheese $2.99 with card" when the product is on one
    of the ingredient's deals: a product found for the deal, or one of the
    deal's brand and size whose name has every word of the deal's search
    term ("kroger cheese" covers Kroger Shredded Monterey Jack Cheese;
    "beef sirloin roast" doesn't cover a chuck roast)."""
    for deal in deals:
        try:
            item = SaleItem(**deal["item"])
            term = str(deal.get("search_term") or "")
        except (KeyError, TypeError, ValueError):
            continue
        listed = product.upc in (deal.get("upcs") or [])
        named = bool(term) and sale_products._name_words(term) <= sale_products._name_words(
            product.name
        )
        if listed or (named and sale_products.choose(item, term, [product], limit=None)):
            return f"On sale: {_deal_text(item)}"
    return None


def for_order(user_id: str, ingredients: list[Ingredient]) -> dict[int, OrderSale]:
    """Position in `ingredients` -> what's on sale for it. Empty when
    anything is missing or fails: an order never depends on the ad."""
    try:
        saved = get_store().get(user_id).kroger_store
        store = KrogerStore(**saved) if saved else None
        zip_code = flipp.zip_from_address(store.address) if store else None
        if not store or not zip_code:
            return {}
        ad = flipp.weekly_ad(zip_code, store.name)
        if ad.loading:
            return {}
        matches = [
            m for m in sale_match.sale_matches(user_id, ad).matches
            if m.status == "matched" and m.search_term
        ]
        products, _ = sale_products.products_for(store.location_id, ad, matches)
    except Exception:  # the ad is a bonus: never block an order on it
        logger.warning("no sale hints for this order", exc_info=True)
        return {}

    # Matches name ingredients the way the matcher grouped them.
    by_group: dict[str, list[SaleMatch]] = {}
    for match in matches:
        for name in match.ingredients:
            key = sale_match._group_key(name)
            if key and match not in by_group.setdefault(key, []):
                by_group[key].append(match)

    out = {}
    for pos, ingredient in enumerate(ingredients):
        key = sale_match._group_key(ingredient.name)
        deals = by_group.get(key or "")
        if deals:
            found = [(m, products.get(m.item.id, [])) for m in deals]
            out[pos] = OrderSale(
                note=hint(found), deals=[_deal(m, p) for m, p in found]
            )
    return out
