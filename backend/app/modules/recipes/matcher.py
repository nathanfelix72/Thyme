"""Matches a raw ingredient-line string against the controlled vocabulary.

Longest alias wins — e.g. "cream cheese" beats "cheese" when both appear in
the same line — so a word-boundary scan is run in longest-phrase-first order
rather than stopping at the first table row that happens to match.
"""

from __future__ import annotations

import re


def _plural_variants(phrase: str) -> list[str]:
    """phrase plus a simple plural guess — good enough for pantry nouns, not
    a real inflection engine."""
    if phrase.endswith("y") and not phrase.endswith("ey"):
        return [phrase, phrase[:-1] + "ies"]
    if phrase.endswith(("s", "x", "ch", "sh")):
        return [phrase, phrase + "es"]
    return [phrase, phrase + "s"]


def build_patterns(table: dict[str, dict]) -> list[tuple[re.Pattern, str, int]]:
    """One compiled word-boundary pattern per alias/id, longest phrase first.

    On a length tie, a reviewed entry's pattern sorts before a draft entry's
    — drafts are unreviewed guesses, so a reviewed row should win any
    conflict rather than whichever happened to load first.
    """
    patterns: list[tuple[re.Pattern, str, int, int]] = []
    for ingredient_id, entry in table.items():
        is_draft = 1 if entry.get("status") == "draft" else 0
        phrases = {entry["id"].replace("_", " "), *entry.get("aliases", [])}
        for phrase in phrases:
            for variant in _plural_variants(phrase.lower()):
                pattern = re.compile(r"\b" + re.escape(variant) + r"\b", re.IGNORECASE)
                patterns.append((pattern, ingredient_id, len(variant), is_draft))
    patterns.sort(key=lambda item: (-item[2], item[3]))
    return [(pattern, ingredient_id, length) for pattern, ingredient_id, length, _ in patterns]


def match_ingredient_line(line: str, patterns: list[tuple[re.Pattern, str, int]]) -> str | None:
    """The single most specific table entry matching `line`, or None."""
    for pattern, ingredient_id, _ in patterns:
        if pattern.search(line):
            return ingredient_id
    return None
