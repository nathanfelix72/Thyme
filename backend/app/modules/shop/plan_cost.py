"""What a meal plan costs, for the planner agent (meal_debate.py).

Prices come from the Budget page's own estimate (budget/planning.py): the
person's Kroger store, pantry items free, each ingredient bought once
across the week, leftovers costing nothing more. Pricing an ingredient for
the first time is a Kroger lookup (about half a second; 24 hours cached),
so the shortlist's ingredients are looked up in the background as soon as
planning starts.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from app.modules.shop.schemas import MealCandidate, PlannedMeal

logger = logging.getLogger(__name__)

PRICES_WAIT_SECONDS = 45.0  # how long the planner waits for the shortlist's prices
MAX_LOOKUPS = 400  # new Kroger lookups for one plan's shortlist
LOOKUP_WORKERS = 8


class PlanCost:
    """One plan's pricing: a Budget-page session for this household, used by
    one thread at a time."""

    def __init__(self, user_id: str, *, servings: int, budget: float | None):
        from app.modules.budget import planning

        self.budget = budget
        self.reason: str | None = None  # why prices can't be looked up
        self._lock = threading.Lock()
        self._ready = threading.Event()
        try:
            self.session, self.reason = planning.open_session(user_id)
        except Exception:  # noqa: BLE001 - plan without prices
            logger.warning("pricing session failed", exc_info=True)
            self.session, self.reason = None, planning.REASON_LOOKUP_FAILED
        if self.session is not None:
            self.session.household = servings
            # A whole shortlist, not one plan: more lookups, a few more at once.
            self.session.max_lookups = MAX_LOOKUPS
            self.session.workers = LOOKUP_WORKERS
            if budget is None:
                self.budget = self.session.weekly
        self.costs: dict[str, float | None] = {}  # recipe id -> one meal of it, for the household

    @property
    def available(self) -> bool:
        return self.session is not None

    def start(self, candidates: list[MealCandidate]) -> None:
        """Look up the candidates' ingredient prices in the background."""
        if self.session is None:
            self._ready.set()
            return
        ids = list(dict.fromkeys(c.recipe_id for c in candidates))
        threading.Thread(target=self._price_all, args=(ids,), daemon=True,
                         name="plan-prices").start()

    def _price_all(self, recipe_ids: list[str]) -> None:
        try:
            # Every ingredient in one parallel batch, then each recipe's cost.
            with self._lock:
                found = [self.session.needs(rid) for rid in recipe_ids]
                self.session.prefetch([n for rn in found if rn for n in rn.needs])
            for rid in recipe_ids:
                self.recipe_cost(rid)
        except Exception:  # noqa: BLE001 - costs stay unknown
            logger.warning("pricing the shortlist failed", exc_info=True)
        finally:
            self._ready.set()

    def wait(self, seconds: float = PRICES_WAIT_SECONDS) -> bool:
        """Whether the shortlist's prices are in (waiting up to `seconds`)."""
        return self._ready.wait(seconds)

    def recipe_cost(self, recipe_id: str) -> float | None:
        """One meal of the recipe for the household, on its own; None when
        it can't be priced well (most of its ingredients unpriced)."""
        if self.session is None:
            return None
        with self._lock:
            if recipe_id in self.costs:
                return self.costs[recipe_id]
            needs = self.session.needs(recipe_id)
            if needs is None:
                self.costs[recipe_id] = None
                return None
            self.session.prefetch(needs.needs)
            out = self._estimate([{"recipe_id": recipe_id}])
            cost = None
            if out.get("status") == "ok":
                bought = len(needs.needs) + len(needs.unmatched)  # lines not in the pantry
                missed = len(out["unpriced"])
                # Half or more unpriced: the number would mislead. All from
                # the pantry: it costs nothing more.
                if bought == 0 or missed * 2 < bought:
                    cost = out["estimated_total"]
            self.costs[recipe_id] = cost
            return cost

    def plan_cost(self, plan: list[PlannedMeal], labels: dict[tuple[int, str], str]) -> dict[str, Any]:
        """The whole plan priced: total, budget, each meal, what couldn't be priced."""
        from app.modules.budget import planning

        if self.session is None:
            return planning.unavailable(self.reason or planning.REASON_LOOKUP_FAILED, cap=self.budget)
        feeds = {p.leftovers_from_day for p in plan if p.leftovers_from_day is not None}
        meals = []
        for p in plan:
            meal: dict[str, Any] = {"recipe_id": p.recipe_id,
                                    "meal_name": f"{labels.get((p.day, p.meal), f'Day {p.day}')}: {p.title}"}
            if p.leftovers_from_day is not None:
                meal["leftovers_of"] = p.leftovers_from_day
            elif p.day in feeds:
                meal["batch"] = "double"  # cooked big enough for its leftovers
            meals.append(meal)
        with self._lock:
            return self._estimate(meals)

    def _estimate(self, meals: list[dict[str, Any]]) -> dict[str, Any]:
        from app.modules.budget import planning

        return planning.estimate_plan_cost(self.session.user_id, meals, cap=self.budget,
                                           session=self.session)


def summary(priced: dict[str, Any]) -> str:
    """The plan's cost in one line, for the planner."""
    if priced.get("status") != "ok":
        return priced.get("message") or "Prices are unavailable."
    total, budget = priced["estimated_total"], priced.get("budget")
    line = f"About ${total:.2f} at {priced.get('store_name') or 'your store'}"
    if budget:
        line += (f", ${priced['over_by']:.2f} over the ${budget:.2f} budget" if priced.get("over_by")
                 else f", ${priced['remaining']:.2f} under the ${budget:.2f} budget")
    missed = len(priced.get("unpriced") or [])
    if missed:
        line += f" ({missed} ingredient{'s' if missed != 1 else ''} couldn't be priced, so it's an underestimate)"
    return line + "."
