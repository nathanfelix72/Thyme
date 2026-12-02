"""Smart import API: /api/recipes/smart-import. Registered before the recipes router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.modules.recipes import smart_import as si
from app.modules.shared.auth import get_current_user_id

router = APIRouter(prefix="/api/recipes/smart-import", tags=["smart-import"])


class StartResponse(BaseModel):
    job_id: str
    files_total: int
    skipped: list[dict[str, str]]


class ItemOut(BaseModel):
    id: str
    title: str
    source_file: str
    tags: list[str]
    folder_tags: list[str]
    ingredient_count: int
    warnings: list[str]
    selected: bool
    duplicate_kind: str | None = None
    duplicate_of: str | None = None
    committed: bool = False


class JobOut(BaseModel):
    job_id: str
    status: str
    percent: int
    files_total: int
    files_done: int
    current_file: str | None
    eta_seconds: int | None
    events: list[dict]
    next_after: int
    items: list[ItemOut] = Field(default_factory=list)
    skipped: list[dict[str, str]] = Field(default_factory=list)
    failed: list[dict[str, str]] = Field(default_factory=list)
    error: str | None = None


class ItemDetail(BaseModel):
    id: str
    raw_text: str


class SelectionIn(BaseModel):
    id: str
    title: str | None = None
    tags: list[str] | None = None


class CommitIn(BaseModel):
    items: list[SelectionIn]


class CommitOut(BaseModel):
    imported: list[dict[str, str]]
    failed: list[dict[str, str]]
    not_selected: int
    skipped: list[dict[str, str]]


def _skipped(rows: list[si.Skipped]) -> list[dict[str, str]]:
    return [{"path": r.path, "reason": r.reason} for r in rows]


def _job_or_404(job_id: str, user_id: str) -> si.Job:
    job = si.get_job(job_id, user_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Import not found (it may have expired).")
    return job


async def _read_capped(upload: UploadFile, budget: int) -> bytes:
    data = await upload.read(budget + 1)
    if len(data) > budget:
        raise HTTPException(status_code=413, detail="Upload is larger than 50 MB. Split it into smaller zips.")
    return data


@router.post("", response_model=StartResponse)
async def start_import(
    files: list[UploadFile] = File(...),
    user_id: str = Depends(get_current_user_id),
) -> StartResponse:
    uploads: list[tuple[str, bytes]] = []
    remaining = si.MAX_REQUEST_BYTES
    for upload in files:
        data = await _read_capped(upload, remaining)
        remaining -= len(data)
        uploads.append((upload.filename or "upload", data))
    try:
        sources, skipped = await run_in_threadpool(si.collect_sources, uploads)
        job = si.start_job(user_id, sources, skipped)
    except si.SmartImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return StartResponse(job_id=job.id, files_total=job.files_total, skipped=_skipped(skipped))


@router.get("/{job_id}", response_model=JobOut)
def job_status(
    job_id: str,
    after: int = Query(default=-1),
    user_id: str = Depends(get_current_user_id),
) -> JobOut:
    job = _job_or_404(job_id, user_id)
    with job.lock:
        events = [e for e in job.events if e["n"] > after]
        next_after = job.events[-1]["n"] if job.events else after
    finished = job.status != "running"
    return JobOut(
        job_id=job.id,
        status=job.status,
        percent=job.percent(),
        files_total=job.files_total,
        files_done=job.files_done,
        current_file=job.current_file,
        eta_seconds=job.eta_seconds(),
        events=events,
        next_after=next_after,
        items=[
            ItemOut(
                id=i.id,
                title=i.title,
                source_file=i.source_file,
                tags=i.recipe.tags,
                folder_tags=i.folder_tags,
                ingredient_count=len(i.recipe.ingredients),
                warnings=i.warnings,
                selected=i.selected,
                duplicate_kind=i.duplicate_kind,
                duplicate_of=i.duplicate_of,
                committed=i.committed,
            )
            for i in job.items
        ]
        if finished
        else [],
        skipped=_skipped(job.skipped),
        failed=_skipped(job.failed),
        error=job.error,
    )


@router.get("/{job_id}/items/{item_id}", response_model=ItemDetail)
def item_detail(job_id: str, item_id: str, user_id: str = Depends(get_current_user_id)) -> ItemDetail:
    job = _job_or_404(job_id, user_id)
    item = next((i for i in job.items if i.id == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Recipe not found in this import.")
    return ItemDetail(id=item.id, raw_text=item.recipe.raw_text)


@router.post("/{job_id}/commit", response_model=CommitOut)
async def commit_import(
    job_id: str,
    body: CommitIn,
    user_id: str = Depends(get_current_user_id),
) -> CommitOut:
    job = _job_or_404(job_id, user_id)
    try:
        result = await run_in_threadpool(si.commit, job, [s.model_dump() for s in body.items])
    except si.SmartImportError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return CommitOut(
        imported=result.imported,
        failed=result.failed,
        not_selected=result.not_selected,
        skipped=_skipped([*job.skipped, *job.failed]),
    )


@router.delete("/{job_id}")
def cancel_or_discard(job_id: str, user_id: str = Depends(get_current_user_id)) -> dict[str, bool]:
    si.discard_job(_job_or_404(job_id, user_id))
    return {"ok": True}
