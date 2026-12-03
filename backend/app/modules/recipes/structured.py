"""Read the fields of a well-formed schema.org Recipe directly.

When a JSON / JSON-LD Recipe object has a name, a non-empty recipeIngredient list and
recipeInstructions, the fields are already there, so the recipe is built straight from them:

  * ingredient lines are recipeIngredient, word for word (only HTML markup is stripped)
  * steps are recipeInstructions (HowToStep text; a HowToSection becomes a heading entry + its steps)
  * ingredients go through the same deterministic matcher as every other import (no LLM);
    lines that don't match land in needs_check as usual
  * dish_type stays empty: the tag / title-keyword picker chooses the illustration

Anything missing a name, ingredients or instructions returns None and takes the normal extraction path.
For web links, the caller can ask the model to interpret the individual ingredient lines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.recipes.schemas import Recipe, RecipeMetadata, RecipeSegment

MAX_TAGS = 24
MAX_TAG_CHARS = 40
MAX_SERVINGS = 48  # same ceiling the recipe editor enforces


@dataclass
class StructuredRecipe:
    name: str
    raw_text: str  # the same text layout web import feeds the AI: kept as the recipe's source text
    ingredient_lines: list[str]
    steps: list[str]
    servings: int | None = None
    yield_text: str | None = None  # the recipeYield as written, so "24 cookies" isn't mistaken for 24 people
    total_minutes: int | None = None
    cuisine: str | None = None
    tags: list[str] = field(default_factory=list)
    image_url: str | None = None
    source_url: str | None = None


def _clean(value: Any) -> str:
    from app.modules.recipes.web import _clean as clean

    return clean(value) if value is not None else ""


_LINE_BREAKS = re.compile(r"(?i)<br\s*/?>|</p\s*>|</li\s*>|\r?\n")


def _clean_step(text: Any) -> str:
    """One step's text with HTML stripped but the words kept apart (a <br> inside a step becomes a space,
    so "Mix.<br>Bake." doesn't turn into "Mix.Bake.")."""
    return _clean(re.sub(r"(?i)<br\s*/?>", " ", str(text))) if text is not None else ""


def _flatten_steps(value: Any) -> list[tuple[bool, str]]:
    """recipeInstructions -> [(is_heading, text)]. Handles a string (one step per line), a list of
    strings, HowToStep, and HowToSection (its name is a heading, then its steps)."""
    out: list[tuple[bool, str]] = []
    if isinstance(value, str):
        out.extend((False, line) for line in (_clean_step(part) for part in _LINE_BREAKS.split(value)) if line)
    elif isinstance(value, list):
        for item in value:
            out.extend(_flatten_steps(item))
    elif isinstance(value, dict):
        if "itemListElement" in value:  # HowToSection
            name = _clean(value.get("name"))
            if name:
                out.append((True, name))
            out.extend(_flatten_steps(value["itemListElement"]))
        else:
            text = _clean_step(value.get("text")) or _clean_step(value.get("name"))
            if text:
                out.append((False, text))
    return out


def _yield_text(value: Any) -> str | None:
    """recipeYield as written (for telling people from cookies); None when it has no number to go with servings."""
    if parse_servings(value) is None:
        return None
    parts = value if isinstance(value, list) else [value]
    texts = [str(p).strip() for p in parts if isinstance(p, (str, int, float)) and not isinstance(p, bool) and str(p).strip()]
    return " / ".join(dict.fromkeys(texts))[:120] or None


def parse_servings(value: Any) -> int | None:
    """recipeYield -> the leading number ("24 cookies" -> 24, "4-6 servings" -> 4). The raw text stays in
    raw_text. Numbers outside the editor's 1-48 range are left unset rather than stored."""
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = int(value)
    else:
        match = re.match(r"\s*(\d+)", str(value))
        if not match:
            return None
        number = int(match.group(1))
    return number if 1 <= number <= MAX_SERVINGS else None


def _minutes(value: Any) -> int | None:
    from app.modules.recipes.web import _iso_duration_to_minutes

    return _iso_duration_to_minutes(value)


