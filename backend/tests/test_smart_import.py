"""Smart import (stage 1): converters, safe zip walking, duplicates, review-before-save.

Small generated fixtures only: no network, and the LLM step is replaced by the
rule-based segmenter so the real converter -> pipeline glue still runs.
"""

from __future__ import annotations

import io
import time
import zipfile

import pytest
from docx import Document
from openpyxl import Workbook

from app.modules.recipes import converters, smart_import as si
from app.modules.recipes.converters import ConversionError
from app.modules.recipes.store import LocalRecipeStore

USER = "local-dev"

PUMPKIN = """Lori's Pumpkin Cookies

Ingredients
2 cups flour
1 cup pumpkin puree
1 cup sugar
1 teaspoon cinnamon
1/2 cup butter

Instructions
1. Mix everything.
2. Bake at 350 for 12 minutes.
"""
STEW = """Shepherd's Pie

Ingredients
1 pound ground beef
2 cups mashed potatoes
1 cup frozen peas
1 onion
2 cloves garlic

Instructions
1. Brown the beef.
2. Top with potatoes and bake.
"""


# ---- fixtures -------------------------------------------------------------


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def make_docx(title: str, bullets: list[str], steps: list[str], table: list[list[str]] | None = None) -> bytes:
    doc = Document()
    doc.add_heading(title, level=1)
    doc.add_paragraph("Ingredients")
    for b in bullets:
        doc.add_paragraph(b, style="List Bullet")
    doc.add_paragraph("Instructions")
    for s in steps:
        doc.add_paragraph(s, style="List Number")
    if table:
        t = doc.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, cell in enumerate(row):
                t.cell(r, c).text = cell
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def make_xlsx(sheets: dict[str, list[list]], hidden: tuple[str, ...] = ()) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
        if name in hidden:
            ws.sheet_state = "hidden"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@pytest.fixture()
def pipeline(tmp_data, monkeypatch):
    """Rule-based segmenting instead of the LLM; index writes recorded."""
    from app.modules.recipes import normalize, service

    def fake_normalize(user_id, text, *, lines=None, hint=None, on_progress=None):
        return [(seg, normalize.metadata_from_rules(seg)) for seg in normalize.heuristic_segments(text)]

    monkeypatch.setattr(service, "normalize_document", fake_normalize)
    monkeypatch.setattr(normalize, "_user_model", lambda *_args, **_kwargs: None)
    indexed: list[str] = []
    import app.modules.rag.index as index

    monkeypatch.setattr(index, "index_recipes", lambda uid, recs: indexed.extend(r.recipe_id for r in recs) or len(recs))
    store = LocalRecipeStore(root=tmp_data / "recipes")
    monkeypatch.setattr(service, "get_recipe_store", lambda: store)
    monkeypatch.setattr(si, "get_recipe_store", lambda: store)
    si._JOBS.clear()
    return store, indexed


def run_job(files: dict[str, bytes | str], store) -> si.Job:
    sources, skipped = si.collect_sources([(name, data if isinstance(data, bytes) else data.encode()) for name, data in files.items()])
    return si.start_job(USER, sources, skipped, store=store, background=False)


# ---- converters -----------------------------------------------------------


def test_docx_keeps_headings_lists_steps_and_tables():
    data = make_docx("Shepherd's Pie", ["1 pound beef", "2 cups potatoes"], ["Brown the beef.", "Bake."], [["1", "cup", "peas"]])
    lines = converters.docx_lines(data)
    text = [l.text for l in lines]
    assert text[0] == "Shepherd's Pie" and lines[0].bold  # heading is a bold line
    assert "- 1 pound beef" in text and "- 2 cups potatoes" in text
    assert "1. Brown the beef." in text and "2. Bake." in text
    assert "1 cup peas" in text  # table row -> one line
    assert text.count("") == len([t for t in text if t == ""])  # no crash on blanks


def test_docx_rejects_garbage():
    with pytest.raises(ConversionError):
        converters.docx_lines(b"not a word file")


def test_office_zip_bomb_is_refused():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"\0" * (converters.MAX_OFFICE_UNCOMPRESSED_BYTES + 1024))
    with pytest.raises(ConversionError):
        converters.docx_lines(buf.getvalue())


