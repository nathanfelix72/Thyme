"""Demo-only extraction pipeline: runs the LLM step and the code step on one
pasted recipe and returns everything in between, so the UI can show what the
LLM wrote vs. what code added. Never saves anything.
"""

from __future__ import annotations

import re
import time
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.modules.recipes.allergen_rules import find_allergens
from app.modules.recipes.ingredients import (
    load_ingredient_table,
    normalize_unit,
    resolve_ingredient_id,
)
from app.modules.recipes.matcher import build_patterns, match_ingredient_line
from app.modules.recipes.quantities import QuantityParseError, parse_quantity
from app.modules.recipes.preview_schemas import (
    PreviewRecipe,
    Quantity,
    RecipeExtraction,
    StoredIngredient,
)

SYSTEM_PROMPT = """You extract a recipe's text into structured JSON.

Rules:
- Copy each ingredient line's `raw_text` VERBATIM from the source text — do
  not paraphrase, reorder, fix typos, or add punctuation that isn't there.
- For any field that is not explicitly stated in the text, return null.
  Never guess or infer a value that isn't written down.
- `quantity` is the amount exactly as stated in the text (e.g. "2-3",
  "1 1/2", "a pinch"), never a number you computed.
"""


def _normalize_for_search(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _check_evidence(parsed: RecipeExtraction | None, source_text: str) -> list[dict[str, Any]]:
    haystack = _normalize_for_search(source_text)
    evidence: list[dict[str, Any]] = []
    for index, ingredient in enumerate(parsed.ingredients if parsed else []):
        needle = _normalize_for_search(ingredient.raw_text or "")
        passed = bool(needle) and needle in haystack
        evidence.append({"index": index, "raw_text": ingredient.raw_text, "passed": passed})
    return evidence


def _extract_usage(raw_message: AIMessage | None) -> tuple[int | None, int | None]:
    if raw_message is None:
        return None, None
    usage = getattr(raw_message, "usage_metadata", None)
    if usage:
        return usage.get("input_tokens"), usage.get("output_tokens")
    token_usage = (raw_message.response_metadata or {}).get("token_usage") or {}
    return token_usage.get("prompt_tokens"), token_usage.get("completion_tokens")


def run_preview(source_text: str, llm: Any, *, provider: str, model_name: str) -> dict[str, Any]:
    structured = llm.with_structured_output(RecipeExtraction, include_raw=True)
    messages: list[Any] = [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=source_text)]

    start = time.perf_counter()
    attempts: list[dict[str, Any]] = []

    result = structured.invoke(messages)
    parsed: RecipeExtraction | None = result.get("parsed")
    raw_message: AIMessage | None = result.get("raw")
    parsing_error = result.get("parsing_error")
    evidence = _check_evidence(parsed, source_text)

    attempts.append({
        "attempt": 1,
        "llm_output": parsed.model_dump() if parsed else None,
        "parsing_error": str(parsing_error) if parsing_error else None,
        "evidence": evidence,
    })

    if any(not item["passed"] for item in evidence):
        failed = [item["raw_text"] for item in evidence if not item["passed"]]
        correction = (
            "These raw_text values were not found verbatim in the source text "
            "(after normalizing whitespace/case): "
            + "; ".join(repr(text) for text in failed)
            + ". Re-extract so every ingredient's raw_text is an exact substring "
            "of the source. Do not change anything else."
        )
        messages.append(HumanMessage(content=correction))
        result2 = structured.invoke(messages)
        parsed2: RecipeExtraction | None = result2.get("parsed")
        raw_message2: AIMessage | None = result2.get("raw")
        evidence2 = _check_evidence(parsed2, source_text)
        attempts.append({
            "attempt": 2,
            "llm_output": parsed2.model_dump() if parsed2 else None,
            "parsing_error": str(result2.get("parsing_error")) if result2.get("parsing_error") else None,
            "evidence": evidence2,
        })
        parsed, raw_message, evidence = parsed2, raw_message2, evidence2

    elapsed = time.perf_counter() - start
    input_tokens, output_tokens = _extract_usage(raw_message)

    table = load_ingredient_table()
    patterns = build_patterns(table)

    ingredient_rows: list[dict[str, Any]] = []
    stored_ingredients: list[StoredIngredient] = []
    needs_check: list[str] = []
    all_allergens: set[str] = set()

    for index, extracted in enumerate(parsed.ingredients if parsed else []):
        flags: list[str] = []
        label = f"ingredients[{index}]"

        ev_passed = evidence[index]["passed"] if index < len(evidence) else False
        if not ev_passed:
            flags.append("unverified_evidence")
            needs_check.append(f"{label}: raw_text not found verbatim in source")

        unit = normalize_unit(extracted.unit)

        quantity: Quantity | None = None
        try:
            quantity = parse_quantity(extracted.quantity)
        except QuantityParseError:
            flags.append("unparseable_quantity")
            needs_check.append(f"{label}: quantity {extracted.quantity!r} could not be parsed")

        matched_by: str | None = None
        ingredient_id = resolve_ingredient_id(extracted.name, table)
        if ingredient_id:
            matched_by = "name"
        else:
            ingredient_id = match_ingredient_line(extracted.raw_text, patterns)
            if ingredient_id:
                matched_by = "line_text"
        if ingredient_id is None:
            flags.append("unmatched_ingredient")
            needs_check.append(f"{label}: ingredient name {extracted.name!r} did not match the table")

        line_allergens = set(table[ingredient_id].get("allergens", [])) if ingredient_id else set()
        line_allergens |= find_allergens(extracted.raw_text)
        all_allergens |= line_allergens

        ingredient_rows.append({
            "raw_text": extracted.raw_text,
            "llm_name": extracted.name,
            "ingredient_id": ingredient_id,
            "matched_by": matched_by,
            "quantity": quantity.model_dump() if quantity else None,
            "unit": unit,
            "allergens": sorted(line_allergens),
            "flags": flags,
        })
        stored_ingredients.append(
            StoredIngredient(
                ingredient_id=ingredient_id,
                quantity=quantity,
                unit=unit,
                raw_text=extracted.raw_text,
            )
        )

    recipe = PreviewRecipe(
        id="preview",
        title=parsed.title if parsed else None,
        description=parsed.description if parsed else None,
        servings=parsed.servings if parsed else None,
        total_time_minutes=parsed.total_time_minutes if parsed else None,
        tags=parsed.tags if parsed else [],
        steps=parsed.steps if parsed else [],
        equipment=parsed.equipment if parsed else [],
        ingredients=stored_ingredients,
        allergens=sorted(all_allergens),
        reviewed=False,
        needs_check=needs_check,
    )

    return {
        "source_text": source_text,
        "llm_output": parsed.model_dump() if parsed else None,
        "attempts": attempts,
        "evidence": evidence,
        "ingredients": ingredient_rows,
        "recipe": recipe.model_dump(),
        "stats": {
            "provider": provider,
            "model": model_name,
            "seconds": round(elapsed, 2),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "attempts": len(attempts),
        },
    }
