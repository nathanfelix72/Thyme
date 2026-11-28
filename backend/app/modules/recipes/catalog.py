"""Loads recipes_cleaned.csv into a normalized in-memory recipe catalog.

Pure CSV + table lookup — no LLM calls. Each ingredient line is matched
against the controlled vocabulary (matcher.py) so search can filter by
ingredient_id/category in plain code instead of asking an LLM per recipe.
cuisine is kept as the raw cleaned string (some rows are "American; Italian")
rather than split into a list, since cuisines.json's job here is just to
define the allowed vocabulary, not to reshape this field.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.bootstrap import extract_core_name
from app.modules.recipes.ingredients import load_ingredient_table
from app.modules.recipes.matcher import build_patterns, match_ingredient_line

CSV_PATH = Path(__file__).resolve().parent / "data" / "recipes_cleaned.csv"


@dataclass
class CatalogIngredientLine:
    raw_text: str
    ingredient_id: str | None


@dataclass
class CatalogRecipe:
    id: str
    title: str
    meal_types: list[str]
    cuisine: str | None
    total_time_minutes: int | None
    servings: int | None
    ingredient_lines: list[CatalogIngredientLine]
    ingredient_ids: list[str]
    categories: list[str]
    allergens: list[str]
    unverified_line_count: int
    source_name: str | None
    source_url: str | None


def _split_multi(value: str) -> list[str]:
    return [part.strip() for part in value.split(";") if part.strip()]


def _parse_int(text: str) -> int | None:
    text = text.strip()
    return int(text) if text.isdigit() else None


def _first_int(text: str) -> int | None:
    match = re.search(r"\d+", text)
    return int(match.group()) if match else None


def load_catalog(path: Path | None = None) -> list[CatalogRecipe]:
    table = load_ingredient_table()
    patterns = build_patterns(table)
    rows = csv.DictReader((path or CSV_PATH).read_text(encoding="utf-8").splitlines())

    catalog: list[CatalogRecipe] = []
    for row in rows:
        lines = [line.strip() for line in row["ingredients"].split(";") if line.strip()]
        ingredient_lines: list[CatalogIngredientLine] = []
        ingredient_ids: set[str] = set()
        categories: set[str] = set()
        allergens: set[str] = set()
        unverified = 0

        for line in lines:
            ingredient_id = match_ingredient_line(line, patterns)
            ingredient_lines.append(CatalogIngredientLine(raw_text=line, ingredient_id=ingredient_id))

            # Rule hits are unconditional: a wrong or missing table match can
            # only make this line's allergens over-cautious, never miss one
            # the text itself spells out.
            allergens.update(find_allergens(line))

            if ingredient_id is None:
                unverified += 1
                continue
            ingredient_ids.add(ingredient_id)
            entry = table[ingredient_id]
            allergens.update(entry.get("allergens", []))
            if entry.get("category"):
                categories.add(entry["category"])

        servings = _parse_int(row["servings"]) or _first_int(row.get("yield") or "")
        total_time = _parse_int(row["total_time"])

        catalog.append(
            CatalogRecipe(
                id=row["recipe_id"],
                title=row["name"].strip(),
                meal_types=_split_multi(row["meal_type"]),
                cuisine=row["cuisine"].strip() or None,
                total_time_minutes=total_time,
                servings=servings,
                ingredient_lines=ingredient_lines,
                ingredient_ids=sorted(ingredient_ids),
                categories=sorted(categories),
                allergens=sorted(allergens),
                unverified_line_count=unverified,
                source_name=row["source_name"].strip() or None,
                source_url=row["source_url"].strip() or None,
            )
        )

    return catalog


def print_coverage_report(catalog: list[CatalogRecipe]) -> None:
    table = load_ingredient_table()
    total_lines = sum(len(r.ingredient_lines) for r in catalog)
    matched_lines = total_lines - sum(r.unverified_line_count for r in catalog)
    clean_recipes = sum(1 for r in catalog if r.unverified_line_count == 0)

    reviewed_matches = 0
    draft_matches = 0
    for recipe in catalog:
        for line in recipe.ingredient_lines:
            if line.ingredient_id is None:
                continue
            if table[line.ingredient_id].get("status") == "draft":
                draft_matches += 1
            else:
                reviewed_matches += 1

    unmatched_names: dict[str, int] = {}
    for recipe in catalog:
        for line in recipe.ingredient_lines:
            if line.ingredient_id is None:
                name = extract_core_name(line.raw_text) or line.raw_text.lower()
                unmatched_names[name] = unmatched_names.get(name, 0) + 1

    null_time = sum(1 for r in catalog if r.total_time_minutes is None)
    null_servings = sum(1 for r in catalog if r.servings is None)

    # Self-check: every allergen a line's own text implies must already be
    # in that recipe's final allergens (load_catalog unions find_allergens()
    # in unconditionally) — a non-zero count here means that union broke.
    missing_rule_allergens = 0
    for recipe in catalog:
        implied = set()
        for line in recipe.ingredient_lines:
            implied.update(find_allergens(line.raw_text))
        if not implied <= set(recipe.allergens):
            missing_rule_allergens += 1

    print(f"{len(catalog)} recipes, {total_lines} ingredient lines.")
    print(f"Matched: {matched_lines}/{total_lines} ({matched_lines / total_lines:.1%})")
    print(f"  via reviewed entries: {reviewed_matches}")
    print(f"  via draft entries:    {draft_matches}")
    print(f"Recipes with zero unmatched lines: {clean_recipes}/{len(catalog)} ({clean_recipes / len(catalog):.1%})")
    print(f"total_time_minutes null: {null_time}/{len(catalog)}")
    print(f"servings null: {null_servings}/{len(catalog)}")
    print(f"Recipes where a line's allergen keyword isn't in the final allergens (should be 0): {missing_rule_allergens}")
    print("\nTop 20 still-unmatched names:")
    for name, count in sorted(unmatched_names.items(), key=lambda kv: kv[1], reverse=True)[:20]:
        print(f"  {count:4d}  {name}")


def main() -> None:
    print_coverage_report(load_catalog())


if __name__ == "__main__":
    main()
