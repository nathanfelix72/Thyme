"""Smart import API: /api/recipes/smart-import. Registered before the recipes router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.modules.recipes import input_detect
from app.modules.recipes import smart_import as si
from app.modules.recipes.schemas import Recipe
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
    image_url: str | None = None  # the page's / JSON-LD's picture, as a link ("Use this image")
    dish_type: str | None = None  # the AI's pick, so the review can show the right placeholder sticker
    source_kind: str = "file"  # file | url | text
    structured: bool = False  # "Structured recipe — no AI needed"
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
    recipe: Recipe


class SelectionIn(BaseModel):
    id: str
    title: str | None = None
    tags: list[str] | None = None
    use_image: bool = True  # unchecked "Use this image" sends false
    recipe: Recipe | None = None


class CommitIn(BaseModel):
    items: list[SelectionIn]


class CommitOut(BaseModel):
    imported: list[dict[str, Any]]  # id, title, recipe_id, needs_check (ingredient lines to fix)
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


class DriveNotConnected(Exception):
    """The input has a Google Drive link but Drive isn't connected (or its access expired)."""


SOCIAL_REASON = f"skipped ({input_detect.SOCIAL_MESSAGE})"


def _collect_drive(user_id: str, links: list[str], sources: list[si.SourceFile], skipped: list[si.Skipped]) -> None:
    """Drive links -> source files (downloads happen later, inside the job)."""
    from app.modules.drive import access, walker
    from app.modules.drive.client import DriveClient, DriveError
    from app.modules.drive.links import BadDriveLink, parse_drive_link

    session = access.resolve(user_id)
    if session is None:
        raise DriveNotConnected("Connect Google Drive to import from this link.")
    client = DriveClient(session.access_token)
    for link in links:
        try:
            file_id = parse_drive_link(link)
        except BadDriveLink as exc:
            skipped.append(si.Skipped(link, f"skipped ({exc})"))
            continue
        try:
            found, not_taken, _name = walker.collect(client, walker.get_item(client, file_id))
        except DriveError as exc:
            if exc.code == "reconnect":
                raise DriveNotConnected(str(exc)) from exc
            skipped.append(si.Skipped(link, f"skipped ({exc})"))
            continue
        sources.extend(found)
        skipped.extend(not_taken)


def _build_sources(
    user_id: str, uploads: list[tuple[str, bytes]], text: str, detection: input_detect.Detection
) -> tuple[list[si.SourceFile], list[si.Skipped]]:
    """Everything the person gave (files, links, pasted text/JSON) -> job sources + a skipped report."""
    sources, skipped = si.collect_sources(uploads) if uploads else ([], [])
    if detection.kind == "links":
        web = list(dict.fromkeys(detection.web))
        if len(web) > input_detect.MAX_URLS:
            raise si.SmartImportError(f"That is {len(web)} links; the limit is {input_detect.MAX_URLS} per import.")
        sources.extend(si.SourceFile(url, b"", kind="url") for url in web)
        skipped.extend(si.Skipped(url, SOCIAL_REASON) for url in dict.fromkeys(detection.social))
        if detection.drive:
            _collect_drive(user_id, list(dict.fromkeys(detection.drive)), sources, skipped)
    elif detection.kind == "json":
        sources.append(si.SourceFile("Pasted JSON.json", text.strip().encode("utf-8")))  # the .json converter handles it
    elif detection.kind == "text":
        sources.append(si.SourceFile("Pasted recipe", text.strip().encode("utf-8"), kind="text"))
    if len(sources) > si.MAX_FILES:
        raise si.SmartImportError(f"That is {len(sources)} items; the limit is {si.MAX_FILES} per import.")
    return sources, skipped


@router.post("", response_model=StartResponse)
async def start_import(
    files: list[UploadFile] | None = File(default=None),
    text: str = Form(default=""),
    input_kind: str = Form(default=""),  # the person's correction of what the text is: web | drive | text
    user_id: str = Depends(get_current_user_id),
) -> StartResponse | JSONResponse:
    """Start ONE import job from any mix of files, web links, Drive links and pasted text/JSON.
    (Callers that send only `files` behave exactly as before.) Nothing is saved until commit."""
    uploads: list[tuple[str, bytes]] = []
    remaining = si.MAX_REQUEST_BYTES
    for upload in files or []:
        data = await _read_capped(upload, remaining)
        remaining -= len(data)
        uploads.append((upload.filename or "upload", data))
    if len(text.encode("utf-8")) > si.MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="That pasted text is larger than 10 MB.")
    detection = input_detect.classify_input(text, input_kind if input_kind in input_detect.OVERRIDES else None)
    try:
        sources, skipped = await run_in_threadpool(_build_sources, user_id, uploads, text, detection)
        job = si.start_job(user_id, sources, skipped)
    except DriveNotConnected as exc:
        # The UI shows its Connect Google Drive button when it sees this code.
        return JSONResponse(status_code=403, content={"detail": str(exc), "code": "drive_not_connected"})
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
                image_url=i.image_url,
                dish_type=i.recipe.dish_type,
                source_kind=i.source_kind,
                structured=i.structured,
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
    return ItemDetail(id=item.id, raw_text=item.recipe.raw_text, recipe=item.recipe)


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
