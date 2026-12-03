"""Parse a pasted Google Drive / Docs link into a file or folder id. Never fetches the URL."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_ID = r"[A-Za-z0-9_-]{10,}"
_HOSTS = {"drive.google.com", "docs.google.com"}
_PATH_PATTERNS = (
    re.compile(rf"/folders/({_ID})"),  # /drive/folders/<id>, /drive/u/0/folders/<id>, /drive/mobile/folders/<id>
    re.compile(rf"/(?:file|document|spreadsheets|presentation|forms)/(?:u/\d+/)?d/({_ID})"),
)


class BadDriveLink(ValueError):
    """The text isn't a recognisable Drive link; the message is safe to show."""


def parse_drive_link(text: str) -> str:
    """Return the Drive id in `text` (a share link, an address-bar URL, or a bare id)."""
    raw = (text or "").strip()
    if not raw:
        raise BadDriveLink("Paste a Google Drive folder or file link.")
    if re.fullmatch(_ID, raw):
        return raw
    if "://" not in raw:
        raw = "https://" + raw
    url = urlparse(raw)
    if (url.hostname or "").lower() not in _HOSTS:
        raise BadDriveLink("That doesn't look like a Google Drive link (drive.google.com or docs.google.com).")
    for pattern in _PATH_PATTERNS:
        match = pattern.search(url.path)
        if match:
            return match.group(1)
    ids = parse_qs(url.query).get("id") or []
    if ids and re.fullmatch(_ID, ids[0]):
        return ids[0]
    raise BadDriveLink("Couldn't find a folder or file id in that link. Open the folder in Drive and copy its address.")
