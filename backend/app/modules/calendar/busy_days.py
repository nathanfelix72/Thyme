"""Busy days: instead of skipping a day with no (or too little) cooking time, offer ways to still eat well.

For a day where no normal meal fits, the planner offers, in this order of preference:

  slow_cooker / pressure_cooker  a recipe that cooks by itself; you only need a short prep window that
                                 morning (or earlier), early enough that it is done by dinner time
  leftovers                      double the previous planned day's meal; nothing is cooked on the busy day
  make_ahead                     prep a make-ahead recipe the day before, then reheat or bake it on the day
  quick                          a quick recipe that fits a short window just before dinner
  skip                           no meal (eating out, other plans); always available

Only options that really fit the calendar are offered. The best one is pre-selected (style preference,
your ratings, budget cost, variety); every fitting option is kept on the day so the user can switch with
a chat command or the plan card. Recipes' hands-on times and styles come from recipes/prep_style.py.

New logic lives here; calendar/meal_planner.py and calendar/agent.py only call `add_busy_day_options`,
`handle` and `finalize`. Meal dicts for a busy day look like:

  {date, day, status: "busy_day", plan_mode: <kind>, busy_selected: <option id>,
   busy_options: [compact options], events: [events to put on the calendar], recipe_id, meal_name, ...}

A compact option is {id, kind, recipe_id, meal_name, minutes, start} (kept small: the whole plan travels
with every chat message). Full options, with their events, are recomputed when the user switches.
"""

from __future__ import annotations

import logging
import math
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app.modules.calendar import agent_tools
from app.modules.calendar.availability import TimeWindow, choose_cooking_slot
from app.modules.calendar.schemas import AvailabilityRequest
from app.modules.recipes import prep_style
from app.modules.recipes import servings as servings_rules
from app.modules.recipes.service import get_recipe
from app.modules.recipes.schemas import Recipe

log = logging.getLogger("thyme.busy_days")

LEFTOVERS, SLOW_COOKER, PRESSURE_COOKER, MAKE_AHEAD, QUICK, SKIP = (
    "leftovers", "slow_cooker", "pressure_cooker", "make_ahead", "quick", "skip",
)
NO_COOK = "no_cook"  # assembled, not cooked: needs no time on the calendar, so a night is never a dead end
PANTRY_LEFTOVERS = "pantry_leftovers"  # a leftovers night from what's already in the pantry (no cooking, $0)
KINDS = (PANTRY_LEFTOVERS, SLOW_COOKER, PRESSURE_COOKER, LEFTOVERS, MAKE_AHEAD, QUICK, NO_COOK, SKIP)
GENERIC_NO_COOK = "No-cook night: sandwiches or a salad"
NO_COOK_TITLE = re.compile(r"\b(?:salad|sandwich|sandwiches|wrap|wraps|sub|quesadillas?|bowl)\b", re.I)
NOT_A_MEAL = re.compile(r"\bhow to\b|\b(?:dressing|vinaigrette|sauce|dip|salsa|smoothie|seasoning)\b", re.I)
NO_COOK_MINUTES = 15
EVENING_END = time(22, 0)  # a make-ahead can be prepped the evening before, up to now
# "On busy nights…": the kinds to try first
BUSY_STYLES = {"slow_make_ahead": (SLOW_COOKER, PRESSURE_COOKER, MAKE_AHEAD), "leftovers": (PANTRY_LEFTOVERS, LEFTOVERS), "quick": (QUICK, NO_COOK)}
KIND_LABELS = {
    SLOW_COOKER: "Slow cooker", PRESSURE_COOKER: "Pressure cooker", LEFTOVERS: "Leftovers", NO_COOK: "No-cook",
    MAKE_AHEAD: "Make ahead", QUICK: "Quick meal", SKIP: "Skip", PANTRY_LEFTOVERS: "Leftovers night",
}

# ---- tuning knobs ------------------------------------------------------------------------------
MORNING_START = time(6, 0)  # earliest a prep step can happen
QUICK_MIN_WINDOW_MINUTES = 15  # a quick meal needs at least this long a gap...
QUICK_LOOKBACK_MINUTES = 60  # ...in the hour before dinner
DOUBLE_BATCH_TIME_FACTOR = 1.25  # cooking a double batch takes this much longer
FINISH_NEEDED_IF_UNATTENDED_AT_LEAST = 10  # a make-ahead meal needs a reheat/bake step if it has this much cooking left
MIN_FINISH_MINUTES = 10
MAX_FINISH_MINUTES = 60
FINISH_LOOKBACK_MINUTES = 120  # reheating happens within this long before dinner
MAX_OPTIONS_PER_KIND = 2
MAX_CANDIDATES_PER_KIND = 25  # recipes tried per kind
PRICED_CANDIDATES_PER_KIND = 6  # recipes whose cost is looked up per kind
# Pre-selection: a base preference per kind (no extra cooking beats a quick meal), then adjusted by
# the recipe's rating, its budget cost and variety. Skip is only chosen when nothing else fits.
BASE_PREFERENCE = {PANTRY_LEFTOVERS: 0.62, SLOW_COOKER: 0.60, LEFTOVERS: 0.55, PRESSURE_COOKER: 0.55, QUICK: 0.50, MAKE_AHEAD: 0.45, NO_COOK: 0.20, SKIP: 0.0}
NATURAL_LEFTOVERS_BONUS = 0.05  # a recipe that already makes enough for two dinners beats cooking a double batch
FRIDGE_URGENT_DAYS = 1  # a leftover whose use-by date is this close (or sooner) is worth eating tonight
FRIDGE_URGENCY_BONUS = 0.10
MAX_LEFTOVER_OFFERS = 2  # plan-card offers for normal days
BUDGET_WEIGHT = 0.25  # score lost when an option would use the whole week's budget
VARIETY_PENALTY = 0.15  # per other busy day already using the same kind
NON_DINNER_DISH_TYPES = frozenset({"dessert", "cookies", "drink", "sauce", "breakfast"})

_DAY = r"(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"


# ---- small helpers --------------------------------------------------------------------------------


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _local_date(value: str, zone: ZoneInfo) -> date:
    return _dt(value).astimezone(zone).date()


