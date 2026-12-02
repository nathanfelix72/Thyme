"""Turn non-PDF documents into TEXT lines for the existing recipe pipeline.

Converters only produce text (as DocLine, the same type PDF extraction yields).
Boundary finding, verbatim slicing and field extraction all stay in
normalize.py — there is no second parser here and nothing is rewritten.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.modules.recipes.extract import DocLine, extract_lines

# Extensions the pipeline can read (stage 2 adds images).
TEXT_EXTS = (".pdf", ".txt", ".md")
OFFICE_EXTS = (".docx", ".xlsx", ".csv")
DATA_EXTS = (".json",)
SUPPORTED_EXTS = TEXT_EXTS + OFFICE_EXTS + DATA_EXTS
# Photos are accepted, but reading them needs the (not yet built) vision stage.
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")
PHOTO_REASON = "photo: reading photos is coming soon"

MAX_JSON_TEXT_CHARS = 400_000  # pretty-printed non-recipe JSON must fit what the pipeline can read
MAX_JSON_RECIPES = 200

# docx/xlsx are zip files: refuse ones that would inflate past this.
MAX_OFFICE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_XLSX_SHEETS = 30
MAX_ROWS_PER_SHEET = 5000
MAX_CELL_CHARS = 2000


class ConversionError(ValueError):
    """A file could not be read; the message is safe to show to the user."""


@dataclass
class Section:
    """One independently-segmented source: a whole file, or one spreadsheet sheet."""

    name: str | None
    lines: list[DocLine] = field(default_factory=list)
    image_url: str | None = None  # the source's own picture link (JSON-LD `image`), never downloaded
    # Set when a JSON Recipe is complete enough to skip the AI (see structured.py).
    structured: Any = None

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


def extension(filename: str) -> str:
    name = (filename or "").lower().rsplit("/", 1)[-1]
    return name[name.rfind(".") :] if "." in name else ""


def convert_sections(filename: str, data: bytes) -> list[Section]:
    """File bytes -> text sections. PDF/TXT/MD go through the existing extractor."""
    ext = extension(filename)
    if ext == ".docx":
        return [Section(None, docx_lines(data))]
    if ext == ".xlsx":
        return xlsx_sections(data)
    if ext == ".json":
        return json_sections(data)
    if ext == ".csv":
        return [Section(None, csv_lines(data))]
    return [Section(None, extract_lines(filename, data))]


def convert_to_lines(filename: str, data: bytes) -> list[DocLine]:
    """Single flat line list (sections joined). Used by extract_lines()."""
    sections = convert_sections(filename, data)
    if len(sections) == 1:
        return sections[0].lines
    lines: list[DocLine] = []
    for section in sections:
        if lines:
            lines.append(DocLine(""))
        lines.extend(section.lines)
    return lines


# ---- shared helpers -------------------------------------------------------


def check_office_zip(data: bytes) -> None:
    """docx/xlsx are zips: bound what they inflate to before any parser opens them."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            total = sum(info.file_size for info in zf.infolist())
    except zipfile.BadZipFile as exc:
        raise ConversionError("This file is damaged or is not a real Office document.") from exc
    if total > MAX_OFFICE_UNCOMPRESSED_BYTES:
        raise ConversionError("This document is too large once unpacked.")


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.6g}"
    if isinstance(value, (datetime, date)):
        return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    return _squash(str(value))[:MAX_CELL_CHARS]


def _row_line(cells: list[Any]) -> str:
    """Cells joined with spaces: ["2", "cups", "flour"] -> "2 cups flour"."""
    return " ".join(part for part in (_cell_text(c) for c in cells) if part)


# ---- docx -----------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _numbering_format(document: Any, num_id: int, level: int) -> str:
    """'bullet', 'decimal', ... for a list paragraph; '' when it can't be read."""
    try:
        root = document.part.numbering_part.element
        nums = root.xpath(f"w:num[@w:numId='{num_id}']")
        if not nums:
            return ""
        abstract_id = nums[0].xpath("w:abstractNumId/@w:val")[0]
        abstracts = root.xpath(f"w:abstractNum[@w:abstractNumId='{abstract_id}']")
        levels = abstracts[0].xpath(f"w:lvl[@w:ilvl='{level}']/w:numFmt/@w:val")
        return str(levels[0]) if levels else ""
    except Exception:  # noqa: BLE001 — fall back to a plain bullet
        return ""


def _is_heading(paragraph: Any) -> bool:
    style = (getattr(paragraph.style, "name", "") or "").lower()
    if style.startswith("heading") or style == "title":
        return True
    runs = [r for r in paragraph.runs if r.text.strip()]
    text = paragraph.text.strip()
    return bool(runs) and len(text) <= 80 and all(r.bold for r in runs)


