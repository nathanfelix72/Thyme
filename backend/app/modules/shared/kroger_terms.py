"""How an ingredient becomes a Kroger product search.

One rule, shared by the ingredient price endpoint (ingredients/router.py) and
the budget cost estimate (budget/service.py) so both look up the same product.
"""

from __future__ import annotations


def kroger_search_term(ingredient_id: str, aliases: list[str] | None) -> str:
    """First alias if there is one, else the id with underscores as spaces."""
    if aliases:
        return aliases[0]
    return ingredient_id.replace("_", " ")