def _weekday(d: str) -> str:
    return date.fromisoformat(d).strftime("%A")


def _subtract(windows: list[TimeWindow], blocks: list[TimeWindow]) -> list[TimeWindow]:
    out: list[TimeWindow] = []
    for w in windows:
        pieces = [w]
        for b in blocks:
            nxt: list[TimeWindow] = []
            for p in pieces:
                if b.end <= p.start or b.start >= p.end:
                    nxt.append(p)
                    continue
                if b.start > p.start:
                    nxt.append(TimeWindow(p.start, b.start))
                if b.end < p.end:
                    nxt.append(TimeWindow(b.end, p.end))
            pieces = nxt
        out.extend(pieces)
    return [w for w in out if w.duration_minutes >= 1]


def _clip(windows: list[TimeWindow], earliest: datetime | None = None, latest: datetime | None = None) -> list[TimeWindow]:
    out = []
    for w in windows:
        start = max(w.start, earliest) if earliest else w.start
        end = min(w.end, latest) if latest else w.end
        if end > start:
            out.append(TimeWindow(start, end))
    return out


def _event(role: str, title: str, meal_name: str, recipe_id: str | None, slot: TimeWindow, zone: ZoneInfo, serves: date,
           *, event_type: str = "cooking", batch: str | None = None) -> dict[str, Any]:
    return {
        "role": role, "title": title, "meal_name": meal_name, "recipe_id": recipe_id,
        "date": slot.start.astimezone(zone).date().isoformat(), "serves_date": serves.isoformat(),
        "start": slot.start.isoformat(), "end": slot.end.isoformat(), "event_type": event_type,
        **({"batch": batch} if batch else {}),
    }


def _day_prefs(plan_prefs: dict[str, Any], day_prefs: dict[str, Any], on: str) -> dict[str, Any]:
    return {**plan_prefs, **day_prefs.get(on, {})}


# ---- candidates -----------------------------------------------------------------------------------------


@dataclass
class Candidate:
    recipe: Recipe
    owner: str  # "me" | "shared"
    rating: int | None
    info: prep_style.PrepInfo


@dataclass
class Context:
    """Everything needed to price out busy-day options for one plan."""

    user_id: str
    zone: ZoneInfo
    meals: list[dict[str, Any]]  # the plan's meals; mutated by apply()
    dinner: time
    buffer: int
    plan_prefs: dict[str, Any] = field(default_factory=dict)
    day_prefs: dict[str, Any] = field(default_factory=dict)
    windows: dict[str, list[TimeWindow]] = field(default_factory=dict)
    household: int | None = None  # people to cook for (the user's default servings)
    fridge: list[dict[str, Any]] = field(default_factory=list)  # pantry leftovers (all of them; filtered per day)
    cooking_start: time = time(16, 0)  # where the day's normal cooking window begins (a double batch is cooked inside it)
    session: Any = None  # budget.planning.Session when prices + a budget exist
    _pool: list[Candidate] | None = None

    # -- calendar
    def dinner_at(self, on: date) -> datetime:
        raw = _day_prefs(self.plan_prefs, self.day_prefs, on.isoformat()).get("meal_time")
        t = time.fromisoformat(raw) if isinstance(raw, str) else self.dinner
        return datetime.combine(on, t, tzinfo=self.zone)

    def load_windows(self, dates: list[date]) -> None:
        first, last = min(dates) - timedelta(days=1), max(dates)
        request = AvailabilityRequest(
            start_date=first, timezone_name=self.zone.key, days=(last - first).days + 1,
            cooking_start=MORNING_START, meal_time=max(self.dinner, EVENING_END) if self.plan_prefs.get("never_empty") else self.dinner,
            buffer_minutes=self.buffer,
        )
        for row in agent_tools.get_cooking_availability(self.user_id, request)["availability"]:
            self.windows[row["date"]] = [
                TimeWindow(_dt(w["start"]), _dt(w["end"])) for w in row["available_windows"]
            ]

    def blocks(self, on: date, ignore_owners: set[str] = frozenset()) -> list[TimeWindow]:
        """Time already taken on a local date by the plan's meals and busy-day events (padded by the buffer)."""
        pad = timedelta(minutes=self.buffer)
        found: list[TimeWindow] = []
        for m in self.meals:
            if m["date"] in ignore_owners:
                continue
            spans: list[tuple[str, str]] = []
            if m.get("status") == "proposed" and m.get("start") and m.get("end"):
                spans.append((m["start"], m["end"]))
            for ev in m.get("events") or []:
                spans.append((ev["start"], ev["end"]))
            for start, end in spans:
                if _local_date(start, self.zone) == on:
                    found.append(TimeWindow(_dt(start) - pad, _dt(end) + pad))
        return found

    def free(self, on: date, ignore_owners: set[str] = frozenset()) -> list[TimeWindow]:
        return _subtract(self.windows.get(on.isoformat(), []), self.blocks(on, ignore_owners))

    # -- recipes
    def pool(self) -> list[Candidate]:
        if self._pool is not None:
            return self._pool
        from app.modules.rag.service import merge_excludes, passes_ingredient_filters
        from app.modules.recipes.marks import ratings_for_user, recipe_ref
        from app.modules.recipes.shared_library import SHARED_USER_ID, copied_shared_ids
        from app.modules.recipes.store import get_recipe_store
        from app.modules.settings.store import get_store

        store = get_recipe_store()
        settings = get_store().get(self.user_id)
        allergies = set(settings.allergies or [])
        excludes = merge_excludes(settings.always_exclude_ingredients, list(self.plan_prefs.get("exclude_ingredients") or []))
        include = list(self.plan_prefs.get("include_ingredients") or [])
        ratings = ratings_for_user(self.user_id)
        copies = copied_shared_ids(self.user_id, store)
        own_titles = set()
        limit = self.plan_prefs.get("max_time_minutes")  # hands-on time: a slow cooker may run all day
        out: list[Candidate] = []
        for owner, owner_id in (("me", self.user_id), ("shared", SHARED_USER_ID)):
            for recipe in store.list_for_user(owner_id):
                if owner == "shared" and (recipe.recipe_id in copies or recipe.title.strip().casefold() in own_titles):
                    continue
                if owner == "me":
                    own_titles.add(recipe.title.strip().casefold())
                rating = ratings.get(recipe_ref(owner, recipe.recipe_id))
                if rating == 0:  # "not for me"
                    continue
                if allergies & set(recipe.allergens) or not passes_ingredient_filters(recipe, include, excludes):
                    continue
                if (recipe.dish_type_user or recipe.dish_type) in NON_DINNER_DISH_TYPES:
                    continue
                info = prep_style.effective(recipe)
                if limit and (info.hands_on_minutes or recipe.total_time_minutes or 0) > limit:
                    continue
                out.append(Candidate(recipe, owner, rating, info))
        self._pool = out
        return out

    def plan_recipe_ids(self, ignore: set[str] = frozenset()) -> list[str]:
        ids = []
        for m in self.meals:
            if m["date"] in ignore or not m.get("recipe_id"):
                continue
            if m.get("status") == "proposed" or (m.get("status") == "busy_day" and m.get("plan_mode") not in (None, SKIP, LEFTOVERS)):
                ids.append(m["recipe_id"])
        return ids

    # -- scoring
    def score(self, kind: str, cand: Candidate | None, day: str, extra_cost: float | None) -> float:
        from app.modules.rag.rating_weights import rating_adjustment

        score = BASE_PREFERENCE[kind] + (rating_adjustment(cand.rating) if cand else 0.0)
        if extra_cost is not None and self.session is not None and self.session.weekly:
            score -= BUDGET_WEIGHT * min(1.0, extra_cost / max(self.session.weekly, 1.0))
        same_kind = sum(1 for m in self.meals if m["date"] != day and m.get("plan_mode") == kind)
        return round(score - VARIETY_PENALTY * same_kind, 4)

    def marginal(self, recipe_id: str, ignore: set[str]) -> float | None:
        if self.session is None or not self.session.weekly:
            return None
        try:
            return self.session.marginal(recipe_id, self.plan_recipe_ids(ignore))
        except Exception:  # noqa: BLE001 - prices are a nicety here
            return None


