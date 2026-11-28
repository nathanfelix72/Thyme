"""CLI for the find pipeline — run it to see the PARSE/FILTER/SCORE/PICK
funnel and picks without the frontend.

    python -m app.modules.rag.find_cli "chicken recipes under 30 minutes, no mushrooms"
"""

from __future__ import annotations

import sys

from app.modules.rag.find import run_find


def main() -> None:
    if len(sys.argv) < 2:
        print('Usage: python -m app.modules.rag.find_cli "<question>"')
        raise SystemExit(1)

    question = sys.argv[1]
    result = run_find(question)

    print(f"Question: {question!r}\n")
    print("Parsed query:")
    for field_name, value in vars(result.query).items():
        if value:
            print(f"  {field_name}: {value}")

    print(f"\nFunnel: {result.total} total -> {result.after_filter} after filter -> {result.after_cap} after cap")
    print(f"  unknown_time_count: {result.filter_stats['unknown_time_count']}")
    print(f"  unverified_allergen_count: {result.filter_stats['unverified_allergen_count']}")
    print(f"Timings (s): {result.timings_seconds}")
    print(f"LLM: {result.provider}:{result.model or '(default)'} — pick path: {result.pick_path}")

    print("\nTop candidates:")
    for recipe in result.candidates:
        print(f"  {recipe.id}  {recipe.title}  ({recipe.total_time_minutes or '?'} min)")

    print("\nPicks:")
    if not result.picks:
        print("  none fit")
    for pick in result.picks:
        print(f"  {pick.recipe_id}: {pick.reason}")


if __name__ == "__main__":
    main()
