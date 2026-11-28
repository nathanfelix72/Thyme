"""Finds the ingredient names recipes_cleaned.csv uses most often that the
current table doesn't match yet, and drafts table entries for the top ones.

Drafts get status: "draft" and allergens seeded from allergen_rules.py (never
blank-by-default) — review category/allergens by hand, then flip status to
"reviewed" (or delete the entry) before relying on it for filtering.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.ingredients import INGREDIENTS_PATH, load_ingredient_entries, load_ingredient_table
from app.modules.recipes.matcher import build_patterns, match_ingredient_line

CSV_PATH = Path(__file__).resolve().parent / "data" / "recipes_cleaned.csv"
DRAFT_COUNT = 150

# Quantity/unit/container/filler tokens stripped one at a time, leading-edge
# only, until nothing more matches — handles stacked cases like
# "to 3 cups cooked" or "2 packages (8 oz each)" that a single pass misses.
_LEADING_TOKEN = re.compile(
    r"^(?:"
    r"[\d\s/.\-–—¼½¾⅓⅔⅛⅜⅝⅞]+"
    r"|about|approx(?:imately)?|roughly|to|of|or|plus|extra|more|needed"
    r"|cups?|tablespoons?|tbsps?|teaspoons?|tsps?|ounces?|oz|pounds?|lbs?"
    r"|grams?|g|kg|ml|liters?|cloves?|pinch(?:es)?|packets?|packages?"
    r"|cans?|bags?|boxes?|jars?|sticks?|sprigs?|bunch(?:es)?|handfuls?"
    r"|containers?|heads?|slices?"
    r")\b\.?,?\s*",
    re.IGNORECASE,
)

# Candidates that are ONLY a prep/state word, not an ingredient, once cleaned.
_PREP_STOPLIST = {
    "boneless", "skinless", "cooked", "chopped", "diced", "minced", "grated",
    "shredded", "crushed", "melted", "softened", "sliced", "toasted",
    "natural", "black", "glaze", "fresh", "frozen", "dried", "canned", "raw",
    "peeled", "trimmed", "divided", "optional", "additional", "taste",
    "warm", "cold", "hot", "large", "small", "medium", "whole", "ground",
    "packed", "room", "temperature", "finely", "coarsely", "thinly", "lightly",
}


def extract_core_name(line: str) -> str:
    """Best-effort "just the ingredient" from a raw line, for grouping
    near-duplicate lines like "2 cups flour" and "1 cup flour" together."""
    text = re.sub(r"\([^)]*\)", "", line)
    text = text.split(",")[0]
    previous = None
    while previous != text:
        previous = text
        text = _LEADING_TOKEN.sub("", text).strip()
    return text.lower().strip()


def is_valid_candidate(name: str) -> bool:
    """Rejects empty names, bare prep/state words, and anything with a
    leftover digit (a sign the cleaner didn't fully strip a quantity)."""
    if not name or name in _PREP_STOPLIST:
        return False
    return not any(char.isdigit() for char in name)


def to_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "unknown"


def count_unmatched(rows: list[dict], patterns: list[tuple]) -> Counter:
    counts: Counter = Counter()
    for row in rows:
        for line in row["ingredients"].split(";"):
            line = line.strip()
            if not line or match_ingredient_line(line, patterns):
                continue
            name = extract_core_name(line)
            if is_valid_candidate(name):
                counts[name] += 1
    return counts


def draft_entries(counts: Counter, existing_ids: set[str], top_n: int) -> list[dict]:
    drafts = []
    used_ids = set(existing_ids)
    for name, _ in counts.most_common(top_n):
        entry_id = to_id(name)
        if entry_id in used_ids:
            continue
        used_ids.add(entry_id)
        drafts.append(
            {
                "id": entry_id,
                "aliases": [name],
                "allergens": sorted(find_allergens(name)),
                "pantry_staple": False,
                "substitutes": [],
                "category": None,
                "status": "draft",
            }
        )
    return drafts


def main() -> None:
    table = load_ingredient_table()
    patterns = build_patterns(table)
    rows = list(csv.DictReader(CSV_PATH.read_text(encoding="utf-8").splitlines()))

    counts = count_unmatched(rows, patterns)
    print(f"{len(counts)} distinct unmatched core names across {len(rows)} recipes.\n")
    print(f"Top {DRAFT_COUNT} by frequency:")
    for name, n in counts.most_common(DRAFT_COUNT):
        print(f"  {n:4d}  {name}")

    drafts = draft_entries(counts, set(table.keys()), DRAFT_COUNT)
    entries = load_ingredient_entries()
    entries.extend(drafts)
    INGREDIENTS_PATH.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    seeded_allergens = sum(1 for d in drafts if d["allergens"])
    print(f"\nAppended {len(drafts)} draft entries ({seeded_allergens} with rule-seeded allergens) to {INGREDIENTS_PATH.name}.")


if __name__ == "__main__":
    main()