# ---- building options ----------------------------------------------------------------------------------------


def _prep_option(ctx: Context, on: date, cand: Candidate, kind: str) -> dict[str, Any] | None:
    """slow / pressure cooker: a prep window early enough that the recipe is done by dinner."""
    total, hands_on = cand.recipe.total_time_minutes, cand.info.hands_on_minutes
    if not total or not hands_on or total <= hands_on:
        return None
    dinner = ctx.dinner_at(on)
    prep_must_end_by = dinner - timedelta(minutes=total - hands_on)  # unattended time still has to fit before dinner
    slot = choose_cooking_slot(_clip(ctx.free(on, {on.isoformat()}), latest=prep_must_end_by), hands_on)
    if slot is None:
        return None
    name = cand.recipe.title
    return {"kind": kind, "cand": cand, "events": [
        _event("prep", f"Prep {name} ({hands_on} min)", name, cand.recipe.recipe_id, slot, ctx.zone, on, event_type="prep"),
    ]}


def _make_ahead_option(ctx: Context, on: date, cand: Candidate) -> dict[str, Any] | None:
    """Prep the day before; reheat or bake on the day if the recipe still needs cooking."""
    total, hands_on = cand.recipe.total_time_minutes, cand.info.hands_on_minutes
    if not total or not hands_on:
        return None
    before = on - timedelta(days=1)
    prep_windows = _clip(ctx.free(before, {on.isoformat()}), latest=ctx.dinner_at(before))
    prep = choose_cooking_slot(prep_windows, hands_on)
    if prep is None and ctx.plan_prefs.get("never_empty"):  # nothing before dinner: the evening before, after it
        evening = _clip(ctx.free(before, {on.isoformat()}), earliest=ctx.dinner_at(before) + timedelta(hours=1),
                        latest=datetime.combine(before, EVENING_END, tzinfo=ctx.zone))
        prep = choose_cooking_slot(evening, hands_on)
    if prep is None:
        return None
    name = cand.recipe.title
    events = [_event("prep", f"Prep {name} ({hands_on} min)", name, cand.recipe.recipe_id, prep, ctx.zone, on, event_type="prep")]
    unattended = max(total - hands_on, 0)
    if unattended >= FINISH_NEEDED_IF_UNATTENDED_AT_LEAST:  # it needs real cooking: a reheat / bake step is required
        minutes = max(MIN_FINISH_MINUTES, min(unattended, MAX_FINISH_MINUTES))
        dinner = ctx.dinner_at(on)
        finish_windows = _clip(ctx.free(on, {on.isoformat()}), earliest=dinner - timedelta(minutes=FINISH_LOOKBACK_MINUTES), latest=dinner)
        finish = choose_cooking_slot(finish_windows, minutes)
        if finish is None:
            return None
        events.append(_event("finish", f"Reheat or bake {name} ({minutes} min)", name, cand.recipe.recipe_id, finish, ctx.zone, on))
    return {"kind": MAKE_AHEAD, "cand": cand, "events": events}


def _quick_option(ctx: Context, on: date, cand: Candidate) -> dict[str, Any] | None:
    hands_on = cand.info.hands_on_minutes or cand.recipe.total_time_minutes
    if not hands_on or hands_on > prep_style.QUICK_MAX_HANDS_ON:
        return None
    minutes = max(QUICK_MIN_WINDOW_MINUTES, cand.recipe.total_time_minutes or hands_on)
    dinner = ctx.dinner_at(on)
    windows = _clip(ctx.free(on, {on.isoformat()}), earliest=dinner - timedelta(minutes=QUICK_LOOKBACK_MINUTES), latest=dinner)
    slot = choose_cooking_slot(windows, minutes)
    if slot is None:
        return None
    name = cand.recipe.title
    return {"kind": QUICK, "cand": cand, "events": [_event("cook", f"Cook {name}", name, cand.recipe.recipe_id, slot, ctx.zone, on)]}