def total_minutes(node: dict) -> int | None:
    """totalTime if given, else prepTime + cookTime (whichever of them exist)."""
    total = _minutes(node.get("totalTime"))
    if total:
        return total
    parts = [m for m in (_minutes(node.get("prepTime")), _minutes(node.get("cookTime"))) if m]
    return sum(parts) or None


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def build_tags(node: dict) -> list[str]:
    """keywords (comma-separated, or a list) + recipeCategory, lowercased, tidy and de-duplicated."""
    raw: list[str] = []
    for chunk in _as_list(node.get("keywords")):
        raw.extend(chunk.split(","))
    raw.extend(_as_list(node.get("recipeCategory")))
    tags: list[str] = []
    for item in raw:
        tag = re.sub(r"\s+", " ", _clean(item)).lower()[:MAX_TAG_CHARS].strip()
        if tag and tag not in tags:
            tags.append(tag)
    return tags[:MAX_TAGS]


def from_jsonld(node: dict) -> StructuredRecipe | None:
    """A StructuredRecipe if `node` is complete enough to skip the AI, else None."""
    from app.modules.recipes.web import _image_candidates, _usable_image, jsonld_to_text

    name = _clean(node.get("name"))
    raw_ingredients = node.get("recipeIngredient")
    if not name or not isinstance(raw_ingredients, list):
        return None
    ingredient_lines = [line for line in (_clean(i) for i in raw_ingredients if isinstance(i, (str, int, float))) if line]
    steps = _flatten_steps(node.get("recipeInstructions"))
    if not ingredient_lines or not any(not heading for heading, _ in steps):
        return None

    cuisine_raw = _as_list(node.get("recipeCuisine"))
    cuisine = _clean(cuisine_raw[0]).lower()[:60] if cuisine_raw else ""
    url = node.get("url")
    return StructuredRecipe(
        name=name[:200],
        raw_text=jsonld_to_text(node),
        ingredient_lines=ingredient_lines,
        steps=[f"{text}:" if heading else text for heading, text in steps],
        servings=parse_servings(node.get("recipeYield")),
        yield_text=_yield_text(node.get("recipeYield")),
        total_minutes=total_minutes(node),
        cuisine=cuisine or None,
        tags=build_tags(node),
        image_url=next((u for u in (_usable_image(c, "") for c in _image_candidates(node.get("image"))) if u), None),
        source_url=url.strip() if isinstance(url, str) and url.strip().lower().startswith(("http://", "https://")) and len(url) <= 2048 else None,
    )


def build_recipe(
    user_id: str, structured: StructuredRecipe, source_doc: str | None, *, interpret_ingredients: bool = False
) -> Recipe:
    """Build from the site's fields and optionally interpret its ingredient lines."""
    from app.modules.recipes.normalize import _resolve_ingredient_lines, interpret_listed_ingredients
    from app.modules.recipes.service import _from_segment

    ingredients, ingredient_ids, allergens, needs_check = _resolve_ingredient_lines(structured.ingredient_lines)
    if interpret_ingredients:
        ingredients = interpret_listed_ingredients(user_id, structured.ingredient_lines, ingredients)
    segment = RecipeSegment(
        title=structured.name,
        raw_text=structured.raw_text,
        ingredient_lines=structured.ingredient_lines,
        step_lines=structured.steps,
    )
    meta = RecipeMetadata(
        total_time_minutes=structured.total_minutes,
        servings=structured.servings,
        yield_text=structured.yield_text,
        cuisine=structured.cuisine,
        ingredient_keywords=[ing.name.lower() for ing in ingredients[:12]],
        tags=structured.tags,
        ingredients=ingredients,
        ingredient_ids=ingredient_ids,
        allergens=allergens,
        needs_check=needs_check,
        steps=structured.steps,
        dish_type=None,  # the keyword / tag picker handles the illustration
    )
    recipe = _from_segment(user_id, segment, meta, source="upload", source_doc=source_doc, source_url=structured.source_url)
    return recipe.model_copy(update={"image_url": structured.image_url}) if structured.image_url else recipe