def test_xlsx_one_line_per_row_and_each_sheet_is_a_section():
    data = make_xlsx(
        {
            "Pumpkin Cookies": [["2", "cups", "flour"], [None, None, None], ["1.0", "cup", "sugar"], [0.5, "cup", "butter"]],
            "Banana Bread": [["3", "bananas"]],
            "Scratch": [["x"]],
        },
        hidden=("Scratch",),
    )
    sections = converters.xlsx_sections(data)
    assert [s.name for s in sections] == ["Pumpkin Cookies", "Banana Bread"]  # hidden sheet dropped
    lines = [l.text for l in sections[0].lines]
    assert lines == ["Pumpkin Cookies", "2 cups flour", "1.0 cup sugar", "0.5 cup butter"]  # title line, blank row skipped
    assert sections[0].lines[0].bold


def test_xlsx_numbers_lose_trailing_zero_and_single_sheet_has_no_title_line():
    data = make_xlsx({"Sheet1": [[2.0, "cups", "flour"]]})
    (section,) = converters.xlsx_sections(data)
    assert [l.text for l in section.lines] == ["2 cups flour"]


def test_csv_delimiter_sniffing_blank_rows_and_bom():
    data = "\ufeff2;cups;flour\n\n;;\n1;cup;sugar\n".encode("utf-8")
    assert [l.text for l in converters.csv_lines(data)] == ["2 cups flour", "1 cup sugar"]
    assert [l.text for l in converters.csv_lines("1,cup,café\n".encode("cp1252"))] == ["1 cup café"]


def test_extract_lines_routes_new_types_but_keeps_text_files():
    from app.modules.recipes.extract import extract_lines

    assert extract_lines("a.csv", b"1,cup,rice\n")[0].text == "1 cup rice"
    assert extract_lines("a.txt", b"hello\n")[0].text == "hello"
    assert extract_lines("a.docx", make_docx("T", ["x"], ["y"]))[0].text == "T"


# ---- zip walking ----------------------------------------------------------


def test_folders_become_tags_and_drive_root_folder_is_dropped():
    data = make_zip(
        {
            "Recipes-20261201T1/Dinners/Shepherd's Pie.txt": STEW,
            "Recipes-20261201T1/Dinners/Italian/Lasagna.txt": STEW,
            "Recipes-20261201T1/Desserts/Pie.txt": PUMPKIN,
            "Recipes-20261201T1/Top Level.txt": PUMPKIN,
        }
    )
    sources, skipped = si.walk_zip(data)
    tags = {s.path: s.tags for s in sources}
    assert tags["Dinners/Shepherd's Pie.txt"] == ["dinners"]  # NOT ["recipes-20261201t1", "dinners"]
    assert tags["Dinners/Italian/Lasagna.txt"] == ["dinners", "italian"]
    assert tags["Desserts/Pie.txt"] == ["desserts"]
    assert tags["Top Level.txt"] == []
    assert skipped == []


def test_root_folder_is_kept_when_entries_do_not_share_one():
    data = make_zip({"Dinners/a.txt": STEW, "Desserts/b.txt": PUMPKIN, "loose.txt": STEW})
    sources, _ = si.walk_zip(data)
    assert {s.path: s.tags for s in sources} == {"Dinners/a.txt": ["dinners"], "Desserts/b.txt": ["desserts"], "loose.txt": []}


def test_junk_ignored_and_unsupported_reported():
    data = make_zip(
        {
            "Drive/Dinners/a.txt": STEW,
            "Drive/__MACOSX/Dinners/._a.txt": "junk",
            "Drive/.DS_Store": "junk",
            "Drive/Dinners/Thumbs.db": "junk",
            "Drive/Dinners/~$a.docx": "junk",
            "Drive/Dinners/photo.jpg": b"\xff\xd8",
            "Drive/Dinners/clip.mov": b"x",
            "Drive/Dinners/nested.zip": make_zip({"x.txt": "x"}),
        }
    )
    sources, skipped = si.walk_zip(data)
    assert [s.path for s in sources] == ["Dinners/a.txt"]
    assert {(s.path, s.reason) for s in skipped} == {
        ("Dinners/photo.jpg", converters.PHOTO_REASON),  # accepted, but reading photos is coming soon
        ("Dinners/clip.mov", "skipped (unsupported type)"),
        ("Dinners/nested.zip", "skipped (nested zip)"),
    }