def _leftovers_option(ctx: Context, on: date) -> dict[str, Any] | None:
    before = on - timedelta(days=1)
    prev = next((m for m in ctx.meals if m["date"] == before.isoformat()), None)
    if not prev or prev.get("status") != "proposed" or prev.get("batch") or not prev.get("recipe_id") or not prev.get("duration_minutes"):
        return None
    recipe = get_recipe(ctx.user_id, prev["recipe_id"])
    if recipe is not None and servings_rules.natural_dinners(recipe.servings, ctx.household, recipe.servings_are_people) >= 2:
        # The recipe already makes enough for two dinners: no doubling, no extra time, no extra cost.
        return {"kind": LEFTOVERS, "prev": prev, "events": [], "earlier": None, "natural": True}
    original = (prev["start"], prev["end"], prev["duration_minutes"])
    # An earlier day's meal may itself be a leftovers source for only one busy day; and a day that is itself busy can't be one.
    minutes = math.ceil(prev["duration_minutes"] * DOUBLE_BATCH_TIME_FACTOR)
    cap = _day_prefs(ctx.plan_prefs, ctx.day_prefs, prev["date"]).get("max_time_minutes")
    if cap is not None and minutes > cap:
        return None
    windows = _clip(ctx.free(before, {prev["date"], on.isoformat()}),
                    earliest=datetime.combine(before, ctx.cooking_start, tzinfo=ctx.zone), latest=ctx.dinner_at(before))
    end = _dt(original[1])
    keep_end = TimeWindow(end - timedelta(minutes=minutes), end)  # prefer to keep the same finish time
    slot = keep_end if any(w.start <= keep_end.start and keep_end.end <= w.end for w in windows) else choose_cooking_slot(windows, minutes)
    if slot is None:
        return None
    name = prev.get("meal_name") or "meal"
    event = _event("cook", f"Cook {name} (double batch)", name, prev["recipe_id"], slot, ctx.zone, before, batch="double")
    return {"kind": LEFTOVERS, "prev": prev, "events": [], "earlier": {
        "date": prev["date"], "duration_minutes": minutes, "start": slot.start.isoformat(), "end": slot.end.isoformat(),
        "events": [event], "original": {"duration_minutes": original[2], "start": original[0], "end": original[1]},
    }}


def _fridge_options(ctx: Context, on: date) -> list[dict[str, Any]]:
    """Leftovers already in the pantry that make a dinner on `on` (enough servings for the household, made by then,
    not past their use-by date), skipping any already given to another day of this plan."""
    claimed = {m.get("pantry_item_id") for m in ctx.meals if m["date"] != on.isoformat() and m.get("pantry_item_id")}
    need = max(ctx.household or 1, 1)
    options = []
    for item in sorted(ctx.fridge, key=lambda i: (i.get("use_by") or "", i["name"].casefold())):
        if item["id"] in claimed or int(item.get("servings") or 0) < need or not item.get("use_by"):
            continue
        if item.get("available_on") and date.fromisoformat(item["available_on"]) > on:
            continue
        days_left = (date.fromisoformat(item["use_by"]) - on).days
        if days_left < 0:
            continue
        urgency = FRIDGE_URGENCY_BONUS if days_left <= FRIDGE_URGENT_DAYS else 0.0
        options.append({"kind": PANTRY_LEFTOVERS, "item": item, "events": [], "recipe_id": None, "meal_name": item["name"],
                        "extra_cost": 0.0, "score": round(BASE_PREFERENCE[PANTRY_LEFTOVERS] + urgency, 4)})
    return options[:MAX_OPTIONS_PER_KIND]


def _is_no_cook(title: str, minutes: int | None) -> bool:
    return bool(minutes and minutes <= NO_COOK_MINUTES and NO_COOK_TITLE.search(title) and not NOT_A_MEAL.search(title))


def no_cook_recipes(user_id: str) -> list[Recipe]:
    """Dinners and lunches that are assembled rather than cooked, own recipes first."""
    ctx = Context(user_id, ZoneInfo("UTC"), [], time(18, 0), 15)
    return [c.recipe for c in ctx.pool() if _is_no_cook(c.recipe.title, c.recipe.total_time_minutes)]


def _no_cook_options(ctx: Context, on: date, used: set[str]) -> list[dict[str, Any]]:
    day = on.isoformat()
    found = []
    for cand in ctx.pool():
        if cand.recipe.recipe_id in used or not _is_no_cook(cand.recipe.title, cand.recipe.total_time_minutes):
            continue
        cost = ctx.marginal(cand.recipe.recipe_id, {day}) if len(found) < PRICED_CANDIDATES_PER_KIND else None
        found.append({"kind": NO_COOK, "events": [], "cand": cand, "recipe_id": cand.recipe.recipe_id, "meal_name": cand.recipe.title,
                      "extra_cost": cost, "score": ctx.score(NO_COOK, cand, day, cost)})
        if len(found) >= PRICED_CANDIDATES_PER_KIND:
            break
    found.sort(key=lambda o: (-o["score"], o["meal_name"].casefold()))
    if not found:
        return [{"kind": NO_COOK, "events": [], "recipe_id": None, "meal_name": GENERIC_NO_COOK, "extra_cost": None, "score": BASE_PREFERENCE[NO_COOK]}]
    return found[:MAX_OPTIONS_PER_KIND]


