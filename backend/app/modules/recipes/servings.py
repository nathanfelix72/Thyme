"""What a recipe's serving count means, and how a household's size scales it.

A recipe's `servings` is only useful for scaling when it counts PEOPLE. Many catalog recipes only give a
yield like "24 cookies" or "1 (9-inch) pie crust": the leading number is stored as `servings`, but
scaling "24 squares" to a household of 4 would be nonsense. `yield_text` keeps the wording so we can tell.
"""

from __future__ import annotations

import math
import re

PEOPLE_WORDS = re.compile(r"serv|people|person|portion|adult|dinner|meal|eater|guest|family", re.I)
MAX_YIELD_CHARS = 120

SCALE_PACKAGES_FROM = 1.5  # at this scale factor (or more) bulk ingredients buy ceil(factor) packages
NATURAL_LEFTOVERS_RATIO = 2  # a recipe that serves this many times the household makes leftovers by itself


def yield_is_people(yield_text: str | None) -> bool:
    """No wording, a bare number or range, or words about servings/people = the number counts people.
    Anything else ("24 cookies", "2 loaves", "1 (9-inch) pie crust") counts things, not eaters."""
    text = (yield_text or "").strip()
    if not text or re.fullmatch(r"[\d\s\-–/.]+", text):
        return True
    return bool(PEOPLE_WORDS.search(text))


def csv_yield_text(raw: str | None) -> str | None:
    """The catalog's yield column is "<number>; <original text>" ("24; 24 squares"): the original text."""
    text = (raw or "").strip()
    if ";" in text:
        text = text.split(";", 1)[1].strip()
    return text[:MAX_YIELD_CHARS] or None


def scale_factor(household: int | None, servings: int | None, people: bool = True) -> float:
    """household / recipe servings; 1.0 when either is unknown or the recipe's number isn't people."""
    if not household or not servings or not people:
        return 1.0
    return household / servings


def packages_for(factor: float, bulk: bool) -> int:
    """Packages to buy of an ingredient: bulk ingredients buy ceil(factor) once the factor reaches 1.5;
    everything else (and any smaller factor) stays at one package."""
    if not bulk or factor < SCALE_PACKAGES_FROM:
        return 1
    return math.ceil(round(factor, 6))


def natural_dinners(servings: int | None, household: int | None, people: bool = True) -> int:
    """How many dinners for the household one batch covers, when that's at least 2 (else 0)."""
    if not servings or not household or not people:
        return 0
    return servings // household if servings >= NATURAL_LEFTOVERS_RATIO * household else 0
