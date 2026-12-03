"""Planning info for a recipe: how much of its time is hands-on, and how it can be prepared.

Busy days (calendar/busy_days.py) need to know whether a recipe can cook while you're out
(slow cooker / pressure cooker), be made ahead, be a quick assemble, or be doubled up, and how
many minutes of it actually need you. Recipes don't record that, so it is derived here,
deterministically, from the title, tags, times and instructions. The AI metadata call may also
suggest styles and hands-on minutes; those are validated against the allowed values and merged
with the rules below (the rules always fill gaps). All keywords and numbers live in this file.

  prep_styles:  any of slow_cooker, pressure_cooker, make_ahead, quick, freezer
  hands_on_minutes: minutes of the recipe that need you (the rest happens unattended)

Both are optional on a recipe: None means "not stored, derive when needed"; a stored value
(including [] for "none apply") is what the user or the importer settled on and always wins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from app.modules.recipes.schemas import Recipe

SLOW_COOKER = "slow_cooker"
PRESSURE_COOKER = "pressure_cooker"
MAKE_AHEAD = "make_ahead"
QUICK = "quick"
FREEZER = "freezer"
PREP_STYLES = (SLOW_COOKER, PRESSURE_COOKER, MAKE_AHEAD, QUICK, FREEZER)  # canonical order

STYLE_LABELS = {
    SLOW_COOKER: "Slow cooker",
    PRESSURE_COOKER: "Pressure cooker",
    MAKE_AHEAD: "Make ahead",
    QUICK: "Quick",
    FREEZER: "Freezer-friendly",
}

# ---- the rules ------------------------------------------------------------------------------
# Keywords are matched against the title, tags and instructions, lower-cased.
STYLE_PATTERNS: dict[str, re.Pattern[str]] = {
    SLOW_COOKER: re.compile(
        r"slow[- ]?cook(?:er|ed|ing)|crock[- ]?pot|crock pot"
        r"|\bon (?:low|high) (?:heat )?for (?:about |up to |at least )?\d+(?:\s*(?:-|–|to)\s*\d+)?\s*(?:hours?|hrs?)"
        r"|\bcook (?:on )?(?:low|high) (?:for )?\d+(?:\s*(?:-|–|to)\s*\d+)?\s*(?:hours?|hrs?)",
    ),
    PRESSURE_COOKER: re.compile(r"instant[- ]?pot|pressure[- ]?cook(?:er|ed|ing)?|multi[- ]?cooker"),
    MAKE_AHEAD: re.compile(
        r"make[- ]ahead|refrigerate overnight|chill overnight|(?:chill|refrigerate|marinate|rest)[^.]{0,40}overnight"
        r"|overnight in the (?:fridge|refrigerator)|night before|day before"
        r"|(?:up to|for) \d+ days? (?:ahead|in advance)|(?:made|prepared|assembled) (?:ahead|in advance)"
        r"|prepare (?:ahead|in advance)"
    ),
    FREEZER: re.compile(r"\bfreezer\b|\bfreeze\b(?!-dried)|freezes well|freezer[- ]friendly"),
}
# Dishes that hold up (and usually improve) when made ahead, by title / tag / dish type.
MAKE_AHEAD_DISH_WORDS = re.compile(r"casserole|\bsoups?\b|\bchilis?\b|\bstews?\b|lasagn|\bbake\b")
MAKE_AHEAD_DISH_TYPES = {"soup"}
# "Little or no cooking": assembling, tossing, no-cook, microwave.
NO_COOK_PATTERN = re.compile(r"\bassembl\w*|\btoss\b|\btossed\b|no[- ]cook|no cooking|\bmicrowave\b|stir together|mix together|\bwraps?\b|\bsalad\b|sandwich")

QUICK_MAX_HANDS_ON = 15  # "quick" means at most this many minutes of your time...
QUICK_MAX_UNATTENDED = 5  # ...and at most this long cooking by itself
# When a recipe has no prep time to go on, these are the hands-on minutes assumed for its style.
DEFAULT_HANDS_ON = {SLOW_COOKER: 20, PRESSURE_COOKER: 25, MAKE_AHEAD: 30}
MAX_HANDS_ON_MINUTES = 24 * 60


@dataclass(frozen=True)
class PrepInfo:
    prep_styles: list[str]
    hands_on_minutes: int | None
    firm: bool = False  # hands_on came from the recipe's own prep time, not a style default


def clean_styles(value: object) -> list[str]:
    """Only allowed style names, de-duplicated, in canonical order. Anything else is dropped."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    wanted = {re.sub(r"[\s-]+", "_", str(v).strip().lower()) for v in value}
    return [s for s in PREP_STYLES if s in wanted]