def test_path_traversal_and_absolute_paths_are_never_trusted():
    data = make_zip(
        {
            "../../evil.txt": "x",
            "/etc/passwd.txt": "x",
            "C:/Windows/evil.txt": "x",
            "a/../../b.txt": "x",
            "ok/fine.txt": STEW,
        }
    )
    sources, skipped = si.walk_zip(data)
    assert [s.path for s in sources] == ["fine.txt"] or [s.path for s in sources] == ["ok/fine.txt"]
    assert len([s for s in skipped if s.reason == "skipped (unsafe path)"]) == 4


def test_backslash_paths_are_normalised():
    sources, _ = si.walk_zip(make_zip({"Dinners\\a.txt": STEW, "Dinners\\b.txt": STEW}))
    # A single folder holding files directly is a real folder, not a Drive wrapper: it stays a tag.
    assert sorted((s.path, tuple(s.tags)) for s in sources) == [("Dinners/a.txt", ("dinners",)), ("Dinners/b.txt", ("dinners",))]


def test_wrapper_folder_without_subfolders_is_kept_and_with_subfolders_is_dropped():
    flat, _ = si.walk_zip(make_zip({"Recipes-1/a.txt": STEW}))
    assert flat[0].tags == ["recipes-1"]
    nested, _ = si.walk_zip(make_zip({"Recipes-1/a.txt": STEW, "Recipes-1/Dinners/b.txt": STEW}))
    assert {s.path: s.tags for s in nested} == {"a.txt": [], "Dinners/b.txt": ["dinners"]}


def test_too_many_files_rejects_the_zip(monkeypatch):
    monkeypatch.setattr(si, "MAX_FILES", 3)
    with pytest.raises(si.SmartImportError, match="limit is 3"):
        si.walk_zip(make_zip({f"d/{i}.txt": "x" for i in range(4)}))


def test_oversized_zip_is_rejected(monkeypatch):
    monkeypatch.setattr(si, "MAX_REQUEST_BYTES", 100)
    with pytest.raises(si.SmartImportError, match="50 MB"):
        si.walk_zip(make_zip({"a.txt": "x" * 500}))


def test_not_a_zip_is_rejected():
    with pytest.raises(si.SmartImportError, match="not a valid zip"):
        si.walk_zip(b"hello")


def test_per_file_and_total_uncompressed_caps(monkeypatch):
    monkeypatch.setattr(si, "MAX_FILE_BYTES", 100)
    sources, skipped = si.walk_zip(make_zip({"d/big.txt": "x" * 500, "d/small.txt": "ok"}))
    assert [s.path for s in sources] == ["d/small.txt"]
    assert skipped[0].reason == "skipped (file over 10 MB)"
    monkeypatch.setattr(si, "MAX_FILE_BYTES", 10_000)
    monkeypatch.setattr(si, "MAX_TOTAL_UNCOMPRESSED_BYTES", 150)
    with pytest.raises(si.SmartImportError, match="too large once unpacked"):
        si.walk_zip(make_zip({"d/a.txt": "x" * 100, "d/b.txt": "y" * 100}))


def test_compression_bomb_entry_is_skipped():
    bomb = b"\0" * (si.RATIO_MIN_BYTES * 3)  # ~3 MB of zeros compresses by >1000:1
    sources, skipped = si.walk_zip(make_zip({"d/bomb.txt": bomb, "d/ok.txt": "fine"}))
    assert [s.path for s in sources] == ["d/ok.txt"]
    assert skipped[0].reason == "skipped (suspicious compression ratio)"


def test_encrypted_entries_are_skipped():
    raw = bytearray(make_zip({"d/secret.txt": "x", "d/ok.txt": "fine"}))
    # Set the "encrypted" bit (general-purpose flag, offset 8) in secret.txt's central-directory record.
    at = raw.index(b"PK\x01\x02")
    while raw[at + 46 : at + 46 + len(b"d/secret.txt")] != b"d/secret.txt":
        at = raw.index(b"PK\x01\x02", at + 1)
    raw[at + 8] |= 0x1
    sources, skipped = si.walk_zip(bytes(raw))
    assert [s.path for s in sources] == ["d/ok.txt"]
    assert skipped[0].reason == "skipped (password-protected)"