def options_for(ctx: Context, on: date) -> list[dict[str, Any]]:
    """Every option that fits `on`, best first (skip last). Full options, with events."""
    day = on.isoformat()
    ignore = {day}
    pool = ctx.pool()
    used = set(ctx.plan_recipe_ids(ignore))
    allowed = not ctx.plan_prefs.get("no_leftovers")
    found: list[dict[str, Any]] = _fridge_options(ctx, on) if allowed else []

    leftovers = _leftovers_option(ctx, on) if allowed else None
    if leftovers:
        prev = leftovers["prev"]
        cost = None
        if leftovers.get("natural"):
            cost = 0.0
        elif ctx.session is not None and ctx.session.weekly:
            try:
                cost = ctx.session.double_extra(prev["recipe_id"])
            except Exception:  # noqa: BLE001
                cost = None
        cand = next((c for c in pool if c.recipe.recipe_id == prev["recipe_id"]), None)
        leftovers.update(score=round(ctx.score(LEFTOVERS, cand, day, cost) + (NATURAL_LEFTOVERS_BONUS if leftovers.get("natural") else 0.0), 4),
                         recipe_id=prev["recipe_id"], meal_name=prev.get("meal_name"), extra_cost=cost)
        found.append(leftovers)

    builders = {
        SLOW_COOKER: lambda c: _prep_option(ctx, on, c, SLOW_COOKER),
        PRESSURE_COOKER: lambda c: _prep_option(ctx, on, c, PRESSURE_COOKER),
        MAKE_AHEAD: lambda c: _make_ahead_option(ctx, on, c),
        QUICK: lambda c: _quick_option(ctx, on, c),
    }
    for kind, build in builders.items():
        pre = sorted(
            (c for c in pool if kind in c.info.prep_styles and c.recipe.recipe_id not in used),
            key=lambda c: (-ctx.score(kind, c, day, None), c.recipe.title.casefold()),
        )[:MAX_CANDIDATES_PER_KIND]
        fitted: list[dict[str, Any]] = []
        for index, cand in enumerate(pre):
            option = build(cand)
            if option is None:
                continue
            cost = ctx.marginal(cand.recipe.recipe_id, ignore) if index < PRICED_CANDIDATES_PER_KIND * 2 else None
            option.update(score=ctx.score(kind, cand, day, cost), recipe_id=cand.recipe.recipe_id, meal_name=cand.recipe.title, extra_cost=cost)
            fitted.append(option)
            if len(fitted) >= PRICED_CANDIDATES_PER_KIND:
                break
        fitted.sort(key=lambda o: (-o["score"], o["meal_name"].casefold()))
        found.extend(fitted[:MAX_OPTIONS_PER_KIND])

    if ctx.plan_prefs.get("no_quick"):  # "no time to cook": even a quick meal is cooking
        found = [o for o in found if o["kind"] != QUICK]
    style = BUSY_STYLES.get(ctx.plan_prefs.get("busy_style"), ())
    if ctx.plan_prefs.get("never_empty") and (not found or NO_COOK in style or ctx.plan_prefs.get("no_quick")):
        found.extend(_no_cook_options(ctx, on, used))
    found.sort(key=lambda o: (0 if o["kind"] in style else 1, -o["score"], KINDS.index(o["kind"])))
    found.append({"kind": SKIP, "events": [], "score": BASE_PREFERENCE[SKIP], "recipe_id": None, "meal_name": None, "extra_cost": None})
    for option in found:
        option["id"] = (
            option["kind"] if option["kind"] == SKIP
            else f"{PANTRY_LEFTOVERS}:{option['item']['id']}" if option["kind"] == PANTRY_LEFTOVERS
            else f"{option['kind']}:{option['recipe_id']}"
        )
    return found


