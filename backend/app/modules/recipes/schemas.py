"""Canonical recipe schemas — raw text is source of truth; metadata is filter columns."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, computed_field, field_validator

Difficulty = Literal["easy", "medium", "hard"]
RecipeSource = Literal["upload", "web"]


class IngredientAlternative(BaseModel):
    """A recipe-specific, normalized substitute for one ingredient."""

    name: str
    quantity: str | None = None
    unit: str | None = None
    preparation: str | None = None
    ingredient_id: str | None = None


class Ingredient(BaseModel):
    """Normalized ingredient identity plus source quantities and options."""

    name: str
    quantity: str | None = None
    unit: str | None = None
    alternate_quantity: str | None = None
    alternate_unit: str | None = None
    preparation: str | None = None
    alternatives: list[IngredientAlternative] = Field(default_factory=list)
    # Resolved against recipes/data/ingredients.json (see ingredients.py). None
    # means the name/line didn't match the controlled vocabulary — tracked in
    # needs_check below rather than silently treated as allergen-free.
    ingredient_id: str | None = None
    category: str | None = None


# The placeholder illustrations ("stickers"), one per kind of dish. Keep in step with
# frontend/src/modules/rag/illustrations/thyme-sticker-illustrations.json.
DISH_TYPES = (
    "soup", "salad", "bread", "dessert", "cookies", "breakfast", "pasta", "rice",
    "poultry", "meat", "seafood", "veg", "sauce", "drink", "default",
)
PrepStyle = Literal["slow_cooker", "pressure_cooker", "make_ahead", "quick", "freezer"]
DishType = Literal[
    "soup", "salad", "bread", "dessert", "cookies", "breakfast", "pasta", "rice",
    "poultry", "meat", "seafood", "veg", "sauce", "drink", "default",
]


def clean_dish_type(value: object, *, keep_default: bool = False) -> str | None:
    """A value from the 15 sticker kinds, or None. The AI answering "default" means "no idea",
    so it is dropped (None) and tags / title keywords get to decide; a person explicitly choosing
    the generic sticker is kept (keep_default=True)."""
    if not isinstance(value, str):
        return None
    kind = value.strip().lower()
    if kind not in DISH_TYPES or (kind == "default" and not keep_default):
        return None
    return kind


IMAGE_URL_MAX_CHARS = 2048
# Derived at read time from image_key / image_url; never written to a recipe store.
DERIVED_FIELDS = {"image", "thumb", "planning", "servings_are_people"}


def clean_image_url(value: object) -> str | None:
    """An external image link we are willing to render: https only, bounded length.
    A plain http link is upgraded to https (browsers block mixed content anyway); the UI
    falls back to a placeholder if that host doesn't serve https."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if url.lower().startswith("http://"):
        url = "https://" + url[len("http://") :]
    if not url.lower().startswith("https://") or len(url) > IMAGE_URL_MAX_CHARS or any(c.isspace() for c in url):
        return None
    return url


def image_api_path(image_key: str, variant: str) -> str:
    """Where the (authenticated) API serves an uploaded photo. See recipes/images.py."""
    return f"/api/recipe-images/{image_key}/{variant}"


class DerivedFrom(BaseModel):
    """Link from a personal copy back to the Thyme-library recipe it was made from."""

    owner: Literal["shared"] = "shared"
    recipe_id: str


