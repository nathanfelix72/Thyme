"""CRUD over the ingredients table, plus an LLM-assisted resolver that
decides whether an unmatched name is just another word for an ingredient
already in the table, or genuinely new.

Same allergen invariant as everywhere else in recipes/: the LLM never
supplies allergens. A "new" ingredient's allergens always come from the
deterministic keyword scanner (allergen_rules.find_allergens), and the
entry is created with status="draft" so a human reviews it before it's
fully trusted — manual adds via create_ingredient are status="reviewed"
since a person typed them directly.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.modules.ingredients.schemas import IngredientCreate, IngredientEntry, IngredientUpdate
from app.modules.ingredients.store import get_ingredient_store
from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.bootstrap import to_id
from app.modules.recipes.ingredients import resolve_ingredient_id
from app.modules.recipes.normalize import clear_ingredient_cache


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
    entry = IngredientEntry(
        id=entry_id,
        aliases=aliases,
        allergens=sorted(find_allergens(" ".join(aliases))),
        pantry_staple=payload.pantry_staple,
        substitutes=list(payload.substitutes),
        category=payload.category,
        status="reviewed",
    )
    store.put(entry)
    clear_ingredient_cache()
    return entry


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


def resolve_with_agent(name: str, llm: Any) -> tuple[IngredientEntry, bool, bool]:
    """Returns (entry, created, matched_existing). Tries plain alias
    matching first — an LLM call only happens when that fails."""
    store = get_ingredient_store()
    entries = store.list_all()
    table = {e.id: e.model_dump() for e in entries}

    existing_id = resolve_ingredient_id(name, table)
    if existing_id:
        return store.get(existing_id), False, True  # type: ignore[return-value]

    listing = "\n".join(f"- {e.id}: {', '.join(e.aliases) or e.id}" for e in entries)
    prompt = (
        f"{_AGENT_SYSTEM}\n\nExisting ingredients:\n{listing}\n\n"
        f"Candidate name: {name!r}"
    )
    result = llm.with_structured_output(_AgentMatch).invoke(prompt)

    if result.action == "match" and result.ingredient_id:
        matched = store.get(result.ingredient_id)
        if matched:
            if name.strip().lower() not in {a.lower() for a in matched.aliases}:
                matched = matched.model_copy(
                    update={"aliases": _dedupe_aliases([*matched.aliases, name])}
                )
                store.put(matched)
                clear_ingredient_cache()
            return matched, False, True

    # "new", or a "match" that named a nonexistent id — create a draft entry.
    entry_id = to_id(name)
    if store.get(entry_id):
        entry_id = f"{entry_id}_2"
    aliases = _dedupe_aliases([name, *result.aliases])
    entry = IngredientEntry(
        id=entry_id,
        aliases=aliases,
        allergens=sorted(find_allergens(" ".join(aliases))),
        category=result.category,
        status="draft",
    )
    store.put(entry)
    clear_ingredient_cache()
    return entry, True, False
