"""What did the person give "Add recipes"? Classifies the text box (links, JSON, or recipe text).

The same rules are written in TypeScript (frontend/src/modules/rag/detectInput.ts) for the live
"Detected: ..." line. Both are tested against ONE shared table of cases,
backend/tests/fixtures/input_detection.json, so they cannot drift apart. The server's answer is the
one that routes the import; the browser's only describes it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

MAX_URLS = 25  # web links per import

# Sites whose recipes live in videos / posts we cannot read yet.
SOCIAL_HOSTS = (
    "instagram.com",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "facebook.com",
    "fb.com",
    "fb.watch",
    "pinterest.com",
    "pin.it",
)
DRIVE_HOSTS = ("drive.google.com", "docs.google.com")

SOCIAL_MESSAGE = (
    "links from Instagram, TikTok, YouTube, Facebook and Pinterest can't be imported yet. "
    "Try the recipe's own website instead"
)

# "allrecipes.com/recipe/123": one token, a dotted domain ending in letters, then a path.
# "e.g.", "1.5 cups" and "1.5/2" are NOT links (no letters-only ending / has spaces / no domain).
_BARE_DOMAIN = re.compile(r"^(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}(?::\d+)?/\S*$")

OVERRIDES = ("web", "drive", "text")


def normalize_url(line: str) -> str | None:
    """The https URL a line stands for, or None if the line isn't a link."""
    token = line.strip()
    if not token or any(c.isspace() for c in token):
        return None
    lower = token.lower()
    if lower.startswith(("http://", "https://")):
        return token if urlparse(token).hostname else None
    if lower.startswith("www."):
        candidate = "https://" + token
        return candidate if urlparse(candidate).hostname and "." in token[4:] else None
    if _BARE_DOMAIN.match(token):
        return "https://" + token
    return None


def _host_matches(url: str, hosts: tuple[str, ...]) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in hosts)


def classify_url(url: str) -> str:
    """'drive', 'social' or 'web'."""
    if _host_matches(url, DRIVE_HOSTS):
        return "drive"
    if _host_matches(url, SOCIAL_HOSTS):
        return "social"
    return "web"


def looks_like_json(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        json.loads(stripped)
    except ValueError:
        return False
    return True


@dataclass
class Detection:
    kind: str  # "empty" | "links" | "json" | "text"
    web: list[str] = field(default_factory=list)
    drive: list[str] = field(default_factory=list)
    social: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "web": self.web, "drive": self.drive, "social": self.social}


def classify_input(text: str, override: str | None = None) -> Detection:
    """Classify the text box. `override` ("web" | "drive" | "text") is the person's correction."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return Detection("empty")
    if override == "text":
        return Detection("text")
    if override in ("web", "drive"):
        urls = [normalize_url(ln) or ("https://" + ln if " " not in ln else None) for ln in lines]
        urls = [u for u in urls if u]
        if not urls:
            return Detection("text")
        return Detection("links", web=urls) if override == "web" else Detection("links", drive=urls)

    urls = [normalize_url(ln) for ln in lines]
    if all(urls):
        found = Detection("links")
        for url in urls:  # type: ignore[assignment]
            getattr(found, classify_url(url)).append(url)  # type: ignore[arg-type]
        return found
    if looks_like_json(text):
        return Detection("json")
    return Detection("text")