class Recipe(BaseModel):
    user_id: str
    recipe_id: str
    source: RecipeSource
    title: str
    raw_text: str = ""
    difficulty: Difficulty | None = None
    total_time_minutes: int | None = None
    servings: int | None = None
    # The yield as written ("24 squares", "serves 4-6") when the serving count came from it; lets us tell a
    # count of people from a count of cookies (see servings.py).
    yield_text: str | None = Field(default=None, max_length=120)
    cuisine: str | None = None
    tags: list[str] = Field(default_factory=list)
    ingredient_keywords: list[str] = Field(default_factory=list)
    # Optional / usually empty — kept for backward compatibility with stored items
    ingredients: list[Ingredient] = Field(default_factory=list)
    # Resolved ids (deduped) for main ingredients and their explicit
    # alternatives, plus the allergen union read off the catalog/rules.
    ingredient_ids: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    needs_check: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    source_url: str | None = None
    # Site/blog the recipe came from (Thyme library: the catalog's source_name), for attribution.
    source_name: str | None = None
    source_doc: str | None = None
    source_page_start: int | None = None
    source_page_end: int | None = None
    derived_from: DerivedFrom | None = None
    # Photo: image_url is an external link (web import, catalog); image_key is OUR stored
    # upload ("<user>/<recipe>/<version>"). `image` / `thumb` below pick the right one.
    image_url: str | None = None
    image_key: str | None = None
    # Which sticker the recipe gets when it has no photo. dish_type is the AI's judgment at import;
    # dish_type_user is the person's own choice and always wins (clearing it returns to automatic).
    dish_type: str | None = None
    dish_type_user: str | None = None
    # Planning info for busy days (see prep_style.py). None = not stored; derive when needed.
    # prep_styles is a subset of slow_cooker / pressure_cooker / make_ahead / quick / freezer.
    hands_on_minutes: int | None = Field(default=None, ge=1, le=24 * 60)
    prep_styles: list[str] | None = None
    # Set only on Thyme-library recipes: which catalog version wrote them (see seed_import).
    catalog_version: int | None = None
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    @field_validator("dish_type", mode="before")
    @classmethod
    def _check_dish_type(cls, value: object) -> str | None:
        return clean_dish_type(value)

    @field_validator("dish_type_user", mode="before")
    @classmethod
    def _check_dish_type_user(cls, value: object) -> str | None:
        return clean_dish_type(value, keep_default=True)

    @field_validator("image_url", mode="before")
    @classmethod
    def _check_image_url(cls, value: object) -> str | None:
        return clean_image_url(value)

    @field_validator("prep_styles", mode="before")
    @classmethod
    def _check_prep_styles(cls, value: object) -> list[str] | None:
        if value is None:
            return None
        from app.modules.recipes.prep_style import clean_styles

        return clean_styles(value)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def servings_are_people(self) -> bool:
        """False when `servings` came from a yield like "24 cookies": it must not be scaled by household size."""
        from app.modules.recipes.servings import yield_is_people

        return yield_is_people(self.yield_text)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def planning(self) -> dict:
        """What the planner will use: the stored styles / hands-on minutes, or derived ones (automatic)."""
        from app.modules.recipes.prep_style import effective

        info = effective(self)
        return {"prep_styles": info.prep_styles, "hands_on_minutes": info.hands_on_minutes, "automatic": self.prep_styles is None}

    @computed_field  # type: ignore[prop-decorator]
    @property
    def image(self) -> str | None:
        """The one image URL the frontend shows (display size)."""
        return image_api_path(self.image_key, "display") if self.image_key else self.image_url

    @computed_field  # type: ignore[prop-decorator]
    @property
    def thumb(self) -> str | None:
        """Small version for cards."""
        return image_api_path(self.image_key, "thumb") if self.image_key else self.image_url

    def embed_text(self) -> str:
        """Text used for semantic indexing — title + raw body + keywords."""
        parts = [
            self.title,
            self.raw_text,
            " ".join(self.ingredient_keywords),
            " ".join(self.tags),
            self.cuisine or "",
            self.difficulty or "",
        ]
        return "\n".join(p for p in parts if p).strip() or self.title

    def filter_blob(self) -> str:
        """Lowercased text used for include/exclude matching."""
        return " ".join(
            [
                self.title,
                self.raw_text,
                " ".join(self.ingredient_keywords),
                " ".join(i.name for i in self.ingredients),
            ]
        ).lower()

    def summary(self) -> RecipeSummary:
        preview = (self.raw_text or "").strip().replace("\n", " ")
        if len(preview) > 160:
            preview = preview[:157] + "…"
        return RecipeSummary(
            recipe_id=self.recipe_id,
            title=self.title,
            source=self.source,
            difficulty=self.difficulty,
            total_time_minutes=self.total_time_minutes,
            cuisine=self.cuisine,
            ingredient_keywords=list(self.ingredient_keywords),
            allergens=list(self.allergens),
            preview=preview,
            source_doc=self.source_doc,
            source_url=self.source_url,
            source_page_start=self.source_page_start,
            source_page_end=self.source_page_end,
            derived_from=self.derived_from.recipe_id if self.derived_from else None,
            tags=list(self.tags),
            dish_type=self.dish_type,
            dish_type_user=self.dish_type_user,
            image_url=self.image_url,
            image_key=self.image_key,
            image=self.image,
            thumb=self.thumb,
        )


class RecipeSummary(BaseModel):
    recipe_id: str
    title: str
    source: RecipeSource
    difficulty: Difficulty | None = None
    total_time_minutes: int | None = None
    cuisine: str | None = None
    ingredient_keywords: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    preview: str = ""
    source_doc: str | None = None
    source_url: str | None = None
    source_page_start: int | None = None
    source_page_end: int | None = None
    # Thyme-library recipe id this personal copy was made from, if any.
    derived_from: str | None = None
    tags: list[str] = Field(default_factory=list)  # includes the catalog meal types (placeholder pictures)
    dish_type: str | None = None
    dish_type_user: str | None = None
    image_url: str | None = None
    image_key: str | None = None
    image: str | None = None  # effective display URL
    thumb: str | None = None  # effective card-size URL


