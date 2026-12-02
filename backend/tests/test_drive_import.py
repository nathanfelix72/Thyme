"""Google Drive import for Smart import. Google is fully mocked (httpx.MockTransport + a fake
token endpoint): no network. The fake Drive models "shared with me": items owned by someone
else are only visible when the request asks for shared items (supportsAllDrives /
includeItemsFromAllDrives), exactly as the real API requires."""

from __future__ import annotations

import gzip
import json
import logging
import re
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.modules.calendar import google_client
from app.modules.calendar.oauth_state import decode_oauth_payload, encode_oauth_state
from app.modules.drive import access, client as drive_client, walker
from app.modules.drive.client import DriveClient, DriveError
from app.modules.drive.link_store import DriveLink, LocalDriveLinkStore
from app.modules.drive.links import BadDriveLink, parse_drive_link
from app.modules.recipes import converters, smart_import as si
from app.modules.recipes.store import LocalRecipeStore
from test_smart_import import PUMPKIN, STEW, make_docx, make_xlsx

USER = "local-dev"
DRIVE = google_client.DRIVE_READONLY_SCOPE
CAL = google_client.CALENDAR_READONLY_SCOPE
FOLDER, SHORTCUT = walker.FOLDER, walker.SHORTCUT
DOC, SHEET = walker.DOC, walker.SHEET


