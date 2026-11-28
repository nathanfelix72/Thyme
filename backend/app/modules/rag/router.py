"""RAG chatbot API stubs.

Next sprint: chat that retrieves from user-uploaded recipes.
LLM calls should go through shared.llm + settings BYOK (see /api/settings).
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.modules.rag.find import run_find
from app.modules.shared.auth import get_current_user_id
from app.modules.shared.schemas import StubStatus

router = APIRouter(prefix="/api/rag", tags=["rag"])


class ChatRequest(BaseModel):
    message: str


class FindRequest(BaseModel):
    question: str


class FindCandidate(BaseModel):
    id: str
    title: str
    total_time_minutes: int | None
    servings: int | None
    unverified_line_count: int


class FindPick(BaseModel):
    recipe_id: str
    reason: str


class FindResponse(BaseModel):
    total: int
    after_filter: int
    after_cap: int
    candidates: list[FindCandidate]
    picks: list[FindPick]
    pick_path: str
    filter_stats: dict[str, int]
    timings_seconds: dict[str, float]
    provider: str
    model: str | None


@router.get("", response_model=StubStatus)
def rag_root() -> StubStatus:
    return StubStatus(
        module="rag",
        detail="RAG chat + retrieval endpoints will live here.",
    )


@router.post("/chat", response_model=StubStatus)
def chat(
    _body: ChatRequest,
    _user_id: str = Depends(get_current_user_id),
) -> StubStatus:
    # TODO: load user settings → build_chat_model → retrieve recipes → answer
    return StubStatus(
        module="rag",
        detail="TODO: retrieve matching recipes and answer in plain language.",
    )


@router.post("/find", response_model=FindResponse)
def find(
    body: FindRequest,
    _user_id: str = Depends(get_current_user_id),
) -> FindResponse:
    # POC default: always ollama. Real version should pull provider/key from
    # this user's saved settings (see /api/settings), same as /chat will.
    result = run_find(body.question)
    return FindResponse(
        total=result.total,
        after_filter=result.after_filter,
        after_cap=result.after_cap,
        candidates=[
            FindCandidate(
                id=r.id,
                title=r.title,
                total_time_minutes=r.total_time_minutes,
                servings=r.servings,
                unverified_line_count=r.unverified_line_count,
            )
            for r in result.candidates
        ],
        picks=[FindPick(recipe_id=p.recipe_id, reason=p.reason) for p in result.picks],
        pick_path=result.pick_path,
        filter_stats=result.filter_stats,
        timings_seconds=result.timings_seconds,
        provider=result.provider,
        model=result.model,
    )


@router.post("/index", response_model=StubStatus)
def index_recipe() -> StubStatus:
    return StubStatus(
        module="rag",
        detail="TODO: embed + index a stored recipe for retrieval.",
    )

