"""Read a Drive folder (or one file) into smart-import sources. Read-only; downloads are lazy."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.modules.drive.client import DriveClient, DriveError
from app.modules.recipes import converters
from app.modules.recipes import smart_import as si

FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
DOC = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXPORTS = {DOC: (".docx", DOCX_MIME), SHEET: (".xlsx", XLSX_MIME)}
MIME_EXTS = {
    "application/pdf": ".pdf",
    DOCX_MIME: ".docx",
    XLSX_MIME: ".xlsx",
    "text/csv": ".csv",
    "text/plain": ".txt",
    "text/markdown": ".md",
}
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")  # stage 2 reads these

MAX_DEPTH = 5  # folder levels below the chosen folder
MAX_FOLDERS = 300
PARENTS_PER_QUERY = 40
FIELDS = "id,name,mimeType,size,trashed,parents,shortcutDetails(targetId,targetMimeType)"


@dataclass
class _Budget:
    """Bytes actually downloaded, across every file of one import."""

    used: int = 0

    def add(self, n: int) -> None:
        self.used += n
        if self.used > si.MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise DriveError("stopped: this import passed the 200 MB total size limit", code="total_too_large")


def _clean_name(name: str) -> str:
    return (name or "").replace("/", "-").replace("\\", "-").strip() or "untitled"


def _ext(name: str) -> str:
    return converters.extension(name)


def _plan_file(meta: dict[str, Any]) -> tuple[str, str] | str:
    """-> (filename-with-extension, "export"|"download"), or a skip reason."""
    name = _clean_name(meta.get("name", ""))
    mime = meta.get("mimeType", "")
    if mime in EXPORTS:
        ext = EXPORTS[mime][0]
        return (name if name.lower().endswith(ext) else name + ext, "export")
    if mime.startswith("application/vnd.google-apps."):
        return "skipped (unsupported type)"
    ext = _ext(name)
    if ext not in converters.SUPPORTED_EXTS:
        guessed = MIME_EXTS.get(mime)
        if guessed:
            name, ext = name + guessed, guessed
    if ext in converters.SUPPORTED_EXTS:
        if int(meta.get("size") or 0) > si.MAX_FILE_BYTES:
            return "skipped (file over 10 MB)"
        return (name, "download")
    # Photos are recognised so a future vision stage can pick them up; until then they are listed.
    if ext in converters.IMAGE_EXTS or meta.get("mimeType", "").startswith("image/"):
        return converters.PHOTO_REASON
    return "skipped (unsupported type)"


def _make_loader(client: DriveClient, meta: dict[str, Any], mode: str, budget: _Budget):
    file_id = meta["id"]

    def load() -> bytes:
        try:
            if mode == "export":
                mime = EXPORTS[meta["mimeType"]][1]
                data = client.get_bytes(f"/files/{file_id}/export", {"mimeType": mime}, max_bytes=si.MAX_FILE_BYTES)
            else:
                data = client.get_bytes(f"/files/{file_id}", {"alt": "media"}, max_bytes=si.MAX_FILE_BYTES)
        except DriveError as exc:
            if exc.code == "too_large":
                raise DriveError("file over 10 MB", code="too_large") from exc
            raise
        budget.add(len(data))
        return data

    return load


def get_item(client: DriveClient, file_id: str) -> dict[str, Any]:
    return client.get_json(f"/files/{file_id}", {"fields": FIELDS})


def collect(client: DriveClient, root: dict[str, Any]) -> tuple[list[si.SourceFile], list[si.Skipped], str]:
    """Walk `root` (a folder, or a single file) -> (sources, skipped, root name)."""
    root_name = root.get("name", "Drive")
    budget = _Budget()
    sources: list[si.SourceFile] = []
    skipped: list[si.Skipped] = []
    declared = 0

    def add_file(meta: dict[str, Any], folders: list[str], display_name: str | None = None) -> None:
        nonlocal declared
        if meta.get("trashed"):
            return
        plan = _plan_file({**meta, "name": display_name or meta.get("name", "")})
        rel = "/".join([*folders, _clean_name(display_name or meta.get("name", ""))])
        if isinstance(plan, str):
            skipped.append(si.Skipped(rel, plan))
            return
        filename, mode = plan
        parts = [*folders, filename]
        if si._is_junk(parts):
            return
        declared += int(meta.get("size") or 0)
        if declared > si.MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise si.SmartImportError("That folder is too large (limit 200 MB in total).")
        sources.append(
            si.SourceFile("/".join(parts), _make_loader(client, meta, mode, budget), si.folder_tags(folders))
        )
        if len(sources) > si.MAX_FILES:
            raise si.SmartImportError(
                f"That folder has more than {si.MAX_FILES} importable files. Import a subfolder at a time."
            )

    if root.get("mimeType") != FOLDER:
        resolved = root
        if root.get("mimeType") == SHORTCUT:
            resolved = _follow_shortcut(client, root, skipped, [])
            if resolved is None or resolved.get("mimeType") == FOLDER:
                raise DriveError("That shortcut can't be read.", code="not_found", status=404)
        add_file(resolved, [])
        return sources, skipped, root_name

    visited = {root["id"]}
    level: list[tuple[str, list[str]]] = [(root["id"], [])]
    folders_seen = 1
    depth = 0
    while level:
        depth += 1
        nxt: list[tuple[str, list[str]]] = []
        for start in range(0, len(level), PARENTS_PER_QUERY):
            batch = level[start : start + PARENTS_PER_QUERY]
            paths = {fid: parts for fid, parts in batch}
            clause = " or ".join(f"'{fid}' in parents" for fid in paths)
            token: str | None = None
            while True:
                params = {
                    "q": f"({clause}) and trashed = false",
                    "fields": f"nextPageToken,files({FIELDS})",
                    "pageSize": "1000",
                    "includeItemsFromAllDrives": "true",
                    "corpora": "allDrives",
                }
                if token:
                    params["pageToken"] = token
                page = client.get_json("/files", params)
                for item in page.get("files", []):
                    if item.get("trashed"):
                        continue
                    parent = next((p for p in item.get("parents", []) if p in paths), None)
                    folders = paths.get(parent) if parent else None
                    if folders is None:
                        continue
                    name = _clean_name(item.get("name", ""))
                    target = item
                    if item.get("mimeType") == SHORTCUT:
                        target = _follow_shortcut(client, item, skipped, [*folders, name])
                        if target is None:
                            continue
                    if target.get("mimeType") == FOLDER:
                        if target["id"] in visited:
                            continue
                        if depth > MAX_DEPTH:
                            skipped.append(si.Skipped("/".join([*folders, name]), f"skipped (more than {MAX_DEPTH} folders deep)"))
                            continue
                        visited.add(target["id"])
                        folders_seen += 1
                        if folders_seen > MAX_FOLDERS:
                            raise si.SmartImportError(f"That folder tree has more than {MAX_FOLDERS} folders. Pick a smaller folder.")
                        nxt.append((target["id"], [*folders, name]))
                    else:
                        add_file(target, folders, name if item.get("mimeType") == SHORTCUT and _ext(name) else None)
                token = page.get("nextPageToken")
                if not token:
                    break
        level = nxt
    return sources, skipped, root_name


def _follow_shortcut(
    client: DriveClient, item: dict[str, Any], skipped: list[si.Skipped], path: list[str]
) -> dict[str, Any] | None:
    details = item.get("shortcutDetails") or {}
    target_id = details.get("targetId")
    shown = "/".join(path) or item.get("name", "shortcut")
    if not target_id:
        skipped.append(si.Skipped(shown, "skipped (shortcut not accessible)"))
        return None
    try:
        return get_item(client, target_id)
    except DriveError as exc:
        if exc.code in ("not_found", "forbidden"):
            skipped.append(si.Skipped(shown, "skipped (shortcut not accessible)"))
            return None
        raise