def test_standalone_files_and_mixed_uploads():
    sources, skipped = si.collect_sources(
        [("a/b/Soup.txt", b"soup"), ("pic.jpg", b"x"), ("movie.mov", b"x"), ("stuff.zip", make_zip({"Folder/x.txt": "x", "Folder/y.txt": "y"}))]
    )
    assert sorted(s.path for s in sources) == ["Folder/x.txt", "Folder/y.txt", "Soup.txt"]  # client paths reduced to the file name
    assert [(s.path, s.reason) for s in skipped] == [
        ("pic.jpg", converters.PHOTO_REASON),
        ("movie.mov", "skipped (unsupported type)"),
    ]


# ---- duplicate detection --------------------------------------------------


def test_title_normalisation_and_similarity():
    assert si.normalize_title("Lori's Pumpkin Cookies.xlsx") == si.normalize_title("lori's pumpkin cookies recipe.pdf")
    assert si.is_duplicate("Lori's Pumpkin Cookies", [], "Loris Pumpkin Cookies", [])
    assert not si.is_duplicate("Shepherd's Pie", [], "Pumpkin Cookies", [])


def test_different_titles_with_same_ingredients_are_duplicates():
    ids = ["beef", "potato", "peas", "onion"]
    assert si.is_duplicate("Cottage Pie Bake", ids, "Cottage Pie", ids)
    assert not si.is_duplicate("Beef Stew", ids, "Pie Tart", ["flour", "butter", "egg"])


# ---- review-before-save ---------------------------------------------------


def test_nothing_is_saved_or_indexed_until_commit(pipeline):
    store, indexed = pipeline
    job = run_job({"Dinners/Shepherd's Pie.txt": STEW, "Dinners/Lori's Pumpkin Cookies.txt": PUMPKIN}, store)
    assert job.status == "done" and len(job.items) == 2
    assert store.list_for_user(USER) == [] and indexed == []  # parsed, but not saved


def test_job_items_carry_tags_source_and_warnings(pipeline):
    store, _ = pipeline
    zip_bytes = make_zip({"Drive/Dinners/Shepherd's Pie.txt": STEW})
    job = run_job({"export.zip": zip_bytes}, store)
    (item,) = job.items
    assert item.source_file == "Dinners/Shepherd's Pie.txt"
    assert item.folder_tags == ["dinners"] and "dinners" in item.recipe.tags
    assert any("servings" in w for w in item.warnings)  # STEW has no servings line
    assert item.recipe.source_doc == "Dinners/Shepherd's Pie.txt" and item.recipe.user_id == USER


def test_duplicates_within_the_import_preselect_one_copy(pipeline):
    store, _ = pipeline
    short = PUMPKIN.split("Instructions")[0]  # same recipe, but with fewer details
    job = run_job({"Lori's Pumpkin Cookies.txt": PUMPKIN, "Lori's Pumpkin Cookies.md": short, "Shepherd's Pie.txt": STEW}, store)
    by_file = {i.source_file: i for i in job.items}
    assert len(job.items) == 3
    flagged = [i for i in job.items if i.duplicate_kind == "import"]
    assert len(flagged) == 1 and flagged[0].selected is False and "Pumpkin" in flagged[0].duplicate_of
    kept = [i for i in job.items if "Pumpkin" in i.title and i.selected]
    assert len(kept) == 1  # exactly one copy pre-selected
    assert by_file["Shepherd's Pie.txt"].selected is True


def test_already_in_library_is_flagged_and_unselected(pipeline):
    store, _ = pipeline
    first = run_job({"Shepherd's Pie.txt": STEW}, store)
    si.commit(first, [{"id": first.items[0].id}], store=store)
    second = run_job({"Shepherds Pie.txt": STEW}, store)
    (item,) = second.items
    assert item.duplicate_kind == "library" and item.selected is False and item.duplicate_of == first.items[0].title


