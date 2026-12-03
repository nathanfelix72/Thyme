"""A typed budget that the draft doesn't meet: swap down as far as possible (never dropping a meal), and say what
the cheapest plan costs if it's still over."""

from __future__ import annotations

import logging
from copy import deepcopy
from datetime import date
from typing import Any

from app.modules.budget import plan_edits, planning
from app.modules.calendar import busy_days

log = logging.getLogger("thyme.cheapest")


def fit(user_id: str, plan: dict[str, Any], timezone_name: str, cap: float) -> dict[str, Any]:
    if not (plan.get("budget") or {}).get("over_by"):
        return plan
    try:
        session, _ = planning.open_session(user_id)
        if session is None:
            return plan
        planning.for_plan(session, plan)
        working = deepcopy(plan)
        _cheaper_busy_nights(user_id, working, timezone_name, session)
        plan_edits._make_cheaper(user_id, working, timezone_name, session, cap, at_least_one=False)  # noqa: SLF001
        busy_days.finalize(working, user_id)
        planning.attach(working, user_id, session=session)
        if (working["budget"].get("estimated_total") or 0) <= (plan["budget"].get("estimated_total") or 0):
            plan = working
        if plan["budget"].get("over_by"):
            plan["cheapest_total"] = plan["budget"]["estimated_total"]
    except Exception:  # noqa: BLE001 - the draft stands, with its over-budget warning
        log.warning("could not find a cheaper plan", exc_info=True)
    return plan


def _cheaper_busy_nights(user_id: str, plan: dict[str, Any], timezone_name: str, session: Any) -> None:
    meals = [m for m in plan["meals"] if m.get("status") == "busy_day" and m.get("plan_mode") != busy_days.SKIP]
    if not meals:
        return
    ctx = busy_days._build_context(user_id, plan, timezone_name)  # noqa: SLF001
    for meal in meals:
        busy_days._revert_leftovers(ctx.meals, meal)  # noqa: SLF001
        options = busy_days.options_for(ctx, date.fromisoformat(meal["date"]))
        others = ctx.plan_recipe_ids({meal["date"]})
        if any(o["kind"] == busy_days.NO_COOK for o in options):  # compare every no-cook recipe, not just the two offered
            seen = {o.get("recipe_id") for o in options}
            for cand in ctx.pool():
                recipe = cand.recipe
                if recipe.recipe_id not in seen and busy_days._is_no_cook(recipe.title, recipe.total_time_minutes):  # noqa: SLF001
                    options.insert(-1, {"kind": busy_days.NO_COOK, "id": f"{busy_days.NO_COOK}:{recipe.recipe_id}", "events": [], "cand": cand,
                                        "recipe_id": recipe.recipe_id, "meal_name": recipe.title, "extra_cost": None, "score": 0.0})
        priced = []
        for index, option in enumerate(options):
            if option["kind"] == busy_days.SKIP or (not option.get("recipe_id") and option["kind"] != busy_days.PANTRY_LEFTOVERS):
                continue
            cost = 0.0 if option["kind"] == busy_days.PANTRY_LEFTOVERS else option.get("extra_cost")
            if cost is None:
                cost = session.marginal(option["recipe_id"], others)
            if cost is not None:
                priced.append((cost, index, option))
        if priced:
            best = min(priced, key=lambda p: (p[0], p[1]))[2]
            shown = [o for o in options if o["kind"] != busy_days.NO_COOK or o is best][:8]  # keep the draft small
            if best not in shown:
                shown.append(best)
            busy_days.apply(plan["meals"], meal["date"], best, shown)