def compact(option: dict[str, Any]) -> dict[str, Any]:
    """The small form kept on the plan (and sent with every chat message)."""
    first = next(iter(option["events"]), None)
    earlier = option.get("earlier")
    minutes = None
    if first:
        minutes = int((_dt(first["end"]) - _dt(first["start"])).total_seconds() // 60)
    elif earlier:
        minutes = earlier["duration_minutes"]
    return {
        **({"natural": True, "when_date": option["prev"]["date"]} if option.get("natural") else {}),
        **({"servings": option["item"]["servings"], "use_by": option["item"]["use_by"]} if option.get("item") else {}),
        "id": option["id"], "kind": option["kind"], "recipe_id": option.get("recipe_id"), "meal_name": option.get("meal_name"),
        "minutes": minutes, "start": first["start"] if first else (earlier["start"] if earlier else None),
        **({"when_date": (first or (earlier["events"][0] if earlier else {})).get("date")} if not option.get("natural") else {}),
        **({"finish_start": option["events"][1]["start"]} if len(option["events"]) > 1 else {}),
    }


# ---- applying a choice -------------------------------------------------------------------------------------------

_NORMAL_KEYS = ("start", "end", "duration_minutes", "servings", "source_url", "score", "reason", "available_minutes", "recipe_id", "meal_name",
                "events", "leftovers_of")


def _meal_at(meals: list[dict[str, Any]], on: str) -> dict[str, Any] | None:
    return next((m for m in meals if m["date"] == on), None)


def _revert_leftovers(meals: list[dict[str, Any]], meal: dict[str, Any]) -> None:
    """Undo a leftovers choice: the earlier day's meal goes back to a single batch."""
    if meal.get("plan_mode") != LEFTOVERS:
        return
    earlier = _meal_at(meals, meal.get("leftovers_from")
                       or (date.fromisoformat(meal["date"]) - timedelta(days=1)).isoformat())
    if earlier and earlier.pop("natural_leftovers", None):
        earlier.pop("leftovers_for", None)
    elif earlier and earlier.get("batch") == "double":
        original = earlier.pop("batch_original", None)
        if original:
            earlier.update(original)
        earlier.pop("batch", None)
        earlier.pop("events", None)
        earlier.pop("leftovers_for", None)


def apply(meals: list[dict[str, Any]], on: str, option: dict[str, Any], options: list[dict[str, Any]]) -> dict[str, Any]:
    """Make `option` the day's choice (undoing any previous one) and return the updated meal."""
    meal = _meal_at(meals, on)
    if meal is None:
        raise ValueError("That day isn't in the plan.")
    _revert_leftovers(meals, meal)
    keep = {k: meal[k] for k in ("date", "day") if k in meal}
    for key in list(meal):
        if key not in keep:
            del meal[key]
    meal.update(
        status="busy_day", busy_day=True, plan_mode=option["kind"], busy_selected=option["id"],
        busy_options=[compact(o) for o in options], events=option["events"],
    )
    if option["kind"] == PANTRY_LEFTOVERS:  # eaten from the pantry: no recipe to cook or buy for, nothing on the calendar
        item = option["item"]
        meal.update(meal_name=item["name"], servings=item.get("servings"), pantry_item_id=item["id"], use_by=item.get("use_by"))
    elif option["kind"] != SKIP:
        meal.update(recipe_id=option["recipe_id"], meal_name=option["meal_name"])
        cand = option.get("cand")
        if cand is not None:
            meal.update(servings=cand.recipe.servings, source_url=cand.recipe.source_url,
                        duration_minutes=cand.recipe.total_time_minutes, hands_on_minutes=cand.info.hands_on_minutes)
    if option["kind"] == LEFTOVERS:
        prev = option["prev"]
        earlier = option["earlier"]
        meal["leftovers_of"] = prev["recipe_id"]
        if option.get("natural"):  # nothing changes about the earlier meal: it already makes enough
            prev.update(natural_leftovers=True, leftovers_for=on)
            meal["natural"] = True
        else:
            prev["batch_original"] = earlier["original"]
            prev.update(batch="double", duration_minutes=earlier["duration_minutes"], start=earlier["start"], end=earlier["end"],
                        events=earlier["events"], leftovers_for=on)
    return meal


# ---- plan-level bookkeeping --------------------------------------------------------------------------------------------


def annotate_natural_leftovers(plan: dict[str, Any], user_id: str) -> None:
    """Mark meals whose recipe already makes enough for two or more of the household's dinners."""
    try:
        from app.modules.settings.store import get_store

        from app.modules.budget import planning

        household = planning.plan_servings(plan) or int(get_store().get(user_id).default_servings or 0) or None
        for meal in plan.get("meals") or []:
            if meal.get("status") != "proposed" or not meal.get("recipe_id"):
                continue
            recipe = get_recipe(user_id, meal["recipe_id"])
            dinners = servings_rules.natural_dinners(recipe.servings, household, recipe.servings_are_people) if recipe else 0
            if dinners >= 2:
                meal["makes_dinners"] = dinners
            else:
                meal.pop("makes_dinners", None)
    except Exception:  # noqa: BLE001 - a nicety; never blocks planning
        log.warning("could not annotate natural leftovers", exc_info=True)


def annotate_leftover_offers(plan: dict[str, Any], user_id: str) -> None:
    """For pantry leftovers that would otherwise go to waste: offer to use one on the day before its use-by date
    (a one-click line on the plan card). Never replaces a planned meal by itself, and not offered when a busy
    day already has the leftover as an option (busy days come first)."""
    try:
        meals = plan.get("meals") or []
        if not meals or plan.get("no_leftovers"):
            plan.pop("leftover_offers", None)
            return
        household = _plan_household(user_id, plan)
        first, last = (date.fromisoformat(d) for d in (min(m["date"] for m in meals), max(m["date"] for m in meals)))
        taken = {m.get("pantry_item_id") for m in meals if m.get("pantry_item_id")}
        on_busy_day = {o["id"].split(":", 1)[1] for m in meals if m.get("status") == "busy_day" for o in m.get("busy_options") or [] if o.get("kind") == PANTRY_LEFTOVERS}
        offers: list[dict[str, Any]] = []
        for item in sorted(_fridge(user_id), key=lambda i: (i.get("use_by") or "", i["name"].casefold())):
            if item["id"] in taken or item["id"] in on_busy_day or int(item.get("servings") or 0) < max(household or 1, 1) or not item.get("use_by"):
                continue
            use_by = date.fromisoformat(item["use_by"])
            if not first <= use_by <= last + timedelta(days=1):
                continue
            target = max(first, min(use_by - timedelta(days=1), last))
            meal = _meal_at(meals, target.isoformat())
            if item.get("available_on") and date.fromisoformat(item["available_on"]) > target:
                continue
            if not meal or meal.get("status") != "proposed" or meal.get("leftovers_for") or any(o["date"] == target.isoformat() for o in offers):
                continue
            offers.append({"item_id": item["id"], "name": item["name"], "servings": item.get("servings"), "use_by": item["use_by"], "date": target.isoformat()})
        if offers:
            plan["leftover_offers"] = offers[:MAX_LEFTOVER_OFFERS]
        else:
            plan.pop("leftover_offers", None)
    except Exception:  # noqa: BLE001 - an offer is a nicety
        log.warning("could not work out leftover offers", exc_info=True)


def finalize(plan: dict[str, Any], user_id: str | None = None) -> dict[str, Any]:
    """Keep the plan consistent after any edit: drop leftovers choices whose earlier meal changed,
    and refresh the counts and the "needs approval" flag."""
    meals = plan.get("meals") or []
    if user_id:
        annotate_natural_leftovers(plan, user_id)
    for meal in meals:
        if meal.get("status") != "busy_day" or meal.get("plan_mode") != LEFTOVERS:
            continue
        # The planner agent's leftovers name their cooked day (up to 3 days before); the old ones are the day before.
        earlier = _meal_at(meals, meal.get("leftovers_from")
                           or (date.fromisoformat(meal["date"]) - timedelta(days=1)).isoformat())
        ok = bool(earlier and earlier.get("status") == "proposed" and earlier.get("recipe_id") == meal.get("leftovers_of")
                  and (earlier.get("batch") == "double" or earlier.get("natural_leftovers")))
        if not ok:  # the meal being doubled was removed or replaced
            for key in ("recipe_id", "meal_name", "leftovers_of", "duration_minutes", "servings", "source_url", "hands_on_minutes", "natural"):
                meal.pop(key, None)
            meal.update(plan_mode=SKIP, busy_selected=SKIP, events=[],
                        busy_note="Leftovers were removed because the meal before it changed.")
    approvable = [m for m in meals if m.get("status") == "busy_day" and m.get("events")]
    count = sum(1 for m in meals if m.get("status") == "busy_day")
    if count or "busy_days" in plan:  # plans with no busy days are left exactly as they were
        plan["busy_days"] = count
        plan["requires_confirmation"] = bool(plan.get("planned_meals") or approvable)
    if user_id:
        annotate_leftover_offers(plan, user_id)
    if plan.get("lunches"):
        from app.modules.calendar import lunches

        lunches.reconcile(plan)
    return plan


def cost_meals(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """The plan's meals as the budget code sees them: normal meals (with their double batches) and
    the busy-day choices that cook something. Leftovers cost nothing extra: the double batch covers them."""
    out = []
    for m in plan.get("meals", []):
        if m.get("status") == "proposed":
            out.append(m)
        elif m.get("status") == "busy_day" and m.get("plan_mode") == LEFTOVERS and m.get("recipe_id"):
            out.append({**m, "leftovers_of": m.get("leftovers_of") or m["recipe_id"]})
        elif m.get("status") == "busy_day" and m.get("plan_mode") not in (None, SKIP) and m.get("recipe_id"):
            out.append(m)
    for lunch in plan.get("lunches") or []:
        if lunch.get("recipe_id"):
            out.append({"date": lunch["date"], "recipe_id": lunch["recipe_id"], "meal_name": lunch["meal_name"],
                        **({"leftovers_of": lunch["leftovers_of"]} if lunch.get("leftovers_of") else {})})
    return out


# ---- entry points ----------------------------------------------------------------------------------------------------------


def _session(user_id: str):
    try:
        from app.modules.budget import planning

        session, _ = planning.open_session(user_id)
        return session if session is not None and session.weekly else None
    except Exception:  # noqa: BLE001
        return None


def _fridge(user_id: str) -> list[dict[str, Any]]:
    from app.modules import pantry

    return [i for i in pantry.list_items(user_id, include_leftovers=True) if pantry.is_leftover(i)]


def _household(user_id: str) -> int | None:
    from app.modules.settings.store import get_store

    return int(get_store().get(user_id).default_servings or 0) or None


def _plan_household(user_id: str, plan: dict[str, Any]) -> int | None:
    from app.modules.budget import planning

    return planning.plan_servings(plan) or _household(user_id)


def add_busy_day_options(user_id: str, request: AvailabilityRequest, proposals: list[dict[str, Any]], *,
                         prefs: dict[str, Any] | None = None, household: int | None = None) -> list[dict[str, Any]]:
    """Called when a plan is drafted: days with no meal that fits become busy days with options.
    Never raises; a failure leaves the plan exactly as it was."""
    targets = [p for p in proposals if p.get("status") in ("unavailable", "no_matching_recipe")]
    if not targets:
        return proposals
    try:
        work = deepcopy(proposals)
        ctx = Context(user_id, ZoneInfo(request.timezone_name), work, request.meal_time, request.buffer_minutes,
                      plan_prefs=dict(prefs or {}), cooking_start=request.cooking_start, session=_session(user_id),
                      household=household or _household(user_id), fridge=_fridge(user_id))
        ctx.load_windows([date.fromisoformat(p["date"]) for p in work])
        changed = False
        for p in sorted((m for m in work if m.get("status") in ("unavailable", "no_matching_recipe")), key=lambda m: m["date"]):
            options = options_for(ctx, date.fromisoformat(p["date"]))
            real = [o for o in options if o["kind"] != SKIP]
            if real:
                apply(work, p["date"], real[0], options)
                changed = True
        return work if changed else proposals
    except Exception:  # noqa: BLE001 - busy-day options are an extra; planning must still work
        log.warning("busy-day options failed; leaving the plan as drafted", exc_info=True)
        return proposals


# ---- chat intents -----------------------------------------------------------------------------------------------------------

_INTENTS: list[tuple[str, re.Pattern[str]]] = [
    # "use leftovers on Tuesday" / "use the leftover soup on Friday" / "leftovers night on Friday": what's already in the pantry.
    # (Checked first: "leftovers for Wednesday" without "use" is the double-batch kind below.)
    (PANTRY_LEFTOVERS, re.compile(
        r"\buse\s+(?:my\s+|the\s+|our\s+)?(?:\w+\s+){0,3}?leftovers?(?:\s+\w+){0,2}?\s+(?:for|on)\s+" + _DAY + r"\b"
        r"|\bleftovers?\s+night\s+(?:for|on)\s+" + _DAY + r"\b", re.I)),
    (LEFTOVERS, re.compile(
        r"\b(?:make|have|plan|use|do)\s+(?:the\s+)?" + _DAY + r"(?:'s)?\s+(?:dinner\s+|meal\s+)?(?:be\s+)?leftovers\b"
        r"|\bleftovers\s+(?:for|on)\s+" + _DAY + r"\b|\b" + _DAY + r"\s+(?:dinner\s+)?(?:should be|can be|will be)\s+leftovers\b", re.I)),
    (SLOW_COOKER, re.compile(r"\b(?:slow[- ]cooker|crock[- ]?pot)(?:\s+(?:meal|recipe|dinner))?\s+(?:for|on)\s+" + _DAY + r"\b|\buse (?:the |a )?(?:slow[- ]cooker|crock[- ]?pot) (?:for|on) " + _DAY + r"\b", re.I)),
    (PRESSURE_COOKER, re.compile(r"\b(?:instant[- ]?pot|pressure[- ]cooker)(?:\s+(?:meal|recipe|dinner))?\s+(?:for|on)\s+" + _DAY + r"\b|\buse (?:the |an? )?(?:instant[- ]?pot|pressure cooker) (?:for|on) " + _DAY + r"\b", re.I)),
    (MAKE_AHEAD, re.compile(r"\bmake[- ]ahead(?:\s+(?:meal|recipe|dinner))?\s+(?:for|on)\s+" + _DAY + r"\b|\bmake\s+" + _DAY + r"(?:'s)?\s+(?:dinner\s+)?(?:ahead|in advance)\b", re.I)),
    (NO_COOK, re.compile(r"\bno[- ]cook(?:ing)?(?:\s+(?:meal|dinner|night))?\s+(?:for|on)\s+" + _DAY + r"\b", re.I)),
    (QUICK, re.compile(r"\bquick\s+(?:meal|dinner|recipe)\s+(?:for|on)\s+" + _DAY + r"\b|\bsomething quick\s+(?:for|on)\s+" + _DAY + r"\b", re.I)),
    (SKIP, re.compile(r"\b(?:skip|remove|cancel)\s+(?:the\s+)?" + _DAY + r"(?:'s)?(?:\s+(?:meal|dinner))?\b|\bno\s+(?:meal|dinner)\s+(?:for|on)\s+" + _DAY + r"\b|\b(?:eating|dining)\s+out\s+(?:on\s+)?" + _DAY + r"\b", re.I)),
]


@dataclass
class BusyEdit:
    message: str
    plan: dict[str, Any] | None


def parse(message: str) -> tuple[str, str] | None:
    """(kind, weekday) for the busy-day chat intents, else None."""
    text = message.strip().rstrip(".!?").replace("’", "'")
    for kind, pattern in _INTENTS:
        found = pattern.search(text)
        if found:
            day = next((g for g in found.groups() if g), None)
            if day:
                return kind, day.capitalize()
    return None


def _build_context(user_id: str, plan: dict[str, Any], timezone_name: str) -> Context:
    prefs = {**(plan.get("planning_preferences") or {}), **(plan.get("busy_preferences") or {}),
             **({"no_leftovers": True} if plan.get("no_leftovers") else {})}
    raw = prefs.get("meal_time")
    dinner = time.fromisoformat(raw) if isinstance(raw, str) else time(18, 0)
    start = prefs.get("cooking_start")
    ctx = Context(user_id, ZoneInfo(timezone_name), plan["meals"], dinner, int(plan.get("buffer_minutes", 15)),
                  plan_prefs=prefs, day_prefs=plan.get("day_preferences") or {},
                  cooking_start=time.fromisoformat(start) if isinstance(start, str) else time(16, 0), session=_session(user_id),
                  household=_plan_household(user_id, plan), fridge=_fridge(user_id))
    ctx.load_windows([date.fromisoformat(m["date"]) for m in plan["meals"]])
    return ctx


def handle(user_id: str, message: str, timezone_name: str, plan: dict[str, Any] | None) -> BusyEdit | None:
    """"make Tuesday leftovers", "slow cooker for Friday", "skip Wednesday", ... on an existing draft."""
    parsed = parse(message)
    if parsed is None or not plan:
        return None
    kind, day_name = parsed
    meals = plan.get("meals") or []
    matches = [m for m in meals if _weekday(m["date"]).casefold() == day_name.casefold()]
    if len(matches) != 1:
        return BusyEdit(f"I can't tell which {day_name} you mean in this plan. Your plan is unchanged.", plan)
    target = matches[0]
    if kind == SKIP and target.get("status") != "busy_day":
        return None  # "skip Friday" on a normal day is the existing remove-a-meal edit
    if target.get("status") == "already_scheduled":
        return BusyEdit(f"{day_name} already has a scheduled Thyme meal. Change it in Google Calendar first. Your plan is unchanged.", plan)

    working = deepcopy(plan)
    try:
        ctx = _build_context(user_id, working, timezone_name)
        on = date.fromisoformat(target["date"])
        # Undo this night's current leftovers first: otherwise the night before still looks doubled and
        # "Leftovers" drops out of the choices, so there's no way back to it.
        _revert_leftovers(working["meals"], _meal_at(working["meals"], target["date"]))
        options = options_for(ctx, on)
    except Exception:  # noqa: BLE001 - e.g. calendar not reachable
        log.warning("busy-day intent failed", exc_info=True)
        return BusyEdit("I couldn't check your calendar just now, so nothing was changed. Try again in a moment.", plan)
    chosen = [o for o in options if o["kind"] == kind]
    if not chosen and kind == PANTRY_LEFTOVERS:
        return BusyEdit(f"You don't have leftovers in your pantry with enough servings for {ctx.household or 'your'} people that will still be good on {day_name}. Your plan is unchanged.", plan)
    if not chosen:
        return BusyEdit(f"I couldn't find a {KIND_LABELS[kind].lower()} option that fits {day_name}. Your plan is unchanged.", plan)
    current = next((m for m in working["meals"] if m["date"] == target["date"]), {}).get("busy_selected")
    # The plan card's buttons name the recipe: "make-ahead for Thursday (Zuppa Toscana)".
    named = next((o for o in chosen if o.get("meal_name") and f"({o['meal_name']})" in message), None)
    pick = named or chosen[0]
    if named is None and current in [o["id"] for o in chosen] and len(chosen) > 1:  # asking again for the same kind: show the next recipe
        pick = chosen[([o["id"] for o in chosen].index(current) + 1) % len(chosen)]
    apply(working["meals"], target["date"], pick, options)
    finalize(working, user_id)
    return BusyEdit(_describe(day_name, pick, ctx), working)


def _describe(day: str, option: dict[str, Any], ctx: Context) -> str:
    def clock(value: str) -> str:
        return _dt(value).astimezone(ctx.zone).strftime("%I:%M %p").lstrip("0")

    kind, name = option["kind"], option.get("meal_name")
    if kind == SKIP:
        return f"Okay, no meal planned for {day}. Nothing has been scheduled."
    if kind == PANTRY_LEFTOVERS:
        item = option["item"]
        return (f"{day} is a leftovers night: {item['name']} ({item.get('servings')} servings, use by {item['use_by']}). "
                f"No cooking and no groceries. Nothing has been scheduled.")
    if kind == LEFTOVERS and option.get("natural"):
        return f"{day} will be leftovers of {name}: the day before already makes enough for two dinners, so there's no extra cooking. Nothing has been scheduled."
    if kind == LEFTOVERS:
        e = option["earlier"]
        return (f"{day} will be leftovers: I'll make a double batch of {name} on the day before "
                f"({clock(e['start'])}–{clock(e['end'])}). Nothing has been scheduled.")
    if kind == NO_COOK:
        return f"{day}: {name}, with no cooking. Nothing has been scheduled."
    first = option["events"][0]
    when = f"{clock(first['start'])}–{clock(first['end'])}"
    if kind in (SLOW_COOKER, PRESSURE_COOKER):
        return f"{day}: {name} in the {KIND_LABELS[kind].lower()}. Prep takes about {int((_dt(first['end']) - _dt(first['start'])).total_seconds() // 60)} minutes ({when}) and it will be ready by dinner. Nothing has been scheduled."
    if kind == MAKE_AHEAD:
        extra = f" Then reheat or bake it on {day} ({clock(option['events'][1]['start'])})." if len(option["events"]) > 1 else ""
        return f"{day}: make {name} ahead, prepping the day before ({when}).{extra} Nothing has been scheduled."
    return f"{day}: a quick meal, {name} ({when}). Nothing has been scheduled."
