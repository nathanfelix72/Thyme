"""CRUD over the ingredients table, plus an LLM-assisted resolver that
decides whether an unmatched name is just another word for an ingredient
already in the table, or genuinely new.

Same allergen invariant as everywhere else in recipes/: the LLM never
supplies allergens. A "new" ingredient's allergens always come from the
deterministic keyword scanner (allergen_rules.find_allergens), and the
entry is created with status="ai_normalized". Manual adds via
create_ingredient are status="reviewed" since a person typed them directly.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.modules.ingredients.schemas import IngredientCreate, IngredientEntry, IngredientUpdate
from app.modules.ingredients.store import get_ingredient_store
from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.diet_rules import classify_diet
from app.modules.recipes.ingredients import derive_singular_plural, to_id
from app.modules.recipes.normalize import _match_ingredient_text, clear_ingredient_cache


def list_ingredients() -> list[IngredientEntry]:
    return get_ingredient_store().list_all()


def get_ingredient(ingredient_id: str) -> IngredientEntry | None:
    return get_ingredient_store().get(ingredient_id)


def create_ingredient(payload: IngredientCreate) -> IngredientEntry:
    store = get_ingredient_store()
    entry_id = to_id(payload.name)
    if store.get(entry_id):
        raise ValueError(f"Ingredient '{entry_id}' already exists — edit it instead.")

    aliases = _dedupe_aliases([payload.name, *payload.aliases])
    blob = " ".join(aliases)
    vegan, vegetarian = classify_diet(blob)
    singular, plural = derive_singular_plural(payload.name)
    entry = IngredientEntry(
        id=entry_id,
        aliases=aliases,
        name_singular=singular,
        name_plural=plural,
        allergens=sorted(find_allergens(blob)),
        vegan=vegan,
        vegetarian=vegetarian,
        pantry_staple=payload.pantry_staple,
        substitutes=list(payload.substitutes),
        category=payload.category,
        status="reviewed",
    )
    store.put(entry)
    clear_ingredient_cache()
    return entry


def ensure_ai_ingredient(
    name: str,
    category: str | None = None,
    *,
    known_table: dict[str, dict] | None = None,
) -> IngredientEntry:
    """Find a normalized ingredient or persist a canonical AI-added row."""
    clean = name.strip()
    store = get_ingredient_store()
    table = known_table if known_table is not None else {
        entry.id: entry.model_dump() for entry in store.list_all()
    }
    existing_id = _match_ingredient_text(clean, table)
    if existing_id:
        existing = store.get(existing_id)
        if existing:
            return existing

    entry_id = to_id(clean)
    if not entry_id:
        raise ValueError("Ingredient name could not be normalized.")
    base_id = entry_id
    suffix = 2
    while store.get(entry_id):
        entry_id = f"{base_id}_{suffix}"
        suffix += 1
    vegan, vegetarian = classify_diet(clean)
    singular, plural = derive_singular_plural(clean)
    entry = IngredientEntry(
        id=entry_id,
        aliases=[clean],
        name_singular=singular,
        name_plural=plural,
        allergens=sorted(find_allergens(clean)),
        vegan=vegan,
        vegetarian=vegetarian,
        category=category,
        status="ai_normalized",
    )
    store.put(entry)
    clear_ingredient_cache()
    if known_table is not None:
        known_table[entry.id] = entry.model_dump()
    return entry


def add_substitute_ids(ingredient_id: str, substitute_ids: list[str]) -> None:
    """Remember recipe-provided alternatives on the canonical catalog row."""
    store = get_ingredient_store()
    entry = store.get(ingredient_id)
    if not entry:
        return
    values = list(dict.fromkeys([*entry.substitutes, *substitute_ids]))
    if values != entry.substitutes:
        store.put(entry.model_copy(update={"substitutes": values}))
        clear_ingredient_cache()


def update_ingredient(ingredient_id: str, payload: IngredientUpdate) -> IngredientEntry | None:
    store = get_ingredient_store()
    existing = store.get(ingredient_id)
    if not existing:
        return None
    updates = payload.model_dump(exclude_unset=True)
    entry = existing.model_copy(update=updates)
    store.put(entry)
    clear_ingredient_cache()
    return entry


def delete_ingredient(ingredient_id: str) -> bool:
    deleted = get_ingredient_store().delete(ingredient_id)
    if deleted:
        clear_ingredient_cache()
    return deleted


_STOPWORDS = {
    "a", "an", "the", "of", "and", "or", "with", "for", "style", "size",
    "desired", "amount", "fresh", "frozen", "dried", "whole", "pieces",
}


def _content_words(text: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z]+", text.lower())
        if len(w) > 2 and w not in _STOPWORDS
    }


def _shares_a_word(name: str, entry: IngredientEntry) -> bool:
    """Cheap guardrail against a hallucinated LLM "match": require at
    least one real word in common between the candidate name and the
    entry it claims to match (its id or any existing alias). Catches
    nonsense like "Uncured Black Forest Ham" -> an "apple_blossoms" entry.

    Trade-off: a genuine synonym with zero shared words (e.g. "scallion"
    for an existing "green_onion" entry) gets rejected too and becomes its
    own new entry instead of merging. That's the safer failure mode —
    a duplicate entry is easy to clean up later; a false merge silently
    mixes up allergen data between two different foods."""
    name_words = _content_words(name)
    if not name_words:
        return True  # nothing to check against; don't block on an edge case
    entry_words = _content_words(entry.id.replace("_", " "))
    for alias in entry.aliases:
        entry_words |= _content_words(alias)
    return bool(name_words & entry_words)


def _dedupe_aliases(names: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        cleaned = name.strip()
        key = cleaned.lower()
        if not cleaned or key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
    return out


class _AgentMatch(BaseModel):
    """with_structured_output target. No allergens field — see module docstring."""

    action: Literal["match", "new"]
    ingredient_id: str | None = None
    category: str | None = None
    aliases: list[str] = Field(default_factory=list)


_AGENT_SYSTEM = """You match a recipe ingredient name against a controlled
vocabulary table, or identify that it's genuinely new.