def clean_minutes(value: object) -> int | None:
    """A whole number of minutes between 1 and a day, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    minutes = int(round(value))
    return minutes if 1 <= minutes <= MAX_HANDS_ON_MINUTES else None


def derive(
    *,
    title: str = "",
    tags: Iterable[str] = (),
    dish_type: str | None = None,
    text: str = "",
    prep_minutes: int | None = None,
    cook_minutes: int | None = None,
    total_minutes: int | None = None,
) -> PrepInfo:
    """Styles and hands-on minutes from what a recipe says about itself (no AI)."""
    tag_text = " ".join(str(t) for t in tags)
    haystack = f"{title}\n{tag_text}\n{text}".lower()
    found = {style for style, pattern in STYLE_PATTERNS.items() if pattern.search(haystack)}
    labels = f"{title} {tag_text}".lower()
    if MAKE_AHEAD_DISH_WORDS.search(labels) or (dish_type or "") in MAKE_AHEAD_DISH_TYPES:
        found.add(MAKE_AHEAD)
    if SLOW_COOKER in found and PRESSURE_COOKER in found:
        found.discard(PRESSURE_COOKER)  # "slow cooker or Instant Pot" recipes: treat as slow cooker

    # "Quick": at most QUICK_MAX_HANDS_ON minutes of your time and little or no cooking by itself.
    your_time = prep_minutes or total_minutes
    unattended = (total_minutes - your_time) if (total_minutes and your_time) else None
    little_cooking = bool(NO_COOK_PATTERN.search(haystack)) or (unattended is not None and unattended <= QUICK_MAX_UNATTENDED)
    if not found & {SLOW_COOKER, PRESSURE_COOKER} and little_cooking and your_time and your_time <= QUICK_MAX_HANDS_ON:
        found.add(QUICK)
    hands_on, firm = _hands_on(found, prep_minutes, total_minutes)
    return PrepInfo([s for s in PREP_STYLES if s in found], hands_on, firm)


def _hands_on(styles: set[str], prep_minutes: int | None, total_minutes: int | None) -> tuple[int | None, bool]:
    """The recipe's own prep time when it has one; else the style's default; else None (nothing special)."""
    if not styles:
        return None, False
    cap = total_minutes if total_minutes else MAX_HANDS_ON_MINUTES
    if prep_minutes:
        return max(1, min(prep_minutes, cap)), True
    for style in (SLOW_COOKER, PRESSURE_COOKER, MAKE_AHEAD):
        if style in styles:
            return max(1, min(DEFAULT_HANDS_ON[style], cap)), False
    if QUICK in styles:
        return max(1, min(total_minutes or QUICK_MAX_HANDS_ON, QUICK_MAX_HANDS_ON)), False
    return (max(1, min(total_minutes, cap)) if total_minutes else None), False


def merge_ai(derived: PrepInfo, ai_styles: object, ai_hands_on: object, total_minutes: int | None) -> PrepInfo:
    """Rules + the AI's suggestion. The AI can add styles; "quick" only stands if the hands-on time
    allows it. Hands-on: the recipe's own prep time, else a sensible AI answer, else the style default."""
    styles = set(derived.prep_styles) | set(clean_styles(ai_styles))
    ai_minutes = clean_minutes(ai_hands_on)
    if ai_minutes and total_minutes:
        ai_minutes = min(ai_minutes, total_minutes)
    hands_on = derived.hands_on_minutes
    if not derived.firm and ai_minutes:
        hands_on = ai_minutes
    if styles and hands_on is None:
        hands_on, _ = _hands_on(styles, None, total_minutes)
    if QUICK in styles and (hands_on is None or hands_on > QUICK_MAX_HANDS_ON or styles & {SLOW_COOKER, PRESSURE_COOKER}):
        styles.discard(QUICK)
    return PrepInfo([s for s in PREP_STYLES if s in styles], hands_on if styles else None, derived.firm)


def effective(recipe: "Recipe") -> PrepInfo:
    """What the planner should use for this recipe: stored values when there are any, else derived."""
    if recipe.prep_styles is not None:
        styles = clean_styles(recipe.prep_styles)
        hands_on = recipe.hands_on_minutes
        if styles and not hands_on:
            hands_on, _ = _hands_on(set(styles), None, recipe.total_time_minutes)
        return PrepInfo(styles, hands_on if styles else recipe.hands_on_minutes)
    info = derive(
        title=recipe.title, tags=recipe.tags, dish_type=recipe.dish_type_user or recipe.dish_type,
        text="\n".join(recipe.steps) or recipe.raw_text, total_minutes=recipe.total_time_minutes,
    )
    if recipe.hands_on_minutes and info.prep_styles:
        return PrepInfo(info.prep_styles, recipe.hands_on_minutes, True)
    return info
