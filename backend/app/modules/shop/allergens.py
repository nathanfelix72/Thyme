"""Which of a person's allergens a product's name points to.

Kroger gives us names, not ingredient labels, so this can warn but can never
show that a product is safe. When unsure it flags, except that a product named
"{x} free" is believed: it is not flagged for that allergen, only for others.
"""

from __future__ import annotations

import re

from app.modules.recipes.allergen_rules import (
    _KEYWORD_ALLERGENS,
    COMMON_ALLERGENS,
    find_allergens,
)
from app.modules.shop.catalog import _contains, _words

_LABELS = {a["id"]: a["label"] for a in COMMON_ALLERGENS}

# What find_allergens misses on store shelves. Whole words, plurals folded.
_ALSO = {
    "dairy": (
        "dairy", "half and half", "half half", "alfredo", "pesto", "custard", "kefir",
        "paneer", "curd", "lactose", "caramel", "gelato", "ranch", "pizza", "lasagna",
        "ravioli", "tortellini", "tzatziki", "caesar", "milkshake", "chocolate",
        "nutella", "asiago", "manchego", "havarti", "burrata", "romano", "colby",
        "monterey jack", "pepper jack", "swiss", "muenster", "camembert",
        "cake", "brownie", "pudding",
    ),
    "egg": (
        "aioli", "custard", "challah", "brioche", "ranch", "caesar", "tartar sauce",
        "hollandaise", "cake", "brownie", "cookie", "muffin", "waffle", "pancake",
        "ravioli", "tortellini", "quiche", "frittata", "ramen", "pudding",
    ),
    "fish": (
        "fish", "seafood", "anchovy", "caesar", "worcestershire", "surimi", "caviar",
        "roe", "bass", "flounder", "sole fillet", "pollock", "haddock", "perch",
        "grouper", "walleye", "bonito", "dashi", "lox", "imitation crab", "cioppino",
    ),
    "shellfish": (
        "shellfish", "seafood", "calamari", "squid", "octopus", "langostino",
        "crayfish", "krill", "escargot", "abalone", "cockle", "conch", "cioppino",
        "gumbo", "potsticker",
    ),
    "tree_nut": (
        "nut", "pesto", "marzipan", "praline", "nutella", "gianduja", "trail mix",
        "chestnut", "pignoli", "frangipane", "amaretti", "amaretto", "nougat",
        "baklava", "granola",
    ),
    "peanut": ("nut", "trail mix", "satay", "groundnut", "goober", "pad thai", "granola"),
    "wheat": (
        "wheat", "gluten", "panko", "seitan", "crouton", "cake", "cookie", "brownie",
        "biscuit", "muffin", "bagel", "croissant", "waffle", "pancake", "pizza",
        "ramen", "udon", "lasagna", "ravioli", "tortilla", "roll", "stuffing", "pie",
        "bulgur", "spelt", "kamut", "durum", "malt", "rye", "naan", "brioche",
        "challah", "ciabatta", "sourdough", "toast", "wrap", "dumpling", "potsticker",
        "wonton", "doughnut", "donut", "soy sauce", "shoyu", "teriyaki", "hoisin",
        "ponzu", "soyaki", "roux", "granola", "cereal", "ziti", "rotini", "farfalle",
        "fusilli", "pappardelle", "tagliatelle", "breaded",
    ),
    "soy": (
        "teriyaki", "hoisin", "shoyu", "soyaki", "ponzu", "natto", "tvp",
        "textured vegetable protein", "worcestershire", "lecithin", "bean curd",
    ),
    "sesame": ("hummus", "halva", "halvah", "benne", "everything bagel", "zaatar"),
}  # fmt: skip
_ALSO_WORDS = {
    allergen: [_words(phrase) for phrase in phrases]
    for allergen, phrases in _ALSO.items()
}

# find_allergens matches word beginnings, so these would be false alarms. Applied
# to folded words, and only where no real allergen is being hidden.
_HARMLESS = re.compile(
    r"\b(?:eggplant|butternut|butterhead|butter lettuce|butter bean|water chestnut"
    r"|bunch(?:e|es)?|bunched|creamy(?= (?:peanut|almond|cashew) butter)"
    r"|(?<=almond )butter|(?<=cashew )butter)\b"
)


