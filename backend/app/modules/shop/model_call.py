"""One structured answer from the user's own Claude model, shared by sale
matching, flyer reading and the meal planner."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel


def claude(user_id: str, model: str, effort: str = "") -> Any:
    """The user's Claude chat model (their own key) at `effort`, if given."""
    from app.modules.settings.store import get_store
    from app.modules.shared.llm import build_chat_model

    settings = get_store().get(user_id)
    return build_chat_model(
        "anthropic",
        anthropic_api_key=settings.anthropic_api_key,
        anthropic_model=model,
        anthropic_options={"output_config": {"effort": effort}} if effort else {},
    )


def ask(
    model: Any,
    schema: type[BaseModel],
    request: Any,
    *,
    attempts: int = 2,
    on_raw: Callable[[Any], None] | None = None,
) -> Any:
    """`schema` filled in by `model`, asked up to `attempts` times.

    `on_raw` sees every reply that came back, unreadable ones included,
    so callers can log or price the tokens. A missing or bad API key
    isn't retried.
    """
    structured = model.with_structured_output(schema, method="json_schema", include_raw=True)
    last: Exception | None = None
    for _attempt in range(attempts):
        try:
            out = structured.invoke(request)
            if on_raw is not None and out.get("raw") is not None:
                on_raw(out["raw"])
            if out.get("parsing_error") or out.get("parsed") is None:
                raise ValueError(f"unreadable answer: {out.get('parsing_error')}")
            return out["parsed"]
        except Exception as exc:
            last = exc
            if isinstance(exc, ValueError) and "key" in str(exc).lower():
                raise
    assert last is not None
    raise last