def test_commit_saves_only_chosen_items_with_edits_and_indexes_them(pipeline):
    store, indexed = pipeline
    job = run_job({"Shepherd's Pie.txt": STEW, "Lori's Pumpkin Cookies.txt": PUMPKIN}, store)
    pie = next(i for i in job.items if "Shepherd" in i.title)
    result = si.commit(job, [{"id": pie.id, "title": "  Best Shepherd's Pie  ", "tags": ["Family", " dinners ", ""]}], store=store)
    assert [r["title"] for r in result.imported] == ["Best Shepherd's Pie"] and result.failed == [] and result.not_selected == 1
    (saved,) = store.list_for_user(USER)
    assert saved.title == "Best Shepherd's Pie" and saved.tags[:2] == ["Family", "dinners"]
    assert saved.user_id == USER and saved.source_doc == "Shepherd's Pie.txt"
    assert indexed == [saved.recipe_id]
    assert store.list_for_user("shared") == []  # never the shared Thyme library


def test_commit_rejects_unknown_ids_and_double_imports(pipeline):
    store, _ = pipeline
    job = run_job({"Shepherd's Pie.txt": STEW}, store)
    item_id = job.items[0].id
    ok = si.commit(job, [{"id": item_id}], store=store)
    again = si.commit(job, [{"id": item_id}, {"id": "nope"}], store=store)
    assert len(ok.imported) == 1
    assert {f["reason"] for f in again.failed} == {"already imported", "not part of this import"}
    assert len(store.list_for_user(USER)) == 1


def test_unmatched_ingredients_are_saved_flagged_in_needs_check_not_blocked(pipeline):
    store, indexed = pipeline
    text = STEW.replace("1 onion", "1 cup zzyzx berries")
    job = run_job({"Odd Pie.txt": text}, store)
    (item,) = job.items
    assert item.selected is True  # no longer left unticked
    assert any("to check" in w for w in item.warnings)
    result = si.commit(job, [{"id": item.id}], store=store)
    assert len(result.imported) == 1 and result.failed == []
    (saved,) = store.list_for_user(USER)
    assert any("zzyzx" in c for c in saved.needs_check)  # flagged for resolve-gaps
    assert any(i.name == "zzyzx berries" and not i.ingredient_id for i in saved.ingredients)
    assert indexed == [saved.recipe_id]


def test_a_made_up_ingredient_id_is_still_refused(pipeline):
    store, _ = pipeline
    job = run_job({"Shepherd's Pie.txt": STEW}, store)
    item = job.items[0]
    item.recipe.ingredients[0] = item.recipe.ingredients[0].model_copy(update={"ingredient_id": "not_a_real_id"})
    result = si.commit(job, [{"id": item.id}], store=store)
    assert result.imported == [] and "ingredient database" in result.failed[0]["reason"]
    assert store.list_for_user(USER) == []


def test_commit_refused_while_running(pipeline):
    store, _ = pipeline
    job = si.Job(id="j", user_id=USER, files_total=1, skipped=[])
    with pytest.raises(si.SmartImportError):
        si.commit(job, [], store=store)


def test_bad_file_does_not_stop_the_rest(pipeline):
    store, _ = pipeline
    job = run_job({"broken.docx": b"not a docx", "Shepherd's Pie.txt": STEW}, store)
    assert job.status == "done" and len(job.items) == 1
    assert job.failed and job.failed[0].path == "broken.docx"


def test_spreadsheet_sheets_are_separate_recipes(pipeline):
    store, _ = pipeline
    data = make_xlsx({"Pumpkin Cookies": [[ln] for ln in PUMPKIN.splitlines() if ln.strip()], "Shepherd's Pie": [[ln] for ln in STEW.splitlines() if ln.strip()]})
    job = run_job({"Family Book.xlsx": data}, store)
    assert sorted(i.source_file for i in job.items) == ["Family Book.xlsx", "Family Book.xlsx"]
    assert sorted(i.recipe.source_doc for i in job.items) == ["Family Book.xlsx [Pumpkin Cookies]", "Family Book.xlsx [Shepherd's Pie]"]


# ---- progress / ETA -------------------------------------------------------