# "{x} free" claims about a whole allergen. "Lactose free" is deliberately not
# here: lactose free milk is still milk, and dangerous to someone allergic to it.
_CLAIMS = {
    "dairy": {"dairy"},
    "milk": {"dairy"},
    "egg": {"egg"},
    "fish": {"fish"},
    "shellfish": {"shellfish"},
    "seafood": {"fish", "shellfish"},
    "tree nut": {"tree_nut"},
    "peanut": {"peanut"},
    "nut": {"tree_nut", "peanut"},
    "gluten": {"wheat"},
    "wheat": {"wheat"},
    "soy": {"soy"},
    "sesame": {"sesame"},
}
# "Eggs free range" is not egg free, and "not dairy free" is the opposite claim.
_NEGATED = "".join(
    f"(?<!{word} )" for word in ("not", "non", "isnt", "never", "nearly", "almost")
)
_FREE = r"free\b(?! (?:range|run|roam|roaming|friendly|option))"
_TERM = "|".join(sorted(_CLAIMS, key=len, reverse=True))
# Only these may come earlier in a list: "fish & gluten free chips" contains fish.
_LISTED = "gluten|wheat|dairy|egg|tree nut|peanut|nut|soy"
_CLAIM_RE = re.compile(
    rf"{_NEGATED}\b(?P<list>(?:(?:{_LISTED})s?(?:, ?| ?[&/+] ?| and |, and |, ?& ?))*)"
    rf"(?P<last>{_TERM})s? {_FREE}"
)
_LISTED_RE = re.compile(rf"\b(?:{_LISTED})")
_JOINED_RE = re.compile(r"[&/+]|\band\b")
# "Almond free" is a claim about one food, not about every tree nut.
_FOOD_RE = re.compile(
    rf"{_NEGATED}\b(?:"
    + "|".join(
        sorted(
            {
                re.escape(" ".join(words))
                for phrases in _ALSO_WORDS.values()
                for words in phrases
                if words != ["lactose"]
            }
            | {re.escape(word) for word in _KEYWORD_ALLERGENS},
            key=len,
            reverse=True,
        )
    )
    + rf")s? {_FREE}"
)
# Not a claim about the whole product: "butter or dairy free butter".
_UNCLEAR_RE = re.compile(r"\b(?:or|if|may contain)\b")
# One "Wheat / gluten" allergy covers these, so "wheat free rye" is still flagged.
_GLUTEN_GRAINS = re.compile(
    r"\b(?:wheat(?!\w)|barley|rye|malt|spelt|kamut|farro|semolina|durum"
    r"|bulgur|seitan|triticale)\b"
)


def _plain(text: str) -> str:
    """Lowercase, with the punctuation that separates a list of claims kept."""
    text = re.sub(r"['’]", "", text.lower())
    return " ".join(re.sub(r"[^\w,&/+]+|_", " ", text).split())


def _claims(text: str) -> tuple[set[str], str]:
    """(allergens the text says it is free of, the text without those claims)."""
    plain = _plain(text)
    if _UNCLEAR_RE.search(plain):
        return set(), plain
    free: set[str] = set()

    def note(match: re.Match[str]) -> str:
        free.update(_CLAIMS[match["last"]])
        listed = match["list"]
        # Commas alone are not a list: "Peanut, Gluten Free" contains peanut.
        if not listed or not _JOINED_RE.search(listed):
            return f"{listed} "
        for term in _LISTED_RE.findall(listed):
            free.update(_CLAIMS[term])
        return " "

    rest = _FOOD_RE.sub(" ", _CLAIM_RE.sub(note, plain))
    if "wheat" in free and _GLUTEN_GRAINS.search(rest):
        free.discard("wheat")
    return free, rest


def claimed_free(text: str) -> set[str]:
    return _claims(text)[0]


def allergens_in(text: str) -> set[str]:
    free, rest = _claims(text)
    words = _words(rest)
    folded = _HARMLESS.sub(" ", " ".join(words))
    # Masking "creamy " must not join words, so the pieces are split again.
    kept = folded.split()
    found = find_allergens(folded)
    for allergen, phrases in _ALSO_WORDS.items():
        if any(_contains(kept, phrase) for phrase in phrases):
            found.add(allergen)
    return found - free


def allergen_labels(ids: list[str]) -> list[str]:
    return [_LABELS[i] for i in ids if i in _LABELS]


def allergen_hits(text: str, allergies: list[str]) -> list[str]:
    """Labels of the person's allergens that this text points to."""
    if not allergies:
        return []
    found = allergens_in(text)
    return allergen_labels([a for a in allergies if a in found])
