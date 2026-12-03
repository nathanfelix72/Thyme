"""Smart import: many files / a zip -> reviewable recipes -> save only on confirm.

Flow: collect_sources() (safe zip walking) -> background job parses each file with
the normal pipeline (service.ingest_lines, persist=False) -> review items with
duplicate labels -> commit() saves the chosen ones to the caller's PERSONAL library.
Nothing is written to the store or the search index before commit().
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from io import BytesIO
from typing import Any, Callable

from app.modules.ingredients.schemas import IngredientEntry

from app.modules.recipes import converters
from app.modules.recipes.converters import ConversionError
from app.modules.recipes.schemas import Ingredient, LlmIngredient, Recipe
from app.modules.recipes.store import RecipeStore, get_recipe_store

logger = logging.getLogger("thyme")

# ---- limits (one place) ---------------------------------------------------
MAX_REQUEST_BYTES = 50 * 1024 * 1024  # all uploaded files together (and the zip itself)
MAX_FILE_BYTES = 10 * 1024 * 1024  # any single file, zipped or not
MAX_FILES = 200  # importable files per job
MAX_ZIP_ENTRIES = 2000  # entries we are willing to even look at
MAX_TOTAL_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
SUSPICIOUS_RATIO = 100  # uncompressed:compressed, only for entries over RATIO_MIN_BYTES
RATIO_MIN_BYTES = 1024 * 1024
MAX_TAGS_FROM_FOLDERS = 5
MAX_TAG_CHARS = 40
JOB_TTL_SECONDS = 60 * 60
MAX_JOBS = 50
MAX_EVENTS = 500

# ---- duplicate detection --------------------------------------------------
TITLE_SIMILAR = 0.85
TITLE_RELATED = 0.6
INGREDIENT_OVERLAP = 0.8

_JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
_TITLE_NOISE = {"recipe", "recipes", "the", "a", "an", "s"}


class SmartImportError(ValueError):
    """Rejects a whole import; the message is safe to show to the user."""


class SourceLoadError(ValueError):
    """A file could not be fetched (e.g. a Drive download); the message is shown to the user."""


@dataclass
class SourceFile:
    path: str  # display path inside the zip, e.g. "Dinners/Shepherd's Pie.docx"
    data: "bytes | Callable[[], bytes]"  # bytes, or a loader run inside the job (Drive downloads)
    tags: list[str] = field(default_factory=list)
    # "file": converters; "url": a recipe web page, fetched inside the job (path is the URL);
    # "text": pasted recipe text (data is the text, path is a display name).
    kind: str = "file"

    def load(self) -> bytes:
        return self.data() if callable(self.data) else self.data

    @property
    def basename(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass
class Skipped:
    path: str
    reason: str


# ---- collecting files -----------------------------------------------------


def _clean_parts(name: str) -> list[str] | None:
    """Path parts of a zip entry, or None if the path is unsafe. Never touches disk."""
    name = name.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return None
    parts = name.split("/")
    if any(part == ".." for part in parts):
        return None
    return [part.strip() for part in parts if part.strip() not in ("", ".")]


def _is_junk(parts: list[str]) -> bool:
    if any(part == "__MACOSX" or part.startswith(".") for part in parts):
        return True
    base = parts[-1].lower()
    return base in _JUNK_NAMES or base.startswith("~$")


def _folder_tag(name: str) -> str:
    tag = re.sub(r"[^a-z0-9&' \-]+", " ", name.lower())
    return re.sub(r"\s+", " ", tag).strip()[:MAX_TAG_CHARS].strip()


def folder_tags(folders: list[str]) -> list[str]:
    tags: list[str] = []
    for folder in folders:
        tag = _folder_tag(folder)
        if tag and tag not in tags:
            tags.append(tag)
    return tags[:MAX_TAGS_FROM_FOLDERS]


def walk_zip(data: bytes) -> tuple[list[SourceFile], list[Skipped]]:
    """Read supported files out of a zip, entirely in memory."""
    if len(data) > MAX_REQUEST_BYTES:
        raise SmartImportError("That zip is larger than 50 MB. Split it into smaller zips.")
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise SmartImportError("That file is not a valid zip.") from exc

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_ENTRIES:
            raise SmartImportError(f"That zip has {len(infos):,} entries; the limit is {MAX_ZIP_ENTRIES:,}.")

        skipped: list[Skipped] = []
        entries: list[tuple[zipfile.ZipInfo, list[str]]] = []
        for info in infos:
            parts = _clean_parts(info.filename)
            if parts is None:
                skipped.append(Skipped(info.filename, "skipped (unsafe path)"))
                continue
            if not parts or _is_junk(parts):
                continue
            entries.append((info, parts))

        # Drive wraps a download in one top-level folder: it is not a tag. Only drop it when
        # there are subfolders under it; a lone "Dinners/" holding files directly is a real tag.
        if entries and all(len(parts) >= 2 for _, parts in entries):
            roots = {parts[0] for _, parts in entries}
            if len(roots) == 1 and any(len(parts) >= 3 for _, parts in entries):
                entries = [(info, parts[1:]) for info, parts in entries]

        importable = [
            (info, parts)
            for info, parts in entries
            if converters.extension(parts[-1]) in converters.SUPPORTED_EXTS and not info.flag_bits & 0x1
        ]
        if len(importable) > MAX_FILES:
            raise SmartImportError(
                f"That zip has {len(importable)} importable files; the limit is {MAX_FILES}. "
                "Split it into smaller zips."
            )
        declared_total = sum(info.file_size for info, _ in importable)
        if declared_total > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise SmartImportError("That zip is too large once unpacked (limit 200 MB).")

        sources: list[SourceFile] = []
        read_total = 0
        for info, parts in entries:
            path = "/".join(parts)
            ext = converters.extension(parts[-1])
            if ext == ".zip":
                skipped.append(Skipped(path, "skipped (nested zip)"))
            elif ext in converters.IMAGE_EXTS:
                skipped.append(Skipped(path, converters.PHOTO_REASON))
            elif ext not in converters.SUPPORTED_EXTS:
                skipped.append(Skipped(path, "skipped (unsupported type)"))
            elif info.flag_bits & 0x1:
                skipped.append(Skipped(path, "skipped (password-protected)"))
            elif info.file_size > MAX_FILE_BYTES:
                skipped.append(Skipped(path, "skipped (file over 10 MB)"))
            elif (
                info.file_size > RATIO_MIN_BYTES
                and info.compress_size > 0
                and info.file_size / info.compress_size > SUSPICIOUS_RATIO
            ):
                skipped.append(Skipped(path, "skipped (suspicious compression ratio)"))
            else:
                try:
                    with zf.open(info) as fh:
                        blob = fh.read(MAX_FILE_BYTES + 1)  # trust bytes read, not the header
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
                    skipped.append(Skipped(path, "skipped (unreadable)"))
                    continue
                if len(blob) > MAX_FILE_BYTES:
                    skipped.append(Skipped(path, "skipped (file over 10 MB)"))
                    continue
                read_total += len(blob)
                if read_total > MAX_TOTAL_UNCOMPRESSED_BYTES:
                    raise SmartImportError("That zip is too large once unpacked (limit 200 MB).")
                sources.append(SourceFile(path, blob, folder_tags(parts[:-1])))
    return sources, skipped


def collect_sources(uploads: list[tuple[str, bytes]]) -> tuple[list[SourceFile], list[Skipped]]:
    """Uploaded (filename, bytes) pairs -> source files + skipped report."""
    sources: list[SourceFile] = []
    skipped: list[Skipped] = []
    for filename, data in uploads:
        base = (filename or "upload").replace("\\", "/").rsplit("/", 1)[-1] or "upload"
        ext = converters.extension(base)
        if ext == ".zip":
            found, not_taken = walk_zip(data)
            sources.extend(found)
            skipped.extend(not_taken)
        elif ext in converters.IMAGE_EXTS:
            skipped.append(Skipped(base, converters.PHOTO_REASON))
        elif ext not in converters.SUPPORTED_EXTS:
            skipped.append(Skipped(base, "skipped (unsupported type)"))
        elif len(data) > MAX_FILE_BYTES:
            skipped.append(Skipped(base, "skipped (file over 10 MB)"))
        else:
            sources.append(SourceFile(base, data))
    if len(sources) > MAX_FILES:
        raise SmartImportError(f"That is {len(sources)} files; the limit is {MAX_FILES} per import.")
    return sources, skipped


# ---- duplicates -----------------------------------------------------------


def normalize_title(title: str) -> str:
    text = re.sub(r"\.(docx|xlsx|csv|pdf|txt|md)$", "", title.strip().lower())
    words = re.sub(r"[^a-z0-9]+", " ", text).split()
    return " ".join(w for w in words if w not in _TITLE_NOISE)


def is_duplicate(
    title_a: str, ids_a: list[str] | set[str], title_b: str, ids_b: list[str] | set[str]
) -> bool:
    a, b = normalize_title(title_a), normalize_title(title_b)
    if not a or not b:
        return False
    similarity = 1.0 if a == b else SequenceMatcher(None, a, b).ratio()
    if similarity >= TITLE_SIMILAR:
        return True
    if similarity >= TITLE_RELATED and len(ids_a) >= 3 and len(ids_b) >= 3:
        union = set(ids_a) | set(ids_b)
        return len(set(ids_a) & set(ids_b)) / len(union) >= INGREDIENT_OVERLAP
    return False


# ---- jobs -----------------------------------------------------------------


@dataclass
class ImportItem:
    id: str
    recipe: Recipe
    source_file: str
    folder_tags: list[str]
    warnings: list[str]
    selected: bool = True
    duplicate_kind: str | None = None  # "import" | "library"
    duplicate_of: str | None = None
    committed: bool = False
    source_kind: str = "file"
    structured: bool = False  # built straight from a schema.org Recipe: no AI was used

    @property
    def title(self) -> str:
        return self.recipe.title

    @property
    def image_url(self) -> str | None:
        return self.recipe.image_url  # a link only (JSON-LD / the page), never a copy


@dataclass
class Job:
    id: str
    user_id: str
    files_total: int
    skipped: list[Skipped]
    status: str = "running"  # running | done | cancelled | error
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    files_done: int = 0
    current_file: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    items: list[ImportItem] = field(default_factory=list)
    failed: list[Skipped] = field(default_factory=list)
    error: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def eta_seconds(self) -> int | None:
        """Rough time left, once at least one file has finished."""
        if self.status != "running" or self.files_done < 1 or self.started is None:
            return None
        per_file = (time.time() - self.started) / self.files_done
        return max(0, round(per_file * (self.files_total - self.files_done)))

    def percent(self) -> int:
        if self.status == "done":
            return 100
        return int(100 * self.files_done / self.files_total) if self.files_total else 100

    def add_event(self, event: dict[str, Any]) -> None:
        with self.lock:
            self.events.append({**event, "n": len(self.events)})
            if len(self.events) > MAX_EVENTS:
                del self.events[: len(self.events) - MAX_EVENTS]


_JOBS: dict[str, Job] = {}
_JOBS_LOCK = threading.Lock()


def _purge_locked() -> None:
    now = time.time()
    for job_id in [j for j, job in _JOBS.items() if now - (job.finished or job.created) > JOB_TTL_SECONDS and job.status != "running"]:
        del _JOBS[job_id]
    while len(_JOBS) > MAX_JOBS:
        oldest = min((j for j in _JOBS.values() if j.status != "running"), key=lambda j: j.created, default=None)
        if oldest is None:
            break
        del _JOBS[oldest.id]


def get_job(job_id: str, user_id: str) -> Job | None:
    with _JOBS_LOCK:
        _purge_locked()
        job = _JOBS.get(job_id)
    return job if job and job.user_id == user_id else None


def active_job(user_id: str) -> Job | None:
    with _JOBS_LOCK:
        return next((j for j in _JOBS.values() if j.user_id == user_id and j.status == "running"), None)


def discard_job(job: Job) -> None:
    job.cancel.set()
    with _JOBS_LOCK:
        if job.status != "running":
            _JOBS.pop(job.id, None)


def _warnings(recipe: Recipe) -> list[str]:
    out: list[str] = []
    if not recipe.ingredients:
        out.append("no ingredients found")
    unresolved = [i for i in recipe.ingredients if not i.ingredient_id]
    n = max(len(recipe.needs_check), len(unresolved))
    if n:
        out.append(f"{n} ingredient line{'s' if n != 1 else ''} to check (saved flagged)")
    if recipe.servings is None:
        out.append("no servings")
    if recipe.total_time_minutes is None:
        out.append("no time")
    return out


def _repair_listed_ingredients(recipe: Recipe) -> Recipe:
    """Promote mistakenly nested alternatives that are separate source lines.

    URL/file imports pass through normalize_document, not the newer metadata
    enrichment helper. Run this at the smart-import boundary, where the exact
    source text and final parsed recipe are both available before preview.
    """
    from app.modules.recipes.normalize import (
        _ingredient_line_identity,
        _promote_standalone_alternatives,
        _slice_ingredient_lines,
    )

    source_lines = _slice_ingredient_lines(recipe.raw_text)
    if not source_lines or not recipe.ingredients:
        return recipe

    main_by_identity: dict[str, Ingredient] = {}
    alternatives_by_identity: dict[str, Any] = {}
    for ingredient in recipe.ingredients:
        identity = _ingredient_line_identity(ingredient.name)[0]
        if identity:
            main_by_identity.setdefault(identity, ingredient)
        for alternative in ingredient.alternatives:
            identity = _ingredient_line_identity(alternative.name)[0]
            if identity:
                alternatives_by_identity.setdefault(identity, alternative)

    source_identities = {_ingredient_line_identity(line)[0] for line in source_lines}
    promotable = source_identities.intersection(alternatives_by_identity).difference(main_by_identity)
    if not promotable:
        return recipe

    normalized = _promote_standalone_alternatives(
        [
            LlmIngredient(
                name=ingredient.name,
                quantity=ingredient.quantity,
                unit=ingredient.unit,
                alternate_quantity=ingredient.alternate_quantity,
                alternate_unit=ingredient.alternate_unit,
                preparation=ingredient.preparation,
                alternatives=[
                    {"name": alt.name, "quantity": alt.quantity, "unit": alt.unit}
                    for alt in ingredient.alternatives
                ],
            )
            for ingredient in recipe.ingredients
        ],
        source_lines,
    )

    repaired: list[Ingredient] = []
    for item in normalized:
        identity = _ingredient_line_identity(item.name)[0]
        existing = main_by_identity.get(identity)
        if existing:
            remaining = [
                alt for alt in existing.alternatives
                if _ingredient_line_identity(alt.name)[0] not in promotable
            ]
            repaired.append(
                existing.model_copy(
                    update={
                        "quantity": item.quantity or existing.quantity,
                        "unit": item.unit or existing.unit,
                        "alternatives": remaining,
                    }
                )
            )
            continue

        alternative = alternatives_by_identity.get(identity)
        if not alternative:
            continue
        repaired.append(
            Ingredient(
                name=item.name,
                quantity=item.quantity,
                unit=item.unit,
                preparation=alternative.preparation,
                ingredient_id=alternative.ingredient_id,
            )
        )

    if len(repaired) <= len(recipe.ingredients):
        return recipe
    return _refresh_import_ingredient_metadata(
        recipe.model_copy(update={"ingredients": repaired})
    )


def mark_duplicates(items: list[ImportItem], library: list[Recipe]) -> None:
    """Pre-select one copy per duplicate group; flag matches already in the library."""
    n = len(items)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        for j in range(i + 1, n):
            if is_duplicate(items[i].title, items[i].recipe.ingredient_ids, items[j].title, items[j].recipe.ingredient_ids):
                parent[find(j)] = find(i)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    for members in groups.values():
        if len(members) < 2:
            continue
        # Keep the richest copy (most ingredients); ties go to the first one found.
        keeper = max(members, key=lambda i: (len(items[i].recipe.ingredients), -i))
        for i in members:
            if i != keeper:
                items[i].selected = False
                items[i].duplicate_kind = "import"
                items[i].duplicate_of = f"{items[keeper].title} ({items[keeper].source_file})"

    for item in items:
        for existing in library:
            if is_duplicate(item.title, item.recipe.ingredient_ids, existing.title, existing.ingredient_ids):
                item.selected = False
                item.duplicate_kind = "library"
                item.duplicate_of = existing.title
                break


def _parse_source(
    user_id: str, source: SourceFile, data: bytes, on_progress: Callable[[dict[str, Any]], None]
) -> list[tuple[Recipe, str | None, bool]]:
    """One source -> [(recipe, source_doc)]. A source is a file, a web page or pasted text, and all
    three go through the same extraction pipeline; each spreadsheet sheet / JSON recipe is its own."""
    from app.modules.recipes.service import ingest_from_url, ingest_lines, ingest_pasted_text

    if source.kind == "url":
        from app.modules.recipes.web import UrlFetchError, recipe_page_from_url

        try:
            page = recipe_page_from_url(source.path)
        except UrlFetchError as exc:
            raise SourceLoadError(str(exc)) from exc
        recipes = ingest_from_url(
            user_id,
            source_url=page.final_url,
            text=page.text,
            persist=False,
            on_progress=on_progress,
            image_url=page.image_url,
            structured=page.structured,
        )
        return [(recipe, None, False) for recipe in recipes]
    if source.kind == "text":
        pasted = ingest_pasted_text(
            user_id, data.decode("utf-8", errors="replace"), source_doc=source.path, persist=False, on_progress=on_progress
        )
        return [(recipe, source.path, False) for recipe in pasted]

    sections = converters.convert_sections(source.path, data)
    out: list[tuple[Recipe, str | None, bool]] = []
    multi = len(sections) > 1
    stem, dot, ext = source.basename.rpartition(".")
    for section in sections:
        label = f"{source.path} [{section.name}]" if multi else source.path
        if section.structured is not None:
            # A complete schema.org Recipe: build it directly. No segmentation or field-extraction AI.
            from app.modules.recipes import structured as structured_recipes

            on_progress({"stage": "structured", "message": f"“{section.structured.name}” is a structured recipe: no AI needed"})
            out.append((structured_recipes.build_recipe(user_id, section.structured, label), label, True))
            continue
        hint = f"{stem} – {section.name}.{ext}" if multi and dot else source.basename
        recipes = ingest_lines(
            user_id,
            section.lines,
            filename=label,
            hint=hint,
            on_progress=on_progress,
            persist=False,
        )
        if section.image_url:  # e.g. JSON-LD "image": kept as a link
            recipes = [r.model_copy(update={"image_url": section.image_url}) for r in recipes]
        out.extend((recipe, label, False) for recipe in recipes)
    return out


def _resolve_import_ingredients(
    recipe: Recipe, resolve: Callable[[str], IngredientEntry | None]
) -> Recipe:
    """Link missing catalog entries while retaining the extracted recipe fields."""
    ingredients = []
    for ingredient in recipe.ingredients:
        entry = None if ingredient.ingredient_id else resolve(ingredient.name.strip().casefold())
        alternatives = []
        for alternative in ingredient.alternatives:
            match = None if alternative.ingredient_id else resolve(alternative.name.strip().casefold())
            alternatives.append(
                alternative.model_copy(update={"ingredient_id": match.id}) if match else alternative
            )
        updates: dict[str, Any] = {"alternatives": alternatives}
        if entry:
            updates.update(ingredient_id=entry.id, category=entry.category)
        ingredients.append(ingredient.model_copy(update=updates))

    if ingredients == recipe.ingredients:
        return recipe
    updated = _refresh_import_ingredient_metadata(recipe.model_copy(update={"ingredients": ingredients}))
    return updated.model_copy(update={"allergens": sorted(set(recipe.allergens) | set(updated.allergens))})


def _run(job: Job, sources: list[SourceFile], store: RecipeStore | None) -> None:
    from app.modules.ingredients.service import resolve_with_agent
    from app.modules.recipes.ingredients import is_valid_candidate
    from app.modules.recipes.normalize import _user_model

    @lru_cache(maxsize=1)
    def ingredient_model() -> Any | None:
        try:
            return _user_model(job.user_id)
        except Exception as exc:
            logger.warning("smart import: ingredient resolution unavailable: %s", exc)
            return None

    @lru_cache(maxsize=None)
    def resolve(name: str) -> IngredientEntry | None:
        if job.cancel.is_set() or not is_valid_candidate(name):
            return None
        llm = ingredient_model()
        if llm is None:
            return None
        job.add_event({"stage": "resolve_ingredients", "message": f"Matching ingredient “{name}”…"})
        try:
            entry, _, _ = resolve_with_agent(name, llm)
            return entry
        except Exception as exc:
            logger.warning("smart import: could not resolve ingredient %r: %s", name, exc)
            return None

    job.started = time.time()
    try:
        for index, source in enumerate(sources):
            if job.cancel.is_set():
                job.status = "cancelled"
                break
            job.current_file = source.path
            job.add_event({"stage": "file", "message": f"Reading {source.path} ({index + 1} of {len(sources)})…"})
            try:
                for recipe, source_doc, is_structured in _parse_source(job.user_id, source, source.load(), job.add_event):
                    recipe = _repair_listed_ingredients(recipe)
                    recipe = _resolve_import_ingredients(recipe, resolve)
                    tags = list(dict.fromkeys([*source.tags, *recipe.tags]))[:24]
                    recipe = recipe.model_copy(update={"tags": tags, "source_doc": source_doc})
                    item = ImportItem(
                        id=uuid.uuid4().hex[:12],
                        recipe=recipe,
                        source_file=source.path,
                        folder_tags=list(source.tags),
                        warnings=_warnings(recipe),
                        source_kind=source.kind,
                        structured=is_structured,
                    )
                    job.items.append(item)
                if not any(item.source_file == source.path for item in job.items):
                    job.failed.append(Skipped(source.path, "no recipe found" + (" on this page" if source.kind == "url" else " in this file")))
            except (ConversionError, SourceLoadError) as exc:
                job.failed.append(Skipped(source.path, str(exc)))
            except Exception as exc:  # noqa: BLE001 — one bad file must not stop the rest
                logger.warning("smart import: %s failed", source.path, exc_info=True)
                job.failed.append(Skipped(source.path, f"could not be read ({exc})"[:200]))
            job.files_done += 1
        library = (store or get_recipe_store()).list_for_user(job.user_id)
        mark_duplicates(job.items, library)
        if job.status == "running":
            job.status = "done"
    except Exception as exc:  # noqa: BLE001
        logger.exception("smart import job failed")
        job.status = "error"
        job.error = str(exc)[:300]
    finally:
        job.current_file = None
        job.finished = time.time()
        # Free the uploaded bytes; only the parsed recipes are needed for review.
        sources.clear()


def start_job(
    user_id: str,
    sources: list[SourceFile],
    skipped: list[Skipped],
    *,
    store: RecipeStore | None = None,
    background: bool = True,
) -> Job:
    if active_job(user_id):
        raise SmartImportError("You already have an import running. Wait for it or cancel it first.")
    if not sources and not skipped:
        raise SmartImportError("Add a file, a link, or paste a recipe.")
    # (Nothing importable but some things skipped, e.g. only photos: the job finishes at once so the
    # review summary can say why.)
    job = Job(id=uuid.uuid4().hex, user_id=user_id, files_total=len(sources), skipped=skipped)
    with _JOBS_LOCK:
        _purge_locked()
        _JOBS[job.id] = job
    if background and sources:
        threading.Thread(target=_run, args=(job, sources, store), name=f"smart-import-{job.id[:6]}", daemon=True).start()
    else:  # tests
        _run(job, sources, store)
    return job


# ---- commit ---------------------------------------------------------------


@dataclass
class CommitResult:
    imported: list[dict[str, Any]] = field(default_factory=list)
    failed: list[dict[str, str]] = field(default_factory=list)
    not_selected: int = 0


def _clean_tags(tags: list[str]) -> list[str]:
    cleaned = [re.sub(r"\s+", " ", str(t)).strip()[:MAX_TAG_CHARS] for t in tags]
    return list(dict.fromkeys(t for t in cleaned if t))[:24]


def _flag_unresolved(recipe: Recipe) -> Recipe:
    """Make sure every ingredient with no id is listed in needs_check, so it is saved
    flagged (and picked up later by resolve-gaps) instead of being refused."""
    checks = list(recipe.needs_check)
    for index, ingredient in enumerate(recipe.ingredients):
        if ingredient.ingredient_id:
            continue
        if not any(f"{ingredient.name!r}" in c for c in checks):
            checks.append(f"ingredients[{index}]: {ingredient.name!r} did not match the ingredient table")
    return recipe.model_copy(update={"needs_check": checks}) if checks != recipe.needs_check else recipe


def _refresh_import_ingredient_metadata(recipe: Recipe) -> Recipe:
    """Rebuild ingredient IDs and allergen metadata after preview edits."""
    from app.modules.ingredients.service import get_ingredient
    from app.modules.recipes.allergen_rules import find_allergens

    ingredient_ids: set[str] = set()
    allergens: set[str] = set()
    needs_check = [check for check in recipe.needs_check if not check.startswith("ingredients[")]
    for index, ingredient in enumerate(recipe.ingredients):
        if ingredient.ingredient_id:
            ingredient_ids.add(ingredient.ingredient_id)
            entry = get_ingredient(ingredient.ingredient_id)
            if entry:
                allergens.update(entry.allergens)
        else:
            needs_check.append(f"ingredients[{index}]: {ingredient.name!r} did not match the ingredient table")
        allergens.update(find_allergens(ingredient.name))
        for alternative in ingredient.alternatives:
            if alternative.ingredient_id:
                ingredient_ids.add(alternative.ingredient_id)
                entry = get_ingredient(alternative.ingredient_id)
                if entry:
                    allergens.update(entry.allergens)
            else:
                needs_check.append(
                    f"ingredients[{index}]: alternative {alternative.name!r} did not match the ingredient table"
                )
            allergens.update(find_allergens(alternative.name))

    return recipe.model_copy(
        update={
            "ingredient_ids": sorted(ingredient_ids),
            "allergens": sorted(allergens),
            "needs_check": needs_check,
            "ingredient_keywords": list(dict.fromkeys(
                [ingredient.name.lower() for ingredient in recipe.ingredients if ingredient.name]
            ))[:40],
        }
    )


def commit(
    job: Job,
    selections: list[dict[str, Any]],
    *,
    store: RecipeStore | None = None,
) -> CommitResult:
    """Save the chosen items to the job owner's personal library and index them."""
    from app.modules.recipes.service import _require_ingredient_refs, persist_recipes

    if job.status not in ("done", "cancelled"):
        raise SmartImportError("This import is still running.")
    result = CommitResult()
    by_id = {item.id: item for item in job.items}
    chosen: list[tuple[ImportItem, Recipe]] = []
    seen: set[str] = set()
    for selection in selections:
        item = by_id.get(str(selection.get("id")))
        if item is None:
            result.failed.append({"id": str(selection.get("id")), "title": "?", "reason": "not part of this import"})
            continue
        if item.id in seen:
            continue
        seen.add(item.id)
        if item.committed:
            result.failed.append({"id": item.id, "title": item.title, "reason": "already imported"})
            continue
        edited_recipe = selection.get("recipe")
        recipe_data = item.recipe.model_dump()
        if isinstance(edited_recipe, dict):
            # A preview may edit recipe content, but identity, owner, source,
            # and storage fields always stay anchored to the server's import item.
            editable_fields = {
                "title", "raw_text", "difficulty", "total_time_minutes", "servings",
                "cuisine", "tags", "ingredients", "steps", "hands_on_minutes", "prep_styles",
            }
            for field_name in editable_fields:
                if field_name in edited_recipe:
                    recipe_data[field_name] = edited_recipe[field_name]
        title = str(selection.get("title") or recipe_data.get("title") or item.title).strip()[:200] or item.title
        tags_value = selection.get("tags") if isinstance(selection.get("tags"), list) else recipe_data.get("tags")
        tags = _clean_tags(tags_value if isinstance(tags_value, list) else item.recipe.tags)
        keep_image = selection.get("use_image", True) is not False  # "Use this image" unchecked -> drop the link
        recipe_data.update({"title": title, "tags": tags, "image_url": item.recipe.image_url if keep_image else None})
        recipe = Recipe.model_validate(recipe_data)
        if isinstance(edited_recipe, dict) and "ingredients" in edited_recipe:
            recipe = _refresh_import_ingredient_metadata(recipe)
        chosen.append(
            (
                item,
                recipe,
            )
        )
    result.not_selected = len([i for i in job.items if i.id not in seen and not i.committed])

    valid: list[tuple[ImportItem, Recipe]] = []
    for item, recipe in chosen:
        recipe = _flag_unresolved(recipe)
        try:
            # Lines with no ingredient id are allowed (flagged in needs_check); a bad id is not.
            _require_ingredient_refs([recipe], allow_unresolved=True)
            valid.append((item, recipe))
        except Exception as exc:  # noqa: BLE001
            result.failed.append({"id": item.id, "title": recipe.title, "reason": str(exc)[:200]})
    if valid:
        try:
            saved = persist_recipes(job.user_id, [r for _, r in valid], store=store, allow_unresolved=True)
        except Exception as exc:  # noqa: BLE001
            for item, recipe in valid:
                result.failed.append({"id": item.id, "title": recipe.title, "reason": f"could not save ({exc})"[:200]})
        else:
            for (item, _), recipe in zip(valid, saved):
                item.committed = True
                result.imported.append(
                    {
                        "id": item.id,
                        "title": recipe.title,
                        "recipe_id": recipe.recipe_id,
                        "needs_check": len(recipe.needs_check),  # ingredient lines to fix ("Fix now")
                    }
                )
    return result