class RecipeSegment(BaseModel):
    """Verbatim segment sliced from source text — never LLM-rewritten."""

    title: str
    raw_text: str
    ingredient_lines: list[str] = Field(default_factory=list)
    step_lines: list[str] = Field(default_factory=list)
    source_page_start: int | None = None
    source_page_end: int | None = None


class RecipeLocator(BaseModel):
    """Tiny LLM output: where a recipe starts in the source text."""

    title: str
    start_hint: str = ""


class RecipeLocatorBatch(BaseModel):
    recipes: list[RecipeLocator] = Field(default_factory=list)


class RecipeSegmentBatch(BaseModel):
    """Legacy shape — prefer RecipeLocatorBatch for new segment calls."""

    recipes: list[RecipeSegment] = Field(default_factory=list)


class IngredientAlternativeDraft(BaseModel):
    name: str
    quantity: str | None = None
    unit: str | None = None


class LlmIngredient(BaseModel):
    """AI normalization output. IDs, catalog categories, and allergens are
    resolved or validated in code after the model returns this draft."""

    name: str
    quantity: str | None = None
    unit: str | None = None
    alternate_quantity: str | None = None
    alternate_unit: str | None = None
    preparation: str | None = None
    category: str | None = None
    alternatives: list[IngredientAlternativeDraft] = Field(default_factory=list)


class LlmIngredientBatch(BaseModel):
    ingredients: list[LlmIngredient] = Field(default_factory=list)


class WebRecipeClean(BaseModel):
    """Structured LLM output for noisy web recipe pages (Lab3-style)."""

    title: str = ""
    ingredients: list[LlmIngredient] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    difficulty: Difficulty = "medium"
    total_time_minutes: int = 30
    servings: int = 4
    cuisine: str = "general"
    ingredient_keywords: list[str] = Field(default_factory=list)


class RecipeMetadata(BaseModel):
    """Filter/cook columns derived from raw text — never rewrites body text."""

    difficulty: Difficulty | None = None
    total_time_minutes: int | None = None
    servings: int | None = None
    cuisine: str | None = None
    dish_type: str | None = None
    yield_text: str | None = None
    prep_styles: list[str] | None = None  # the AI's suggestion (validated); merged with the rules in prep_style.py
    hands_on_minutes: int | None = None
    ingredient_keywords: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    ingredients: list[Ingredient] = Field(default_factory=list)
    ingredient_ids: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    needs_check: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)


class UploadResponse(BaseModel):
    uploaded: int
    recipes: list[RecipeSummary]


class RecipeListResponse(BaseModel):
    recipes: list[RecipeSummary]


class RecipeUpdate(BaseModel):
    """Partial update for a library recipe. Omitted fields are left unchanged."""

    title: str | None = None
    raw_text: str | None = None
    difficulty: Difficulty | None = None
    total_time_minutes: int | None = Field(default=None, ge=0, le=24 * 60)
    servings: int | None = Field(default=None, ge=1, le=48)
    cuisine: str | None = None
    tags: list[str] | None = None
    ingredient_keywords: list[str] | None = None
    ingredients: list[Ingredient] | None = None
    steps: list[str] | None = None
    source_url: str | None = None
    # My own choice of illustration; send null to go back to automatic. (The AI's dish_type is
    # never settable from here.)
    dish_type_user: DishType | None = None
    # How the recipe can be prepared (see prep_style.py). [] = none apply; null = go back to automatic.
    prep_styles: list[PrepStyle] | None = None
    hands_on_minutes: int | None = Field(default=None, ge=1, le=24 * 60)


class RecipeAssistInput(BaseModel):
    """Recipe payload for single-shot helpers (works for library + web previews)."""

    title: str
    raw_text: str = ""
    ingredients: list[Ingredient] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    servings: int | None = None
    cuisine: str | None = None
    difficulty: Difficulty | None = None


class SummarizeOut(BaseModel):
    summary: str


class SummarizeResponse(BaseModel):
    summary: str


class SuggestSideOut(BaseModel):
    sides: list[str] = Field(default_factory=list)
    notes: str = ""


class SuggestSideResponse(BaseModel):
    sides: list[str]
    notes: str = ""


class ScaleServingsRequest(RecipeAssistInput):
    target_servings: int = Field(default=4, ge=1, le=48)


class ScaleServingsOut(BaseModel):
    ingredients: list[Ingredient] = Field(default_factory=list)
    notes: str = ""


class ScaleServingsResponse(BaseModel):
    target_servings: int
    ingredients: list[Ingredient]
    notes: str = ""