def make_pdf(lines: list[str]) -> bytes:
    """A tiny valid one-page PDF whose text pypdf can read."""
    stream = "BT /F1 12 Tf 14 TL 50 750 Td " + " ".join(f"({ln}) Tj T*" for ln in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


# ---- a fake Google Drive --------------------------------------------------


class FakeDrive:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.content: dict[str, bytes] = {}
        self.requests: list[tuple[str, str, dict]] = []
        self.failures: dict[str, list[tuple[int, dict | None, dict]]] = {}  # path regex -> queued error responses
        self.page_size = 1000
        self.gzip = False  # real Google gzips responses when the client accepts it

    def add(self, id_: str, name: str, mime: str, parent: str | None = None, *, data: bytes | None = None, **extra) -> str:
        meta = {"id": id_, "name": name, "mimeType": mime, "parents": [parent] if parent else [], "trashed": False, **extra}
        if data is not None:
            meta["size"] = str(len(data))
            self.content[id_] = data
        self.items[id_] = meta
        return id_

    def folder(self, id_: str, name: str, parent: str | None = None, **extra) -> str:
        return self.add(id_, name, FOLDER, parent, **extra)

    def fail(
        self,
        path_regex: str,
        status: int,
        reason: str | None = None,
        headers: dict | None = None,
        times: int = 1,
        message: str | None = None,
    ) -> None:
        body = {"error": {"errors": [{"reason": reason}], "status": reason, "message": message or ""}} if reason else None
        self.failures.setdefault(path_regex, []).extend([(status, body, headers or {})] * times)

    def _visible(self, item: dict, params: dict) -> bool:
        if item.get("shared_with_me"):  # owned by someone else: only visible if the request opts in
            return params.get("supportsAllDrives") == "true" and (
                params.get("includeItemsFromAllDrives") == "true" or "q" not in params
            )
        return True

    def _public(self, item: dict, fields: str) -> dict:
        keep = {"id", "name", "mimeType", "size", "trashed", "parents", "shortcutDetails"}
        return {k: v for k, v in item.items() if k in keep}

    def handler(self, request: httpx.Request) -> httpx.Response:
        resp = self._route(request)
        if not self.gzip or not resp.content:
            return resp
        headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding")}
        return httpx.Response(resp.status_code, content=gzip.compress(resp.content), headers={**headers, "Content-Encoding": "gzip"})

    def _route(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        path = request.url.path
        self.requests.append((request.method, path, params))
        for pattern, queue in self.failures.items():
            if queue and re.search(pattern, path):
                status, body, headers = queue.pop(0)
                return httpx.Response(status, json=body or {}, headers=headers)
        if request.method != "GET":
            return httpx.Response(405)
        if path.endswith("/about"):
            return httpx.Response(200, json={"user": {"emailAddress": "me@example.com"}})
        if path == "/drive/v3/files":
            parents = re.findall(r"'([^']+)' in parents", params.get("q", ""))
            rows = [
                self._public(i, params.get("fields", ""))
                for i in self.items.values()
                if any(p in parents for p in i["parents"]) and not i["trashed"] and self._visible(i, params)
            ]
            start = int(params.get("pageToken") or 0)
            page = rows[start : start + self.page_size]
            body: dict = {"files": page}
            if start + self.page_size < len(rows):
                body["nextPageToken"] = str(start + self.page_size)
            return httpx.Response(200, json=body)
        match = re.fullmatch(r"/drive/v3/files/([^/]+)(/export)?", path)
        if match:
            item = self.items.get(match.group(1))
            if not item or not self._visible(item, params):
                return httpx.Response(404, json={"error": {"errors": [{"reason": "notFound"}]}})
            if match.group(2):
                want = params.get("mimeType")
                expected = walker.EXPORTS.get(item["mimeType"], (None, None))[1]
                if want != expected:
                    return httpx.Response(400, json={"error": {"errors": [{"reason": "badRequest"}]}})
                return httpx.Response(200, content=self.content[item["id"]])
            if params.get("alt") == "media":
                return httpx.Response(200, content=self.content[item["id"]])
            return httpx.Response(200, json=self._public(item, params.get("fields", "")))
        return httpx.Response(404)


@pytest.fixture()
def fake(monkeypatch):
    drive = FakeDrive()
    monkeypatch.setattr(drive_client, "_TRANSPORT", httpx.MockTransport(drive.handler))
    sleeps: list[float] = []
    monkeypatch.setattr(drive_client, "sleep", sleeps.append)
    drive.sleeps = sleeps  # type: ignore[attr-defined]
    return drive


@pytest.fixture()
def dclient():
    return DriveClient(lambda: "token")


def collect(fake_drive, root_id):
    c = DriveClient(lambda: "token")
    return walker.collect(c, walker.get_item(c, root_id))


# ---- link parsing ---------------------------------------------------------

ID = "1AbCdEfGhIjKlMnOpQrStUv_-xyz"


@pytest.mark.parametrize(
    "text",
    [
        f"https://drive.google.com/drive/folders/{ID}",
        f"https://drive.google.com/drive/folders/{ID}?usp=sharing",
        f"https://drive.google.com/drive/u/0/folders/{ID}",
        f"drive.google.com/drive/mobile/folders/{ID}?resourcekey=0-abc",
        f"https://drive.google.com/file/d/{ID}/view?usp=sharing",
        f"https://drive.google.com/file/u/1/d/{ID}/view",
        f"https://docs.google.com/document/d/{ID}/edit",
        f"https://docs.google.com/spreadsheets/d/{ID}/edit#gid=0",
        f"https://drive.google.com/open?id={ID}",
        f"https://drive.google.com/uc?export=download&id={ID}",
        f"  {ID}  ",
    ],
)
def test_link_parsing_accepts_every_common_shape(text):
    assert parse_drive_link(text) == ID


@pytest.mark.parametrize(
    "text",
    ["", "   ", "hello", "https://evil.example.com/drive/folders/" + ID, "https://drive.google.com/", "https://drive.google.com/drive/folders/x", "javascript:alert(1)"],
)
def test_link_parsing_rejects_everything_else(text):
    with pytest.raises(BadDriveLink):
        parse_drive_link(text)


# ---- walking --------------------------------------------------------------


def build_family_folder(fake: FakeDrive) -> None:
    """The shape of the real folder: shared with me, owned by someone else."""
    shared = {"shared_with_me": True}
    fake.folder("root", "Family Recipes", **shared)
    for fid, name in [("din", "Dinners"), ("sid", "Sides"), ("bre", "Bread"), ("sau", "Sauces"), ("mis", "Misc")]:
        fake.folder(fid, name, "root", **shared)
    fake.folder("ext", "Extras", "mis", **shared)
    fake.add("d1", "Shepherd's Pie", DOC, "din", data=make_docx("Shepherd's Pie", ["1 pound ground beef", "2 cups mashed potatoes", "1 cup frozen peas"], ["Brown.", "Bake."]), **shared)
    fake.add("d2", "Lori's Pumpkin Cookies.xlsx", "application/octet-stream", "din", data=make_xlsx({"S": [[ln] for ln in PUMPKIN.splitlines() if ln.strip()]}), **shared)
    fake.add("d3", "Lasagna.pdf", "application/pdf", "din", data=make_pdf(["Lasagna", "Ingredients", "1 pound ground beef", "2 cups flour", "Instructions", "1. Layer it."]), **shared)
    fake.add("s1", "Green Beans", DOC, "sid", data=make_docx("Green Beans", ["1 pound green beans", "2 cloves garlic"], ["Steam."]), **shared)
    fake.add("b1", "Sourdough", SHEET, "bre", data=make_xlsx({"Sourdough": [["Sourdough"], ["4 cups flour"], ["1 teaspoon salt"]]}), **shared)
    fake.add("c1", "Marinara.pdf", "application/pdf", "sau", data=make_pdf(["Marinara", "Ingredients", "2 cloves garlic", "1 onion", "Instructions", "1. Simmer."]), **shared)
    fake.add("e1", "Gravy", DOC, "ext", data=make_docx("Gravy", ["2 tablespoons butter", "2 tablespoons flour"], ["Whisk."]), **shared)
    # things that must not come through
    fake.add("x1", "Old Draft", DOC, "din", data=b"x", trashed=True, **shared)
    fake.add("x2", "Photo.jpg", "image/jpeg", "din", data=b"\xff\xd8", **shared)
    fake.add("x3", "Slides", "application/vnd.google-apps.presentation", "din", **shared)
    fake.add("x4", "Form", "application/vnd.google-apps.form", "din", **shared)


def test_walk_shared_with_me_folder_recursively(fake):
    build_family_folder(fake)
    sources, skipped, name = collect(fake, "root")
    by_path = {s.path: s.tags for s in sources}
    assert name == "Family Recipes"
    assert by_path == {
        "Dinners/Shepherd's Pie.docx": ["dinners"],  # Google Doc -> .docx
        "Dinners/Lori's Pumpkin Cookies.xlsx": ["dinners"],  # real .xlsx, downloaded as-is
        "Dinners/Lasagna.pdf": ["dinners"],
        "Sides/Green Beans.docx": ["sides"],
        "Bread/Sourdough.xlsx": ["bread"],  # Google Sheet -> .xlsx
        "Sauces/Marinara.pdf": ["sauces"],
        "Misc/Extras/Gravy.docx": ["misc", "extras"],  # nested folders -> two tags
    }
    # the chosen folder's own name is never a tag
    assert all("family recipes" not in tags for tags in by_path.values())
    reasons = {(s.path, s.reason) for s in skipped}
    assert ("Dinners/Photo.jpg", converters.PHOTO_REASON) in reasons  # photos: coming soon
    assert ("Dinners/Slides", "skipped (unsupported type)") in reasons
    assert ("Dinners/Form", "skipped (unsupported type)") in reasons
    assert not any("Old Draft" in s.path for s in skipped) and not any("Old Draft" in s.path for s in sources)  # trashed: gone


def test_shared_items_are_only_found_when_the_request_asks_for_them(fake):
    build_family_folder(fake)
    collect(fake, "root")
    lists = [p for m, path, p in fake.requests if path == "/drive/v3/files"]
    assert lists and all(p["includeItemsFromAllDrives"] == "true" and p["supportsAllDrives"] == "true" and p["corpora"] == "allDrives" for p in lists)
    assert all("trashed = false" in p["q"] for p in lists)


def test_exports_use_the_right_mime_type_and_downloads_use_alt_media(fake):
    build_family_folder(fake)
    sources, _, _ = collect(fake, "root")
    for s in sources:
        s.load()
    exports = [p["mimeType"] for m, path, p in fake.requests if path.endswith("/export")]
    assert sorted(exports) == sorted([walker.DOCX_MIME] * 3 + [walker.XLSX_MIME])
    assert sum(1 for m, path, p in fake.requests if p.get("alt") == "media") == 3  # xlsx + 2 pdf


def test_drive_only_ever_sends_get_requests(fake):
    build_family_folder(fake)
    sources, _, _ = collect(fake, "root")
    for s in sources:
        s.load()
    assert fake.requests and {m for m, _, _ in fake.requests} == {"GET"}


def test_single_file_link_imports_just_that_file(fake):
    build_family_folder(fake)
    sources, skipped, _ = collect(fake, "d1")
    assert [(s.path, s.tags) for s in sources] == [("Shepherd's Pie.docx", [])] and skipped == []


def test_shortcuts_to_files_and_folders_and_broken_ones(fake):
    fake.folder("root", "R")
    fake.folder("real", "Real Folder")
    fake.add("f1", "Soup", DOC, "real", data=make_docx("Soup", ["1 onion"], ["Cook."]))
    fake.add("f2", "Cake", DOC, "real", data=make_docx("Cake", ["2 cups flour"], ["Bake."]))
    fake.add("sc1", "Soup (shortcut)", SHORTCUT, "root", shortcutDetails={"targetId": "f1", "targetMimeType": DOC})
    fake.add("sc2", "Linked Folder", SHORTCUT, "root", shortcutDetails={"targetId": "real", "targetMimeType": FOLDER})
    fake.add("sc3", "Gone", SHORTCUT, "root", shortcutDetails={"targetId": "missing", "targetMimeType": DOC})
    sources, skipped, _ = collect(fake, "root")
    paths = sorted(s.path for s in sources)
    assert paths == ["Linked Folder/Cake.docx", "Linked Folder/Soup.docx", "Soup.docx"]  # folder + file shortcuts followed, named after their targets
    assert [(s.path, s.reason) for s in skipped] == [("Gone", "skipped (shortcut not accessible)")]


def test_shortcut_loops_do_not_recurse_forever(fake):
    fake.folder("root", "R")
    fake.folder("sub", "Sub", "root")
    fake.add("loop", "Back to root", SHORTCUT, "sub", shortcutDetails={"targetId": "root", "targetMimeType": FOLDER})
    fake.add("f1", "Soup", DOC, "sub", data=make_docx("Soup", ["1 onion"], ["Cook."]))
    sources, _, _ = collect(fake, "root")
    assert [s.path for s in sources] == ["Sub/Soup.docx"]


def test_depth_limit_reports_deeper_folders(fake):
    fake.folder("root", "R")
    parent = "root"
    for depth in range(1, 8):
        fid = f"l{depth}"
        fake.folder(fid, f"Level{depth}", parent)
        fake.add(f"f{depth}", f"Recipe{depth}", DOC, fid, data=make_docx(f"Recipe{depth}", ["1 onion"], ["Cook."]))
        parent = fid
    sources, skipped, _ = collect(fake, "root")
    assert len(sources) == walker.MAX_DEPTH
    assert any("deep" in s.reason for s in skipped)


def test_paging_and_batching_find_everything(fake):
    fake.folder("root", "R")
    fake.page_size = 10
    for i in range(45):  # more folders than fit in one query batch, and several result pages
        fake.folder(f"fo{i}", f"F{i}", "root")
        fake.add(f"fi{i}", f"Recipe {i}", DOC, f"fo{i}", data=b"x")
    sources, _, _ = collect(fake, "root")
    assert len(sources) == 45
    lists = [p for m, path, p in fake.requests if path == "/drive/v3/files"]
    assert len(lists) < 45  # batched, not one call per folder


def test_file_count_and_folder_count_limits(fake, monkeypatch):
    fake.folder("root", "R")
    for i in range(4):
        fake.add(f"f{i}", f"R{i}", DOC, "root", data=b"x")
    monkeypatch.setattr(si, "MAX_FILES", 3)
    with pytest.raises(si.SmartImportError, match="more than 3"):
        collect(fake, "root")
    monkeypatch.setattr(si, "MAX_FILES", 200)
    monkeypatch.setattr(walker, "MAX_FOLDERS", 3)
    for i in range(4):
        fake.folder(f"sub{i}", f"S{i}", "root")
    with pytest.raises(si.SmartImportError, match="folders"):
        collect(fake, "root")


def test_size_limits(fake, monkeypatch):
    fake.folder("root", "R")
    fake.add("big", "Huge.pdf", "application/pdf", "root", data=b"x" * 50)
    fake.add("ok", "Fine.pdf", "application/pdf", "root", data=b"x" * 5)
    monkeypatch.setattr(si, "MAX_FILE_BYTES", 20)
    sources, skipped, _ = collect(fake, "root")
    assert [s.path for s in sources] == ["Fine.pdf"] and skipped[0].reason == "skipped (file over 10 MB)"
    monkeypatch.setattr(si, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(si, "MAX_TOTAL_UNCOMPRESSED_BYTES", 40)
    with pytest.raises(si.SmartImportError, match="too large"):
        collect(fake, "root")


def test_downloaded_bytes_are_capped_even_if_drive_underreports_size(fake, monkeypatch):
    fake.folder("root", "R")
    fake.add("a", "A.pdf", "application/pdf", "root", data=b"x" * 50)
    fake.items["a"]["size"] = "1"  # Drive says tiny, body is not
    monkeypatch.setattr(si, "MAX_FILE_BYTES", 20)
    (source,), _, _ = collect(fake, "root")
    with pytest.raises(DriveError) as exc:
        source.load()
    assert exc.value.code == "too_large"


def test_total_download_budget_stops_the_import(fake, monkeypatch):
    fake.folder("root", "R")
    for i in range(3):
        fake.add(f"a{i}", f"A{i}.pdf", "application/pdf", "root", data=b"x" * 30)
    sources, _, _ = collect(fake, "root")
    monkeypatch.setattr(si, "MAX_TOTAL_UNCOMPRESSED_BYTES", 70)
    sources[0].load(), sources[1].load()
    with pytest.raises(DriveError, match="200 MB"):
        sources[2].load()


# ---- errors, retries ------------------------------------------------------


def test_rate_limit_is_retried_then_succeeds(fake, dclient):
    fake.folder("root", "R")
    fake.fail(r"/files/root$", 429, headers={"Retry-After": "3"}, times=2)
    assert dclient.get_json("/files/root")["name"] == "R"
    assert fake.sleeps == [3.0, 3.0]


def test_403_rate_limit_reason_is_retried_with_backoff(fake, dclient):
    fake.folder("root", "R")
    fake.fail(r"/files/root$", 403, reason="userRateLimitExceeded", times=2)
    assert dclient.get_json("/files/root")["id"] == "root"
    assert fake.sleeps == [1.0, 2.0]


def test_rate_limit_gives_up_with_a_clear_message(fake, dclient):
    fake.fail(r"/files/root$", 429, times=10)
    with pytest.raises(DriveError, match="limiting requests") as exc:
        dclient.get_json("/files/root")
    assert exc.value.code == "rate_limited" and len(fake.sleeps) == drive_client.MAX_ATTEMPTS - 1


def test_clear_errors_for_missing_and_forbidden(fake, dclient):
    with pytest.raises(DriveError, match="not found, or your Google account doesn't have access") as exc:
        dclient.get_json("/files/nope")
    assert exc.value.code == "not_found"
    fake.fail(r"/files/a$", 403, reason="insufficientPermissions")
    with pytest.raises(DriveError, match="Reconnect Google Drive"):
        dclient.get_json("/files/a")
    fake.fail(r"/files/b$", 401)
    with pytest.raises(DriveError, match="expired"):
        dclient.get_json("/files/b")


def test_export_too_large_skips_just_that_file(fake):
    fake.folder("root", "R")
    fake.add("big", "Huge", DOC, "root", data=b"x")
    fake.add("ok", "Fine", DOC, "root", data=make_docx("Fine", ["1 onion"], ["Cook."]))
    fake.fail(r"/files/big/export", 403, reason="exportSizeLimitExceeded")
    sources, _, _ = collect(fake, "root")
    outcomes = {}
    for s in sources:
        try:
            outcomes[s.path] = len(s.load())
        except DriveError as exc:
            outcomes[s.path] = str(exc)
    assert "too large for Google to export" in outcomes["Huge.docx"] and isinstance(outcomes["Fine.docx"], int)


# ---- connection state: scopes, Drive-only vs shared token -----------------


@pytest.fixture()
def gstate(tmp_data, monkeypatch):
    """Google configured, token endpoint faked, link store in the temp dir."""
    from app.modules.shared import config

    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setattr(config, "GOOGLE_REDIRECT_URI", "http://127.0.0.1:8765/api/calendar/google/callback")
    monkeypatch.setattr(config, "FRONTEND_ORIGIN", "http://localhost:5173")
    monkeypatch.setattr(config, "THYME_SECRETS_KEY", "")
    scopes: dict[str, str] = {}  # refresh token -> scope string Google would report

    def fake_token_response(refresh: str):
        if refresh not in scopes:
            raise RuntimeError("Google token refresh failed: invalid_grant")
        return {"access_token": f"access-for-{refresh}", "scope": scopes[refresh], "expires_in": 3600}

    monkeypatch.setattr(google_client, "token_response", fake_token_response)
    access.forget()
    monkeypatch.setattr("app.modules.drive.access.get_drive_link_store", lambda: LocalDriveLinkStore(root=tmp_data / "google_drive"))
    return scopes


def settings_token(token: str | None, email: str | None = None):
    from app.modules.settings.store import get_store

    store = get_store()
    s = store.get(USER)
    s.google_refresh_token, s.google_calendar_email = token, email
    store.save(s)


def stored_token() -> str | None:
    from app.modules.settings.store import get_store

    return get_store().get(USER).google_refresh_token


def test_scopes_come_from_googles_refresh_response(gstate):
    gstate["cal"] = f"{CAL} email"
    gstate["both"] = f"{CAL} {DRIVE}"
    settings_token("cal")
    assert access.resolve(USER) is None  # Calendar-only token: no Drive
    settings_token("both", "me@example.com")
    session = access.resolve(USER)
    assert session and session.mode == "shared" and session.email == "me@example.com"


def test_drive_only_grant_is_kept_out_of_calendar_settings(gstate, tmp_data):
    gstate["drive-only"] = DRIVE
    consumed = access.record_grant(USER, {"refresh_token": "drive-only", "access_token": "a", "scope": DRIVE})
    assert consumed is True
    assert stored_token() is None  # Calendar must not look connected
    session = access.resolve(USER)
    assert session and session.mode == "own"


def test_combined_grant_is_stored_as_the_calendar_token_and_clears_the_flag(gstate, tmp_data):
    store = LocalDriveLinkStore(root=tmp_data / "google_drive")
    store.put(DriveLink(user_id=USER, disabled=True))
    assert access.record_grant(USER, {"refresh_token": "both", "scope": f"{CAL} {DRIVE}"}) is False  # caller stores it
    assert store.get(USER).disabled is False
    gstate["both"] = f"{CAL} {DRIVE}"
    settings_token("both")
    assert access.resolve(USER).mode == "shared"


def test_calendar_only_grant_is_ignored_by_drive(gstate):
    assert access.record_grant(USER, {"refresh_token": "c", "scope": CAL}) is False
    assert access.record_grant(USER, {"refresh_token": "c"}) is False  # older responses with no scope field


def test_revoked_drive_only_token_asks_to_reconnect(gstate, tmp_data):
    LocalDriveLinkStore(root=tmp_data / "google_drive").put(DriveLink(user_id=USER, refresh_token="dead"))
    assert access.resolve(USER) is None and access.needs_reconnect(USER) is True


def test_disconnect_drive_only_revokes_and_forgets(gstate, tmp_data, fake):
    store = LocalDriveLinkStore(root=tmp_data / "google_drive")
    gstate["own"] = DRIVE
    store.put(DriveLink(user_id=USER, refresh_token="own"))
    revoked: list[str] = []
    drive_client_transport = httpx.MockTransport(lambda r: (revoked.append(r.content.decode()), httpx.Response(200))[1])
    drive_client._TRANSPORT = drive_client_transport
    out = access.disconnect(USER)
    assert out["mode"] == "own" and "revoked" in out["message"] and revoked == ["token=own"]
    assert store.get(USER) is None and access.resolve(USER) is None


def test_disconnect_shared_token_stops_drive_but_leaves_calendar(gstate, tmp_data):
    gstate["both"] = f"{CAL} {DRIVE}"
    settings_token("both", "me@example.com")
    out = access.disconnect(USER)
    assert out["mode"] == "shared" and "can't remove just one permission" in out["message"]
    assert access.resolve(USER) is None  # Thyme stopped using Drive
    assert stored_token() == "both"  # Calendar token untouched
    # reconnecting Drive clears the flag
    access.record_grant(USER, {"refresh_token": "both", "scope": f"{CAL} {DRIVE}"})
    assert access.resolve(USER).mode == "shared"


def test_disconnecting_calendar_keeps_drive_working(gstate, client):
    gstate["both"] = f"{CAL} {DRIVE}"
    settings_token("both", "me@example.com")
    assert client.delete("/api/calendar/google").status_code == 200
    assert stored_token() is None  # Calendar disconnected...
    session = access.resolve(USER)
    assert session and session.mode == "own"  # ...Drive keeps the token


# ---- OAuth wiring & Calendar still works ----------------------------------


def test_drive_auth_url_requests_only_drive_and_returns_to_upload(client, gstate):
    url = client.get("/api/drive/auth-url").json()["url"]
    qs = parse_qs(urlparse(url).query)
    assert qs["scope"] == [DRIVE]
    assert qs["include_granted_scopes"] == ["true"] and qs["access_type"] == ["offline"] and qs["prompt"] == ["consent"]
    assert decode_oauth_payload(qs["state"][0]) == {"user_id": USER, "return_to": "upload"}


def test_calendar_auth_url_is_unchanged_and_never_asks_for_drive(client, gstate):
    url = client.get("/api/calendar/google/auth-url").json()["url"]
    scope = parse_qs(urlparse(url).query)["scope"][0]
    assert "calendar.readonly" in scope and "calendar.events.owned" in scope and "drive" not in scope


def test_drive_auth_url_requires_google_setup(client, tmp_data, monkeypatch):
    from app.modules.shared import config

    monkeypatch.setattr(config, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "")
    assert client.get("/api/drive/auth-url").status_code == 501
    assert client.get("/api/drive/status").json() == {"configured": False, "connected": False, "email": None, "mode": None, "needs_reconnect": False, "can_revoke": False}


def test_callback_for_a_drive_only_grant_goes_to_upload_and_not_to_calendar(client, gstate, monkeypatch):
    gstate["drive-only"] = DRIVE
    monkeypatch.setattr(google_client, "exchange_code", lambda code: {"refresh_token": "drive-only", "access_token": "a", "scope": DRIVE})
    res = client.get("/api/calendar/google/callback", params={"code": "c", "state": encode_oauth_state(USER, "upload")}, follow_redirects=False)
    assert res.status_code == 302 and res.headers["location"].endswith("/upload?google=connected")
    assert stored_token() is None
    assert client.get("/api/calendar/google/status").json()["connected"] is False  # Calendar unaffected
    assert client.get("/api/drive/status").json()["connected"] is True


def test_callback_for_a_combined_grant_connects_calendar_too(client, gstate, monkeypatch):
    gstate["both"] = f"{CAL} {DRIVE}"
    monkeypatch.setattr(google_client, "exchange_code", lambda code: {"refresh_token": "both", "access_token": "a", "scope": f"{CAL} {DRIVE}"})
    monkeypatch.setattr(google_client, "fetch_user_email", lambda t: "me@example.com")
    res = client.get("/api/calendar/google/callback", params={"code": "c", "state": encode_oauth_state(USER, "upload")}, follow_redirects=False)
    assert res.headers["location"].endswith("/upload?google=connected")
    assert stored_token() == "both"
    assert client.get("/api/calendar/google/status").json()["connected"] is True
    assert client.get("/api/drive/status").json()["mode"] == "shared"


def test_plain_calendar_callback_still_returns_to_plan(client, gstate, monkeypatch):
    monkeypatch.setattr(google_client, "exchange_code", lambda code: {"refresh_token": "r", "access_token": "a", "scope": CAL})
    monkeypatch.setattr(google_client, "fetch_user_email", lambda t: "me@example.com")
    res = client.get("/api/calendar/google/callback", params={"code": "c", "state": encode_oauth_state(USER)}, follow_redirects=False)
    assert res.headers["location"].endswith("/plan?google=connected") and stored_token() == "r"


# ---- end to end: shared-with-me folder -> job -> review -> commit ---------


@pytest.fixture()
def drive_app(client, gstate, fake, tmp_data, monkeypatch):
    from app.modules.recipes import normalize, service

    def fake_normalize(user_id, text, *, lines=None, hint=None, on_progress=None):
        return [(seg, normalize.metadata_from_rules(seg)) for seg in normalize.heuristic_segments(text)]

    monkeypatch.setattr(service, "normalize_document", fake_normalize)
    indexed: list[str] = []
    import app.modules.rag.index as index

    monkeypatch.setattr(index, "index_recipes", lambda uid, recs: indexed.extend(r.recipe_id for r in recs) or len(recs))
    store = LocalRecipeStore(root=tmp_data / "recipes")
    monkeypatch.setattr(service, "get_recipe_store", lambda: store)
    monkeypatch.setattr(si, "get_recipe_store", lambda: store)
    si._JOBS.clear()
    gstate["drive-only"] = DRIVE
    access.record_grant(USER, {"refresh_token": "drive-only", "access_token": "a", "scope": DRIVE})
    build_family_folder(fake)
    return store, indexed


def _wait(client, job_id):
    for _ in range(200):
        body = client.get(f"/api/recipes/smart-import/{job_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_import_a_shared_with_me_folder_end_to_end(client, drive_app, fake):
    store, indexed = drive_app
    # re-key the fixture folder under a realistic 28-char id so the link parser accepts it
    root_id = "1FamilyRecipesFolderIdAbc12345"
    fake.items[root_id] = {**fake.items.pop("root"), "id": root_id}
    for item in fake.items.values():
        item["parents"] = [root_id if p == "root" else p for p in item["parents"]]

    res = client.post("/api/drive/import", json={"link": f"https://drive.google.com/drive/folders/{root_id}?usp=sharing"})
    assert res.status_code == 200, res.text
    start = res.json()
    assert start["files_total"] == 7
    assert {s["reason"] for s in start["skipped"]} == {"skipped (unsupported type)", converters.PHOTO_REASON}

    done = _wait(client, start["job_id"])
    assert done["status"] == "done" and done["failed"] == []
    assert store.list_for_user(USER) == [] and indexed == []  # reviewing: nothing saved yet
    by_file = {i["source_file"]: i for i in done["items"]}
    assert set(by_file) == {
        "Dinners/Shepherd's Pie.docx", "Dinners/Lori's Pumpkin Cookies.xlsx", "Dinners/Lasagna.pdf",
        "Sides/Green Beans.docx", "Bread/Sourdough.xlsx", "Sauces/Marinara.pdf", "Misc/Extras/Gravy.docx",
    }
    assert by_file["Misc/Extras/Gravy.docx"]["folder_tags"] == ["misc", "extras"]
    assert by_file["Dinners/Lasagna.pdf"]["folder_tags"] == ["dinners"]

    picked = [{"id": i["id"]} for i in done["items"]]
    out = client.post(f"/api/recipes/smart-import/{start['job_id']}/commit", json={"items": picked}).json()
    assert len(out["imported"]) == len(done["items"]) and out["failed"] == []
    saved = store.list_for_user(USER)
    assert {r.source_doc for r in saved} == set(by_file) and all(r.user_id == USER for r in saved)
    assert store.list_for_user("shared") == []  # never the shared Thyme library
    assert len(indexed) == len(saved)


def test_import_requires_a_connection_and_a_valid_link(client, gstate, fake):
    assert client.post("/api/drive/import", json={"link": "https://example.com/x"}).status_code == 400
    r = client.post("/api/drive/import", json={"link": f"https://drive.google.com/drive/folders/{ID}"})
    assert r.status_code == 403 and "Connect Google Drive" in r.json()["detail"]


def test_import_reports_a_folder_that_is_not_shared_with_you(client, drive_app, fake):
    r = client.post("/api/drive/import", json={"link": f"https://drive.google.com/drive/folders/{ID}"})
    assert r.status_code == 404 and "doesn't have access" in r.json()["detail"]


# ---- regression: gzip-compressed Google responses -------------------------
# Google gzips replies (Content-Encoding: gzip). The client used to rebuild an httpx.Response
# from the already-decompressed bytes while keeping that header, so httpx gunzipped them a
# second time: "DecodingError: Error -3 ... incorrect header check".


def gz_response(status: int, payload: bytes, content_type: str = "application/json") -> httpx.Response:
    return httpx.Response(
        status,
        content=gzip.compress(payload),
        headers={"Content-Encoding": "gzip", "Content-Type": content_type},
    )


def use_transport(monkeypatch, handler):
    monkeypatch.setattr(drive_client, "_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(drive_client, "sleep", lambda _s: None)


def test_gzip_json_200_is_decoded_once(monkeypatch):
    body = json.dumps({"id": "abc", "name": "Family Recipes", "mimeType": FOLDER}).encode()
    use_transport(monkeypatch, lambda request: gz_response(200, body))
    assert DriveClient(lambda: "t").get_json("/files/abc") == {"id": "abc", "name": "Family Recipes", "mimeType": FOLDER}


def test_gzip_403_error_is_parsed_into_a_drivererror(monkeypatch):
    error = {"error": {"code": 403, "message": "The user does not have sufficient permissions for this file.", "errors": [{"reason": "forbidden", "message": "x"}], "status": "PERMISSION_DENIED"}}
    use_transport(monkeypatch, lambda request: gz_response(403, json.dumps(error).encode()))
    with pytest.raises(DriveError) as exc:
        DriveClient(lambda: "t").get_json("/files/abc")
    err = exc.value
    assert err.status == 403 and err.google_status == 403 and err.reason == "forbidden"
    assert "does not have sufficient permissions" in err.google_message
    assert "Google denied access" in str(err)


def test_gzip_file_download_returns_the_original_bytes(monkeypatch):
    original = make_docx("Soup", ["1 onion"], ["Cook."]) * 3  # binary, compressible
    use_transport(monkeypatch, lambda request: gz_response(200, original, "application/octet-stream"))
    assert DriveClient(lambda: "t").get_bytes("/files/abc", {"alt": "media"}, max_bytes=10_000_000) == original


def test_gzip_download_size_cap_applies_to_the_decompressed_size(monkeypatch):
    use_transport(monkeypatch, lambda request: gz_response(200, b"x" * 5000, "application/octet-stream"))
    with pytest.raises(DriveError) as exc:  # tiny on the wire, big once unpacked
        DriveClient(lambda: "t").get_bytes("/files/abc", {"alt": "media"}, max_bytes=1000)
    assert exc.value.code == "too_large"


def test_gzip_rate_limit_is_retried_and_then_decoded(monkeypatch):
    replies = [gz_response(429, json.dumps({"error": {"errors": [{"reason": "rateLimitExceeded"}]}}).encode()), gz_response(200, b'{"id": "ok"}')]
    use_transport(monkeypatch, lambda request: replies.pop(0))
    assert DriveClient(lambda: "t").get_json("/files/abc") == {"id": "ok"}


def test_error_bodies_that_are_not_json_still_give_a_friendly_error(monkeypatch):
    use_transport(monkeypatch, lambda request: gz_response(403, b"<html>Forbidden</html>", "text/html"))
    with pytest.raises(DriveError, match="Google denied access"):
        DriveClient(lambda: "t").get_json("/files/abc")
    use_transport(monkeypatch, lambda request: httpx.Response(200, content=b"not json"))
    with pytest.raises(DriveError, match="couldn't read"):
        DriveClient(lambda: "t").get_json("/files/abc")


def test_network_failure_is_a_clean_drive_error(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("down", request=request)

    use_transport(monkeypatch, boom)
    with pytest.raises(DriveError, match="Couldn't reach Google Drive") as exc:
        DriveClient(lambda: "t").get_json("/files/abc")
    assert exc.value.code == "unreachable"


def test_google_errors_are_logged_at_warning_without_tokens(monkeypatch, caplog):
    error = {"error": {"message": "Drive API has not been used in project 123 before.", "errors": [{"reason": "accessNotConfigured"}]}}
    use_transport(monkeypatch, lambda request: gz_response(403, json.dumps(error).encode()))
    with caplog.at_level(logging.WARNING, logger="thyme"):
        with pytest.raises(DriveError):
            DriveClient(lambda: "super-secret-access-token").get_json("/files/abc")
    logged = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)
    assert "accessNotConfigured" in logged and "has not been used in project" in logged and "403" in logged
    assert "super-secret-access-token" not in logged and "Bearer" not in logged


def test_walk_and_downloads_work_when_google_gzips_everything(fake):
    fake.gzip = True
    build_family_folder(fake)
    sources, skipped, _ = collect(fake, "root")
    assert len(sources) == 7
    for source in sources:  # Docs export, Sheets export and plain downloads, all gzipped
        assert source.load()


def test_import_a_gzipped_shared_with_me_folder_end_to_end(client, drive_app, fake):
    store, indexed = drive_app
    fake.gzip = True
    root_id = "1FamilyRecipesFolderIdAbc12345"
    fake.items[root_id] = {**fake.items.pop("root"), "id": root_id}
    for item in fake.items.values():
        item["parents"] = [root_id if p == "root" else p for p in item["parents"]]
    start = client.post("/api/drive/import", json={"link": f"https://drive.google.com/drive/folders/{root_id}"})
    assert start.status_code == 200, start.text
    done = _wait(client, start.json()["job_id"])
    assert done["status"] == "done" and done["failed"] == [] and len(done["items"]) == 7


# ---- /api/drive/import never answers 500 -----------------------------------


@pytest.mark.parametrize(
    "setup, expected_status, expected_text",
    [
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 403, "accessNotConfigured", message="Google Drive API has not been used in project 1 before."), 403, "isn't enabled"),
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 403, "forbidden", message="No."), 403, "Google denied access"),
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 404, "notFound"), 404, "doesn't have access"),
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 401, "authError"), 401, "Reconnect Google Drive"),
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 429, "rateLimitExceeded", times=20), 429, "limiting requests"),
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 500, "backendError", times=20), 400, "had a problem"),
        (lambda f: f.fail(r"/files/1FolderIdThatIsLongEnough$", 400, "badRequest", message="Bad."), 400, "couldn't read that request"),
    ],
)
def test_import_returns_a_friendly_4xx_json_error_never_a_500(client, drive_app, fake, setup, expected_status, expected_text):
    fake.gzip = True
    setup(fake)
    res = client.post("/api/drive/import", json={"link": "https://drive.google.com/drive/folders/1FolderIdThatIsLongEnough"})
    assert res.status_code == expected_status, res.text
    assert expected_text in res.json()["detail"]


def test_an_unexpected_crash_is_a_friendly_400_and_is_logged(client, drive_app, monkeypatch, caplog):
    def explode(*args, **kwargs):
        raise RuntimeError("something internal")

    monkeypatch.setattr(walker, "get_item", explode)
    with caplog.at_level(logging.ERROR, logger="thyme"):
        res = client.post("/api/drive/import", json={"link": f"https://drive.google.com/drive/folders/{ID}"})
    assert res.status_code == 400 and "Something went wrong reading Google Drive" in res.json()["detail"]
    assert any("failed unexpectedly" in r.getMessage() for r in caplog.records)