Rules:
- If the name is just a different word, spelling, or regional term for an
  ingredient already in the table (e.g. "scallion" for an existing
  "green_onion" entry, "garbanzo beans" for an existing "chickpeas" entry),
  return action="match" with that table's id exactly as given.
- Only return action="new" if it truly isn't represented under any existing
  id or alias.
- For a "new" ingredient, suggest a category (e.g. "produce", "dairy",
  "spice") if reasonably confident, else leave it null. Do not guess
  allergens — those are determined separately, never by you.
"""


class _AuditVerdict(BaseModel):
    """with_structured_output target for _audit_match."""

    same_ingredient: bool
    reason: str


def _audit_match(name: str, entry: IngredientEntry, llm: Any) -> bool:
    """Independent second check on a proposed "match" — same pattern as
    lab6's refund-proposal audit: an agent's own claim isn't trusted at
    face value before something commits to it. This call never sees the
    first call's reasoning, only the raw proposal, so it can't just agree
    with itself; it re-examines name vs. entry from scratch."""
    prompt = (
        "A matching system proposed that these two are the same ingredient "
        "or food product, just worded differently. Would a home cook agree "
        "they're interchangeable in a recipe — same thing, different words — "
        "or are they actually different foods?\n\n"
        f"Candidate: {name!r}\n"
        f"Proposed match: {entry.id!r} (known as: {', '.join(entry.aliases) or entry.id})"
    )
    try:
        verdict = llm.with_structured_output(_AuditVerdict).invoke(prompt)
    except Exception:  # noqa: BLE001 — audit failing shouldn't crash resolution
        return False  # unverifiable -> treat as a rejected match, not a free pass
    return bool(verdict.same_ingredient)


def _candidate_entries(name: str, entries: list[IngredientEntry], limit: int = 400) -> list[IngredientEntry]:
    """Rank catalog entries for resolution, retaining enough of the table
    for zero-overlap synonyms to be considered by the model."""
    name_words = _content_words(name)
    scored = []
    for entry in entries:
        entry_words = _content_words(entry.id.replace("_", " "))
        for alias in entry.aliases:
            entry_words |= _content_words(alias)
        scored.append((len(name_words & entry_words), entry))
    scored.sort(key=lambda t: -t[0])
    overlapping = [e for score, e in scored if score > 0][:limit]
    if len(overlapping) < limit:
        filler = [e for score, e in scored if score == 0][: limit - len(overlapping)]
        overlapping.extend(filler)
    return overlapping


def resolve_with_agent(name: str, llm: Any) -> tuple[IngredientEntry, bool, bool]:
    """Returns (entry, created, matched_existing). Tries plain alias
    matching first — an LLM call only happens when that fails."""
    store = get_ingredient_store()
    entries = store.list_all()
    table = {e.id: e.model_dump() for e in entries}

    existing_id = _match_ingredient_text(name, table)
    if existing_id:
        return store.get(existing_id), False, True  # type: ignore[return-value]

    candidates = _candidate_entries(name, entries)
    listing = "\n".join(f"- {e.id}: {', '.join(e.aliases) or e.id}" for e in candidates)
    prompt = (
        f"{_AGENT_SYSTEM}\n\nExisting ingredients:\n{listing}\n\n"
        f"Candidate name: {name!r}"
    )
    result = llm.with_structured_output(_AgentMatch).invoke(prompt)

    if result.action == "match" and result.ingredient_id:
        matched = store.get(result.ingredient_id)
        if matched and _audit_match(name, matched, llm):
            if name.strip().lower() not in {a.lower() for a in matched.aliases}:
                matched = matched.model_copy(
                    update={"aliases": _dedupe_aliases([*matched.aliases, name])}
                )
                store.put(matched)
                clear_ingredient_cache()
            return matched, False, True
        # Either matched.id doesn't share a word with `name`, or the
        # independent audit disagreed — the model's claim doesn't hold up;
        # fall through and create a new entry instead of trusting an
        # unverified merge.

    # "new", a rejected "match", or a "match" that named a nonexistent id —
    # create a draft entry.
    entry_id = to_id(name)
    if store.get(entry_id):
        entry_id = f"{entry_id}_2"
    # The model can help identify a category, but its free-form alias list
    # has produced recipe titles and repeated phrases in this catalog. Keep
    # a new draft's alias list grounded in the exact ingredient text that was
    # resolved; a person can add synonyms after review.
    aliases = _dedupe_aliases([name])
    blob = " ".join(aliases)
    vegan, vegetarian = classify_diet(blob)
    singular, plural = derive_singular_plural(name)
    entry = IngredientEntry(
        id=entry_id,
        aliases=aliases,
        name_singular=singular,
        name_plural=plural,
        allergens=sorted(find_allergens(blob)),
        vegan=vegan,
        vegetarian=vegetarian,
        category=result.category,
        status="ai_normalized",
    )
    store.put(entry)
    clear_ingredient_cache()
    return entry, True, False