def test_eta_appears_only_after_the_first_file_finishes():
    job = si.Job(id="j", user_id=USER, files_total=5, skipped=[])
    job.started = time.time() - 30
    assert job.eta_seconds() is None  # nothing finished yet
    job.files_done = 1
    assert 110 <= job.eta_seconds() <= 130  # ~30 s/file x 4 left
    job.files_done = 5
    assert job.eta_seconds() == 0
    job.status = "done"
    assert job.eta_seconds() is None


# ---- API ------------------------------------------------------------------


def _wait(client, job_id, headers=None):
    for _ in range(100):
        body = client.get(f"/api/recipes/smart-import/{job_id}", headers=headers).json()
        if body["status"] != "running":
            return body
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_api_roundtrip_review_then_commit(client, pipeline):
    store, indexed = pipeline
    zip_bytes = make_zip({"Drive/Dinners/Shepherd's Pie.txt": STEW, "Drive/Dinners/Lori's Pumpkin Cookies.txt": PUMPKIN, "Drive/cover.jpg": b"x"})
    res = client.post("/api/recipes/smart-import", files=[("files", ("export.zip", zip_bytes, "application/zip"))])
    assert res.status_code == 200, res.text
    start = res.json()
    assert start["files_total"] == 2 and start["skipped"] == [{"path": "cover.jpg", "reason": converters.PHOTO_REASON}]

    done = _wait(client, start["job_id"])
    assert done["status"] == "done" and done["percent"] == 100 and len(done["items"]) == 2
    assert store.list_for_user(USER) == []  # review step: still nothing saved
    first = done["items"][0]
    detail = client.get(f"/api/recipes/smart-import/{start['job_id']}/items/{first['id']}").json()
    assert detail["raw_text"]

    commit = client.post(
        f"/api/recipes/smart-import/{start['job_id']}/commit",
        json={"items": [{"id": first["id"], "title": "Renamed", "tags": ["x"]}]},
    ).json()
    assert [i["title"] for i in commit["imported"]] == ["Renamed"] and commit["not_selected"] == 1
    assert any(s["reason"] == converters.PHOTO_REASON for s in commit["skipped"])
    assert [r.title for r in store.list_for_user(USER)] == ["Renamed"] and len(indexed) == 1


def test_api_jobs_are_private_and_one_at_a_time(client, pipeline):
    res = client.post("/api/recipes/smart-import", files=[("files", ("a.txt", STEW.encode(), "text/plain"))])
    job_id = res.json()["job_id"]
    _wait(client, job_id)
    assert client.get(f"/api/recipes/smart-import/{job_id}", headers={"X-User-Id": "someone-else"}).status_code == 404
    assert client.post(f"/api/recipes/smart-import/{job_id}/commit", json={"items": []}, headers={"X-User-Id": "someone-else"}).status_code == 404

    si._JOBS[job_id].status = "running"
    again = client.post("/api/recipes/smart-import", files=[("files", ("b.txt", STEW.encode(), "text/plain"))])
    assert again.status_code == 400 and "already have an import running" in again.json()["detail"]
    si._JOBS[job_id].status = "done"


def test_api_rejects_empty_and_oversized_uploads(client, pipeline, monkeypatch):
    empty = client.post("/api/recipes/smart-import", data={"text": "   "})
    assert empty.status_code == 400 and "Add a file, a link, or paste a recipe" in empty.json()["detail"]
    # Only a photo: nothing to import, but the job finishes at once so the summary can say why.
    only_photo = client.post("/api/recipes/smart-import", files=[("files", ("pic.jpg", b"x", "image/jpeg"))])
    assert only_photo.status_code == 200 and only_photo.json()["files_total"] == 0
    done = _wait(client, only_photo.json()["job_id"])
    assert done["status"] == "done" and done["items"] == [] and done["skipped"][0]["reason"] == converters.PHOTO_REASON
    monkeypatch.setattr(si, "MAX_REQUEST_BYTES", 10)
    big = client.post("/api/recipes/smart-import", files=[("files", ("a.txt", b"x" * 50, "text/plain"))])
    assert big.status_code == 413


def test_api_cancel_stops_the_job(client, pipeline):
    store, _ = pipeline
    job = si.Job(id="cancelme", user_id=USER, files_total=3, skipped=[])
    si._JOBS[job.id] = job
    assert client.delete("/api/recipes/smart-import/cancelme").status_code == 200
    assert job.cancel.is_set()
