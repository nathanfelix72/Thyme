"""Single non-agentic web search call (Tavily)."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from app.modules.shared import config

logger = logging.getLogger(__name__)


def build_web_query(
    *,
    query: str | None,
    include_ingredients: list[str] | None,
    exclude_ingredients: list[str] | None,
    max_time_minutes: int | None,
    difficulty: str | None,
    cuisine: str | None,
) -> str:
    """Build a Tavily query that emphasizes required ingredients together."""
    parts: list[str] = ["recipe"]
    if query and query.strip():
        parts.append(query.strip())
    includes = [i.strip() for i in (include_ingredients or []) if i and i.strip()]
    if includes:
        parts.append("with " + " and ".join(includes))
    if cuisine:
        parts.append(cuisine)
    if difficulty:
        parts.append(f"{difficulty} difficulty")
    if max_time_minutes is not None:
        parts.append(f"under {max_time_minutes} minutes")
    if exclude_ingredients:
        for item in exclude_ingredients:
            cleaned = item.strip()
            if cleaned:
                parts.append(f"-{cleaned}")
                parts.append(f"without {cleaned}")
    return " ".join(parts)


def tavily_search(
    query: str,
    *,
    max_results: int = 8,
    api_key: str | None = None,
) -> list[dict[str, str]]:
    """Exactly one Tavily search. Returns [{title, url, content}, ...].

    Prefer the caller's per-user key; fall back to process env for local/dev only.
    """
    key = (api_key or config.TAVILY_API_KEY or "").strip()
    if not key:
        raise ValueError(
            "No Tavily API key. Add yours under AI settings (per account)."
        )

    from tavily import TavilyClient

    client = TavilyClient(api_key=key)
    # Prefer fuller page text when available so ingredients/steps can be extracted.
    try:
        resp = client.search(
            query=query,
            max_results=max_results,
            search_depth="advanced",
            include_answer=False,
            include_raw_content=True,
        )
    except TypeError:
        resp = client.search(
            query=query,
            max_results=max_results,
            search_depth="basic",
            include_answer=False,
        )
    results = resp.get("results") if isinstance(resp, dict) else None
    if not results:
        return []

    out: list[dict[str, str]] = []
    for item in results:
        content = str(
            item.get("raw_content")
            or item.get("content")
            or item.get("snippet")
            or ""
        ).strip()
        # Cap extremely long pages for LLM metadata calls
        if len(content) > 12000:
            content = content[:12000]
        out.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
                "content": content,
            }
        )
    return out


def tavily_extract_recipe_pages(
    urls: list[str],
    *,
    api_key: str | None = None,
) -> dict[str, str]:
    """Extract recipe-card sections from search result pages.

    Search snippets often include article summaries but omit the recipe card
    lower on the page. Tavily's Extract endpoint can return targeted page
    sections without trusting or directly fetching third-party URLs here.
    """
    key = (api_key or config.TAVILY_API_KEY or "").strip()
    safe_urls = []
    for value in urls:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
            safe_urls.append(value)
    if not key or not safe_urls:
        return {}

    from tavily import TavilyClient

    client = TavilyClient(api_key=key)
    try:
        response = client.extract(
            urls=safe_urls[:6],
            query="complete recipe card ingredient list with quantities and full cooking instructions",
            chunks_per_source=5,
            extract_depth="advanced",
            format="markdown",
        )
    except TypeError:
        # Keep compatibility with older Tavily SDK releases.
        try:
            response = client.extract(safe_urls[:6])
        except Exception as exc:  # noqa: BLE001
            logger.info("Tavily recipe extraction unavailable: %s", exc)
            return {}
    except Exception as exc:  # noqa: BLE001
        logger.info("Tavily recipe extraction unavailable: %s", exc)
        return {}

    results = response.get("results", []) if isinstance(response, dict) else []
    extracted: dict[str, str] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        content = str(item.get("raw_content") or item.get("content") or "").strip()
        if url and content:
            extracted[url] = content
    return extracted
