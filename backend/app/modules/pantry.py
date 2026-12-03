"""User-specific pantry storage and safe, normalized updates."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import uuid4

from app.modules.settings.store import get_store

# ---- leftovers: pantry items of a different kind -------------------------------------------------------
# A leftover is a pantry item {kind: "leftover", servings, use_by, available_on, recipe_id, made_on} shown on
# the Pantry page in its own group and offered by the planner as a "leftovers night". It is NOT an
# ingredient, so list_items() leaves it out and ingredient matching (Find, Budget, the planner) never sees it.
LEFTOVER_KIND = "leftover"
LEFTOVER_CATEGORY = "leftovers"
LEFTOVER_USE_BY_DAYS = 3  # how long cooked leftovers keep, by default (editable per item)
MAX_LEFTOVERS = 60
MAX_LEFTOVER_SERVINGS = 99


def is_leftover(item: dict) -> bool:
    return item.get("kind") == LEFTOVER_KIND


def list_items(user_id: str, *, include_leftovers: bool = False) -> list[dict]:
    """The pantry's ingredients. Leftovers are left out unless asked for (only the Pantry page and the
    leftovers-night planner want them), so every ingredient lookup ignores them without changes."""
    items = list(get_store().get(user_id).pantry_items or [])
    return items if include_leftovers else [i for i in items if not is_leftover(i)]


def _save(user_id: str, items: list[dict]) -> None:
    store = get_store()
    settings = store.get(user_id)
    settings.pantry_items = items
    store.save(settings)


def add_leftover(
    user_id: str,
    *,
    title: str,
    servings: int,
    recipe_id: str | None = None,
    made_on: date | None = None,
    use_by: date | None = None,
    available_on: date | None = None,
) -> dict[str, Any]:
    """Record leftovers ("Leftover Zuppa Toscana", N servings, use by <date>). Saving the same recipe's
    leftovers for the same day again updates that item instead of adding a second one."""
    clean = title.strip()
    if not clean:
        raise ValueError("A leftover needs a name.")
    if not 1 <= servings <= MAX_LEFTOVER_SERVINGS:
        raise ValueError(f"Servings must be between 1 and {MAX_LEFTOVER_SERVINGS}.")
    made = made_on or date.today()
    expires = use_by or made + timedelta(days=LEFTOVER_USE_BY_DAYS)
    items = list(get_store().get(user_id).pantry_items or [])
    found = next((i for i in items if is_leftover(i) and recipe_id and i.get("recipe_id") == recipe_id and i.get("made_on") == made.isoformat()), None)
    if found is None and sum(1 for i in items if is_leftover(i)) >= MAX_LEFTOVERS:
        raise ValueError("Too many leftovers saved. Remove some first.")
    fields = {
        "name": f"Leftover {clean}"[:120], "quantity": f"{servings} serving{'s' if servings != 1 else ''}", "category": LEFTOVER_CATEGORY,
        "kind": LEFTOVER_KIND, "servings": servings, "use_by": expires.isoformat(), "made_on": made.isoformat(),
        "available_on": available_on.isoformat() if available_on else None, "recipe_id": recipe_id,
    }
    if found:
        found.update(fields)
        item = found
    else:
        item = {"id": str(uuid4()), **fields}
        items.append(item)
    _save(user_id, items)
    return item


def update_leftover(user_id: str, item_id: str, *, servings: int | None = None, use_by: date | None = None) -> dict[str, Any] | None:
    items = list(get_store().get(user_id).pantry_items or [])
    item = next((i for i in items if i.get("id") == item_id and is_leftover(i)), None)
    if item is None:
        return None
    if servings is not None:
        if not 1 <= servings <= MAX_LEFTOVER_SERVINGS:
            raise ValueError(f"Servings must be between 1 and {MAX_LEFTOVER_SERVINGS}.")
        item["servings"] = servings
        item["quantity"] = f"{servings} serving{'s' if servings != 1 else ''}"
    if use_by is not None:
        item["use_by"] = use_by.isoformat()
    _save(user_id, items)
    return item


def use_leftover(user_id: str, item_id: str, servings: int) -> dict[str, Any] | None:
    """Eat `servings` of a leftover: fewer servings remain, or it's gone. Returns what's left (None if used up / not found)."""
    items = list(get_store().get(user_id).pantry_items or [])
    item = next((i for i in items if i.get("id") == item_id and is_leftover(i)), None)
    if item is None:
        return None
    left = int(item.get("servings") or 0) - max(servings, 1)
    if left < 1:
        _save(user_id, [i for i in items if i.get("id") != item_id])
        return None
    item["servings"], item["quantity"] = left, f"{left} serving{'s' if left != 1 else ''}"
    _save(user_id, items)
    return item


def leftover_state(item: dict, today: date) -> dict[str, bool]:
    """Flags for display: expired (past its use-by date), expected (not made yet: its day hasn't come)."""
    use_by, available = item.get("use_by"), item.get("available_on")
    return {
        "expired": bool(use_by and date.fromisoformat(use_by) < today),
        "expected": bool(available and date.fromisoformat(available) > today),
    }


def usable_leftovers(user_id: str, on: date, household: int | None) -> list[dict]:
    """Leftovers that make a dinner on `on`: made by then, not past their use-by date, and enough servings for
    the household. Soonest use-by first."""
    need = max(household or 1, 1)
    out = []
    for item in list_items(user_id, include_leftovers=True):
        if not is_leftover(item) or int(item.get("servings") or 0) < need:
            continue
        if item.get("available_on") and date.fromisoformat(item["available_on"]) > on:
            continue
        if not item.get("use_by") or date.fromisoformat(item["use_by"]) < on:
            continue
        out.append(item)
    return sorted(out, key=lambda i: (i["use_by"], i["name"].casefold()))


def add_item(user_id: str, name: str, quantity: str | None = None, category: str | None = None) -> dict:
    clean = name.strip()
    if not clean:
        raise ValueError("Ingredient name is required.")
    store = get_store()
    settings = store.get(user_id)
    items = list(settings.pantry_items or [])
    found = next((item for item in items if item["name"].casefold() == clean.casefold()), None)
    if found:
        if quantity is not None:
            found["quantity"] = quantity.strip() or None
        if category is not None:
            found["category"] = category.strip() or None
        item = found
    else:
        item = {"id": str(uuid4()), "name": clean, "quantity": quantity, "category": category}
        items.append(item)
    settings.pantry_items = items
    store.save(settings)
    return item


def remove_item(user_id: str, item_id: str) -> bool:
    store = get_store()
    settings = store.get(user_id)
    items = list(settings.pantry_items or [])
    kept = [item for item in items if item.get("id") != item_id]
    if len(kept) == len(items):
        return False
    settings.pantry_items = kept
    store.save(settings)
    return True


def apply_chat_changes(user_id: str, changes: list[dict]) -> list[dict]:
    """Apply only explicit model-proposed add/remove pantry operations."""
    applied: list[dict] = []
    for change in changes:
        name = str(change.get("name", "")).strip()
        operation = change.get("operation")
        if not name or operation not in ("add", "remove"):
            continue
        items = list_items(user_id)
        existing = next((item for item in items if item["name"].casefold() == name.casefold()), None)
        if operation == "add":
            quantity = change.get("quantity")
            category = change.get("category")
            item = add_item(
                user_id,
                name,
                str(quantity) if quantity is not None else None,
                str(category) if category is not None else None,
            )
            applied.append({"operation": "added", "name": item["name"]})
        elif existing and remove_item(user_id, existing["id"]):
            applied.append({"operation": "removed", "name": existing["name"]})
    return applied
