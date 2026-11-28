"""Recipe upload / storage API stubs.

Next sprint: users upload their own recipes into a DB used as RAG source.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.modules.recipes.extract_preview import run_preview
from app.modules.settings.store import get_store
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.llm import build_chat_model
from app.modules.shared.schemas import StubStatus

router = APIRouter(prefix="/api/recipes", tags=["recipes"])

_MODEL_NAMES = {
    "ollama": None,  # filled in from the user's saved ollama_model
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-4-5",
}


class ExtractPreviewRequest(BaseModel):
    text: str


@router.post("/extract-preview")
def extract_preview(
    body: ExtractPreviewRequest,
    user_id: str = Depends(get_current_user_id),
) -> dict[str, Any]:
    """Demo-only: extracts one pasted recipe and returns the LLM output plus
    the code-built record, step by step. Never saves anything."""
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="Paste some recipe text first.")

    settings = get_store().get(user_id)
    try:
        llm = build_chat_model(
            settings.provider,
            openai_api_key=settings.openai_api_key,
            anthropic_api_key=settings.anthropic_api_key,
            ollama_model=settings.ollama_model,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    model_name = settings.ollama_model if settings.provider == "ollama" else _MODEL_NAMES[settings.provider]

    try:
        return run_preview(body.text, llm, provider=settings.provider, model_name=model_name)
    except Exception as exc:  # noqa: BLE001 — surface provider/model errors to the UI
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("", response_model=StubStatus)
def recipes_root() -> StubStatus:
    return StubStatus(
        module="recipes",
        detail="Recipe CRUD / upload endpoints will live here.",
    )


@router.post("/upload", response_model=StubStatus)
def upload_recipe() -> StubStatus:
    # TODO: accept file or JSON → RecipeStore.create → trigger rag indexing
    return StubStatus(
        module="recipes",
        detail="TODO: upload recipe → store in DB → index for RAG.",
    )


@router.get("/list", response_model=StubStatus)
def list_recipes() -> StubStatus:
    return StubStatus(
        module="recipes",
        detail="TODO: list stored recipes.",
    )