def docx_lines(data: bytes) -> list[DocLine]:
    """Headings stay on their own (bold) line; lists keep "- " / "1." markers."""
    check_office_zip(data)
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = Document(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise ConversionError("Could not open this Word document.") from exc

    lines: list[DocLine] = []
    counters: dict[tuple[int, int], int] = {}

    def add_blank() -> None:
        if lines and lines[-1].text != "":
            lines.append(DocLine(""))

    for child in document.element.body.iterchildren():
        if child.tag == f"{_W}p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                add_blank()
                continue
            num_pr = paragraph._p.pPr.numPr if paragraph._p.pPr is not None else None
            style = (getattr(paragraph.style, "name", "") or "").lower()
            if num_pr is not None and num_pr.numId is not None:
                num_id = int(num_pr.numId.val)
                level = int(num_pr.ilvl.val) if num_pr.ilvl is not None else 0
                kind = _numbering_format(document, num_id, level)
                indent = "  " * level
                if kind and kind != "bullet" and kind != "none":
                    counters[(num_id, level)] = counters.get((num_id, level), 0) + 1
                    lines.append(DocLine(f"{indent}{counters[(num_id, level)]}. {text}"))
                else:
                    lines.append(DocLine(f"{indent}- {text}"))
                continue
            if style.startswith("list number"):
                counters[(-1, 0)] = counters.get((-1, 0), 0) + 1
                lines.append(DocLine(f"{counters[(-1, 0)]}. {text}"))
                continue
            if style.startswith("list"):
                lines.append(DocLine(f"- {text}"))
                continue
            counters.clear()  # a normal paragraph ends any numbered run
            lines.append(DocLine(text, bold=_is_heading(paragraph)))
        elif child.tag == f"{_W}tbl":
            table = Table(child, document)
            for row in table.rows:
                cells: list[str] = []
                last_tc = None
                for cell in row.cells:
                    if cell._tc is last_tc:  # merged cells repeat
                        continue
                    last_tc = cell._tc
                    cells.append(cell.text)
                line = _row_line(cells)
                if line:
                    lines.append(DocLine(line))
            add_blank()
    while lines and lines[-1].text == "":
        lines.pop()
    return lines


# ---- xlsx / csv -----------------------------------------------------------


def xlsx_sections(data: bytes) -> list[Section]:
    """One section per visible sheet, one line per non-empty row."""
    check_office_zip(data)
    try:
        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ConversionError("Could not open this spreadsheet.") from exc
    try:
        sheets = [ws for ws in workbook.worksheets if ws.sheet_state == "visible"][:MAX_XLSX_SHEETS]
        sections: list[Section] = []
        for sheet in sheets:
            lines: list[DocLine] = []
            for index, row in enumerate(sheet.iter_rows(values_only=True)):
                if index >= MAX_ROWS_PER_SHEET:
                    break
                line = _row_line(list(row))
                if line:
                    lines.append(DocLine(line))
            if not lines:
                continue
            if len(sheets) > 1:
                lines.insert(0, DocLine(sheet.title, bold=True))  # sheet name is usually the recipe name
            sections.append(Section(sheet.title, lines))
        return sections
    finally:
        workbook.close()


def csv_lines(data: bytes) -> list[DocLine]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover — cp1252 maps almost everything
        text = data.decode("utf-8", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    lines: list[DocLine] = []
    for index, row in enumerate(csv.reader(io.StringIO(text), dialect)):
        if index >= MAX_ROWS_PER_SHEET:
            break
        line = _row_line(row)
        if line:
            lines.append(DocLine(line))
    return lines


# ---- json -----------------------------------------------------------------


def _find_recipes(node: Any, found: list[dict], depth: int = 0) -> None:
    """schema.org Recipe objects anywhere in the JSON: a single object, a list, an @graph, an
    ItemList, or nested a few levels deep. A found recipe is not searched inside."""
    from app.modules.recipes.web import _is_recipe

    if depth > 8 or len(found) >= MAX_JSON_RECIPES:
        return
    if isinstance(node, list):
        for item in node:
            _find_recipes(item, found, depth + 1)
    elif isinstance(node, dict):
        if _is_recipe(node):
            found.append(node)
            return
        for value in node.values():
            if isinstance(value, (dict, list)):
                _find_recipes(value, found, depth + 1)


def json_sections(data: bytes) -> list[Section]:
    """Recipe JSON / JSON-LD -> text sections, one per recipe, mapped the same way web import maps
    a page's JSON-LD (name, ingredients, instructions...). Any other JSON is pretty-printed.
    Either way the result is just text for the normal pipeline: nothing is rewritten."""
    import json as jsonlib

    from app.modules.recipes import structured
    from app.modules.recipes.web import _image_candidates, _usable_image, jsonld_to_text

    try:
        text = data.decode("utf-8-sig")
        document = jsonlib.loads(text)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ConversionError("This file isn't valid JSON.") from exc

    recipes: list[dict] = []
    _find_recipes(document, recipes)
    if recipes:
        sections: list[Section] = []
        for node in recipes:
            lines = [DocLine(line) for line in jsonld_to_text(node).splitlines()]
            if lines:
                lines[0].bold = True  # the recipe name, like a heading
            image = next((u for u in (_usable_image(c, "") for c in _image_candidates(node.get("image"))) if u), None)
            sections.append(
                Section(_squash(str(node.get("name") or "")) or None, lines, image, structured=structured.from_jsonld(node))
            )
        return sections

    pretty = jsonlib.dumps(document, indent=2, ensure_ascii=False)
    if len(pretty) > MAX_JSON_TEXT_CHARS:
        raise ConversionError("This JSON is too large to read as a recipe.")
    return [Section(None, [DocLine(line) for line in pretty.splitlines()])]
