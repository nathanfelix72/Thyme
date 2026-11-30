"""User-specific pantry storage and safe, normalized updates."""

from __future__ import annotations

from uuid import uuid4

from app.modules.settings.store import get_store


def list_items(user_id: str) -> list[dict]:
    return list(get_store().get(user_id).pantry_items or [])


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
