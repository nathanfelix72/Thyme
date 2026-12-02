"""Extract plain text from uploaded recipe documents."""

from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO
from typing import Any


_COMPACT_MEASURE_RE = re.compile(
    r"(?i)(?P<quantity>\d+(?:\.\d+)?)(?P<unit>tablespoons?|tbsps?|tbsp|"
    r"teaspoons?|tsps?|tsp|cups?|ounces?|oz|pounds?|lbs?|grams?|g|"
    r"milliliters?|ml|kilograms?|kg)(?=[A-Za-z])"
)


def _space_compact_measurements(text: str) -> str:
    """Repair PDF text runs that omit spaces between amount, unit, and name."""
    text = _COMPACT_MEASURE_RE.sub(
        lambda match: f"{match.group('quantity')} {match.group('unit')} ", text
    )
    # Some print layouts also join a bare count to a capitalized ingredient.
    return re.sub(r"(?<=\d)(?=[A-Z])", " ", text)


@dataclass
class DocLine:
    text: str
    bold: bool = False
    page_number: int | None = None


def extract_lines(filename: str, data: bytes) -> list[DocLine]:
    """Return document lines, with bold flags when the PDF provides fonts."""
    name = (filename or "").lower()
    if name.endswith((".docx", ".xlsx", ".csv", ".json")):
        from app.modules.recipes.converters import convert_to_lines

        return convert_to_lines(filename, data)
    is_text = name.endswith((".txt", ".md"))
    if name.endswith(".pdf") or (not is_text and data[:4] == b"%PDF"):
        return _extract_pdf_lines(data)
    return lines_from_text(data.decode("utf-8", errors="replace"))


def lines_from_text(text: str) -> list[DocLine]:
    return [DocLine(ln.rstrip()) for ln in text.splitlines()]


def extract_text(filename: str, data: bytes) -> str:
    """Return plain text from PDF or TXT bytes."""
    return "\n".join(ln.text for ln in extract_lines(filename, data)).strip()


def _clean_pdf_page(text: str) -> str:
    """Collapse common PDF extraction artifacts (one-token-per-line dumps)."""
    raw_lines = [ln.strip() for ln in text.splitlines()]
    non_empty = [ln for ln in raw_lines if ln]
    if not non_empty:
        return ""

    avg_len = sum(len(ln) for ln in non_empty) / max(len(non_empty), 1)
    # Felix-style PDFs: almost every word on its own line
    if avg_len <= 18:
        joined = " ".join(non_empty)
        # Keep numbered steps on new lines when possible
        joined = re.sub(r"\s+([1-9]\d?)\.\s+(?=[A-Z])", r"\n\1. ", joined)
        joined = re.sub(r"[ \t]{2,}", " ", joined)
        return joined.strip()

    cleaned: list[str] = []
    buf: list[str] = []
    for ln in raw_lines:
        if not ln:
            if buf:
                cleaned.append(" ".join(buf))
                buf = []
            cleaned.append("")
            continue
        if len(ln) <= 24 and " " not in ln:
            buf.append(ln)
            continue
        if buf:
            cleaned.append(" ".join(buf))
            buf = []
        cleaned.append(ln)
    if buf:
        cleaned.append(" ".join(buf))
    text = "\n".join(cleaned)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _page_lines(page: Any) -> list[DocLine]:
    """Read PDF lines in visual order, preserving bold title hints when possible."""
    rows: list[tuple[float, list[tuple[str, bool]]]] = []
    bold_fragments: list[str] = []

    def visit(text: str, cm: Any, tm: Any, font: Any, _size: Any) -> None:
        if not text:
            return
        if not text.strip():
            if rows:
                rows[-1][1].append((" ", False))
            return
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        base = str((font or {}).get("/BaseFont", "")).lower()
        is_bold = "bold" in base or "black" in base
        if is_bold:
            bold_fragments.append(re.sub(r"\s+", " ", text).strip())
        piece = (re.sub(r"\s+", " ", text), is_bold)
        if rows and abs(rows[-1][0] - y) <= 2:
            rows[-1][1].append(piece)
        else:
            rows.append((y, [piece]))

    plain = page.extract_text(visitor_text=visit) or ""
    try:
        layout = page.extract_text(extraction_mode="layout") or ""
    except (TypeError, ValueError):
        layout = ""
    if layout.strip():
        bold_words = [
            re.sub(r"[^a-z0-9]+", "", fragment.lower())
            for fragment in bold_fragments
            if len(re.sub(r"[^a-z0-9]+", "", fragment.lower())) >= 4
        ]
        out = []
        for raw_line in layout.splitlines():
            cleaned = _space_compact_measurements(raw_line.rstrip())
            normalized = re.sub(r"[^a-z0-9]+", "", cleaned.lower())
            bold = any(word in normalized for word in bold_words)
            out.append(DocLine(cleaned, bold))
        return out

    out: list[DocLine] = []
    for _y, pieces in rows:
        text = re.sub(r"\s+", " ", "".join(t for t, _ in pieces)).strip()
        words = [(t.strip(), b) for t, b in pieces if t.strip()]
        size = sum(len(t) for t, _ in words)
        bold = sum(len(t) for t, b in words if b)
        # Starts bold and is mostly bold: "**Title** (from Grandma)" yes, "**Note:** ..." no
        is_bold = words[0][1] and bold >= 0.4 * size
        out.append(DocLine(_space_compact_measurements(text), is_bold))

    want = re.sub(r"\s+", "", plain)
    got = re.sub(r"\s+", "", "".join(ln.text for ln in out))
    if got != want:
        # Layout callback lost or reordered text; never trade content for layout.
        return [
            DocLine(_space_compact_measurements(line.text))
            for line in lines_from_text(_clean_pdf_page(plain))
        ]
    return out


def _extract_pdf_lines(data: bytes) -> list[DocLine]:
    from pypdf import PdfReader

    lines: list[DocLine] = []
    for page_number, page in enumerate(PdfReader(BytesIO(data)).pages, start=1):
        page_lines = _page_lines(page)
        for line in page_lines:
            line.page_number = page_number
        lines.extend(page_lines)
    filled = [ln for ln in lines if ln.text.strip()]
    if sum(ln.bold for ln in filled) > 0.4 * len(filled):
        # Bold everywhere carries no signal.
        lines = [DocLine(ln.text, page_number=ln.page_number) for ln in lines]
    return lines
