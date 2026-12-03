"""One-time backfill of INSTRUCTIONS for the starter catalog, read from each recipe's own page.

recipes_cleaned.csv ships without instructions. This module (driven by
backend/scripts/backfill_catalog_instructions.py, run by hand) visits each recipe's source_url,
reads the page's schema.org Recipe JSON-LD and keeps `recipeInstructions` exactly as written
(HTML stripped, nothing rewritten, no AI). Pages without instructions are recorded as missing;
nothing is guessed.

The result is a LOCAL file, backend/data/catalog_instructions.json, which is gitignored: the
scraped text is never written to the CSV or anywhere else that gets committed. Seeding the shared
Thyme library merges it in when the file exists (see seed_import.py).

Politeness: robots.txt is respected, requests to one site are at least 2 seconds apart, the User-Agent
says who we are, there are timeouts, one retry, and a site that keeps failing is left alone.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

from app.modules.shared import config

logger = logging.getLogger("thyme")

USER_AGENT = "ThymeRecipeBot/0.1 (class project)"
MIN_DELAY_SECONDS = 2.0  # between requests to the same site
MAX_CRAWL_DELAY_SECONDS = 30.0  # we honour a site's Crawl-delay, up to this
TIMEOUT_SECONDS = 20.0
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
RETRIES = 1  # one retry after a network error / 5xx / 429
STOP_AFTER_CONSECUTIVE_FAILURES = 5  # leave a site alone after this many failures in a row
SAVE_EVERY = 10
RESULTS_NAME = "catalog_instructions.json"


def results_path() -> Path:
    return config.DATA_DIR / RESULTS_NAME


# ---- reading the file (used when seeding) ------------------------------------------


def load_results(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The whole results file ({catalog recipe_id: entry}); {} if it is missing or unreadable."""
    path = path or results_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("catalog_instructions.json is unreadable; ignoring it", exc_info=True)
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def load_yields(path: Path | None = None) -> dict[str, str]:
    """recipe_id -> the saved recipeYield text, for entries that have one (any status: a page can have a
    yield but no instructions)."""
    return {
        rid: entry["yield"]
        for rid, entry in load_results(path).items()
        if isinstance(entry.get("yield"), str) and entry["yield"].strip()
    }


def load_steps(path: Path | None = None) -> dict[str, list[str]]:
    """{catalog recipe_id: steps} for entries that were found. Everything else stays as it is."""
    steps: dict[str, list[str]] = {}
    for recipe_id, entry in load_results(path).items():
        value = entry.get("steps")
        if entry.get("status") == "found" and isinstance(value, list) and all(isinstance(s, str) for s in value) and value:
            steps[recipe_id] = [s for s in value if s.strip()]
    return steps


def is_heading_step(step: str) -> bool:
    """Section headings are stored as "Name:" entries (the same convention structured imports use)."""
    return step.endswith(":") and len(step) <= 60


def render_steps(steps: list[str]) -> str:
    """Steps as the numbered text a recipe's source text uses; headings in brackets, not numbered."""
    lines: list[str] = []
    number = 0
    for step in steps:
        if is_heading_step(step):
            lines.append(f"[{step[:-1]}]")
        else:
            number += 1
            lines.append(f"{number}. {step}")
    return "\n".join(lines)


# ---- reading a page -----------------------------------------------------------------


MAX_YIELD_CHARS = 120


@dataclass
class Page:
    steps: list[str] | None  # None when the page has no usable instructions
    reason: str  # why, when steps is None
    yield_text: str | None  # the page's recipeYield, as written ("4 servings", "Makes 24 cookies"), or None


def clean_yield(value: Any) -> str | None:
    """recipeYield as raw text. It may be a string, a number or a list ("4", "4 servings"); it is kept as
    written, never interpreted here (seeding takes the leading number, the same way the JSON fast path does)."""
    parts = value if isinstance(value, list) else [value]
    texts = [str(p).strip() for p in parts if isinstance(p, (str, int, float)) and not isinstance(p, bool) and str(p).strip()]
    return (" / ".join(dict.fromkeys(texts))[:MAX_YIELD_CHARS]) or None


def extract_page(html: str) -> Page:
    """What a recipe page's JSON-LD says: its instructions (deterministically, no AI) and its recipeYield."""
    from bs4 import BeautifulSoup

    from app.modules.recipes import structured
    from app.modules.recipes.web import find_recipe_jsonld

    node = find_recipe_jsonld(BeautifulSoup(html, "html.parser"))
    if node is None:
        return Page(None, "no recipe data (JSON-LD) on the page", None)
    yield_text = clean_yield(node.get("recipeYield"))
    flat = structured._flatten_steps(node.get("recipeInstructions"))
    if not any(not heading for heading, _ in flat):
        return Page(None, "the recipe data has no instructions", yield_text)
    return Page([f"{text}:" if heading else text for heading, text in flat], "", yield_text)


def node_readable(page: Page) -> bool:
    """The page had a recipe we could read (even if it had no instructions)."""
    return page.reason != "no recipe data (JSON-LD) on the page"


def extract(html: str) -> tuple[list[str] | None, str]:
    """(steps, reason). steps is None when the page has no usable instructions, with the reason why."""
    page = extract_page(html)
    return page.steps, page.reason


def extract_instructions(html: str) -> list[str] | None:
    return extract(html)[0]


# ---- polite fetching ----------------------------------------------------------------


class FetchError(Exception):
    """A page could not be fetched; the message is what gets recorded."""


class Blocked(FetchError):
    """robots.txt says we may not fetch it."""


_DISALLOW_ALL = object()  # robots.txt couldn't be read reliably: stay away


class PoliteFetcher:
    """GETs pages one at a time, respecting robots.txt and a minimum gap between requests per site."""

    def __init__(
        self,
        *,
        transport: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        delay: float = MIN_DELAY_SECONDS,
        check_url: Callable[[str], None] | None = None,
    ) -> None:
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self.delay = max(delay, MIN_DELAY_SECONDS)
        self._check_url = check_url
        self._last: dict[str, float] = {}
        self._robots: dict[str, Any] = {}
        self.requests = 0

    def _gap(self, host: str) -> float:
        robots = self._robots.get(host)
        crawl = 0.0
        if robots not in (None, _DISALLOW_ALL):
            crawl = float(robots.crawl_delay(USER_AGENT) or 0)
        return max(self.delay, min(crawl, MAX_CRAWL_DELAY_SECONDS))

    def _wait(self, host: str) -> None:
        last = self._last.get(host)
        if last is not None:
            wait = last + self._gap(host) - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last[host] = self._clock()

    def _client(self):
        import httpx

        return httpx.Client(
            timeout=TIMEOUT_SECONDS, follow_redirects=False, headers={"User-Agent": USER_AGENT}, transport=self._transport
        )

    def _robots_for(self, url: str) -> Any:
        import httpx
        from urllib.robotparser import RobotFileParser

        parsed = urlparse(url)
        host = parsed.hostname or ""
        if host in self._robots:
            return self._robots[host]
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        self._wait(host)
        self.requests += 1
        try:
            with self._client() as client:
                resp = client.get(robots_url, headers={"Accept": "text/plain"})
            if resp.status_code == 200:
                parser = RobotFileParser()
                parser.parse(resp.text.splitlines())
                self._robots[host] = parser
            elif 400 <= resp.status_code < 500:
                self._robots[host] = None  # no robots.txt: everything is allowed
            else:
                self._robots[host] = _DISALLOW_ALL  # a broken robots.txt: be careful
        except httpx.HTTPError:
            self._robots[host] = _DISALLOW_ALL
        return self._robots[host]

    def allowed(self, url: str) -> bool:
        robots = self._robots_for(url)
        if robots is None:
            return True
        if robots is _DISALLOW_ALL:
            return False
        return bool(robots.can_fetch(USER_AGENT, url))

    def fetch_page(self, url: str) -> tuple[str, str]:
        """(final_url, html). Raises Blocked or FetchError."""
        import httpx

        for _hop in range(MAX_REDIRECTS + 1):
            if self._check_url:
                try:
                    self._check_url(url)  # only public addresses
                except Exception as exc:  # noqa: BLE001
                    raise FetchError(str(exc)) from exc
            if not self.allowed(url):
                raise Blocked("disallowed by robots.txt")
            host = urlparse(url).hostname or ""
            last_error = "unknown error"
            for attempt in range(RETRIES + 1):
                self._wait(host)
                self.requests += 1
                try:
                    with self._client() as client, client.stream("GET", url, headers={"Accept": "text/html,application/xhtml+xml"}) as resp:
                        if resp.is_redirect:
                            url = urljoin(url, resp.headers.get("location", ""))
                            break  # next hop (a fresh robots + delay check)
                        if resp.status_code in (429, 500, 502, 503, 504):
                            last_error = f"HTTP {resp.status_code}"
                            continue  # retry once
                        if resp.status_code >= 400:
                            raise FetchError(f"HTTP {resp.status_code}")
                        if "html" not in resp.headers.get("content-type", ""):
                            raise FetchError(f"not a web page ({resp.headers.get('content-type', 'unknown')})")
                        body = bytearray()
                        for chunk in resp.iter_bytes():
                            body.extend(chunk)
                            if len(body) > MAX_PAGE_BYTES:
                                raise FetchError("page larger than 5 MB")
                        return url, body.decode(resp.encoding or "utf-8", errors="replace")
                except httpx.HTTPError as exc:
                    last_error = f"{type(exc).__name__}"
                    continue  # retry once
            else:
                raise FetchError(f"{last_error} (gave up after {RETRIES + 1} tries)")
            continue
        raise FetchError("too many redirects")


# ---- the backfill -------------------------------------------------------------------


@dataclass
class CatalogRow:
    recipe_id: str  # the CSV's id, e.g. "R0012" (not the "thyme-" prefixed library id)
    source_url: str
    title: str = ""
    has_servings: bool = False  # the CSV already gives this recipe a serving count


def _digits(value: Any) -> bool:
    return bool(re.match(r"\s*\d+", str(value or "")))


def catalog_rows() -> list[CatalogRow]:
    from app.modules.recipes import seed_import

    with seed_import.CSV_PATH.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [
        CatalogRow(r["recipe_id"].strip(), r["source_url"].strip(), (r.get("name") or "").strip(),
                   has_servings=bool(_digits(r.get("servings")) or _digits(r.get("yield"))))
        for r in rows
        if (r.get("recipe_id") or "").strip() and (r.get("source_url") or "").strip().lower().startswith(("http://", "https://"))
    ]


def save_results(results: dict[str, dict[str, Any]], path: Path) -> None:
    """Write atomically, so an interrupted run never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".catalog_instructions.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(dict(sorted(results.items())), fh, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass
class Summary:
    per_site: dict[str, Counter]
    skipped_existing: int = 0
    not_attempted: int = 0
    requests: int = 0
    skipped_have_servings: int = 0  # --yield-only leaves recipes whose CSV row already has servings alone
    yields_found: int = 0  # fetched pages whose recipe data had a recipeYield
    pages_read: int = 0  # fetched pages whose recipe data we could read at all

    def total(self, status: str) -> int:
        return sum(c[status] for c in self.per_site.values())

    def lines(self) -> list[str]:
        out = [f"{'site':32} {'found':>6} {'missing':>8} {'failed':>7}"]
        for site, c in sorted(self.per_site.items()):
            out.append(f"{site:32} {c['found']:>6} {c['missing']:>8} {c['failed']:>7}")
        out.append(f"{'TOTAL':32} {self.total('found'):>6} {self.total('missing'):>8} {self.total('failed'):>7}")
        extras = []
        if self.pages_read:
            extras.append(f"recipeYield found on {self.yields_found} of {self.pages_read} readable pages")
        if self.skipped_have_servings:
            extras.append(f"{self.skipped_have_servings} skipped: the catalog already has their servings")
        if self.skipped_existing:
            extras.append(f"{self.skipped_existing} already recorded (skipped; use --refresh to redo)")
        if self.not_attempted:
            extras.append(f"{self.not_attempted} not attempted (a site kept failing, so it was left alone)")
        extras.append(f"{self.requests} HTTP requests made")
        return out + extras


def run_backfill(
    rows: list[CatalogRow],
    fetcher: PoliteFetcher,
    *,
    path: Path,
    dry_run: bool = False,
    limit: int | None = None,
    refresh: bool = False,
    yield_only: bool = False,
    today: Callable[[], date] = date.today,
    log: Callable[[str], None] = print,
) -> tuple[dict[str, dict[str, Any]], Summary]:
    """Visit each recipe's page and record what its instructions are. Returns (results, summary).

    Already-found and already-missing entries are kept unless `refresh`; failed ones are tried again.
    `limit` counts pages actually fetched this run.

    `yield_only` is for filling in recipeYield without refetching everything: it visits only recipes with no
    saved yield (a page without one counts as saved, so it isn't asked again) whose CSV row has no servings,
    and keeps any instructions already found."""
    results = load_results(path)
    summary = Summary(per_site={})
    attempted = 0
    failures_in_a_row: dict[str, int] = {}
    stopped: set[str] = set()

    try:
        for index, row in enumerate(rows, start=1):
            host = urlparse(row.source_url).hostname or "?"
            previous = results.get(row.recipe_id, {})
            known = previous.get("status")
            if yield_only:
                if not refresh and "yield" in previous:
                    summary.skipped_existing += 1
                    continue
                if row.has_servings:
                    summary.skipped_have_servings += 1
                    continue
            elif not refresh and known in ("found", "missing"):
                summary.skipped_existing += 1
                continue
            if limit is not None and attempted >= limit:
                break
            if host in stopped:
                summary.not_attempted += 1
                continue

            attempted += 1
            keep_previous = yield_only and known in ("found", "missing")
            entry: dict[str, Any] = dict(previous) if keep_previous else {}
            if not keep_previous:
                entry.update(source_url=row.source_url, fetched=today().isoformat())
            fetched_ok = False
            try:
                _final, html = fetcher.fetch_page(row.source_url)
            except FetchError as exc:
                if keep_previous:
                    entry["_error"] = str(exc)  # keep what we had; just report that this fetch failed
                else:
                    entry.update(status="failed", error=str(exc))
            else:
                fetched_ok = True
                page = extract_page(html)
                entry["yield"] = page.yield_text  # None = the page has none; it isn't asked again
                if keep_previous:  # --yield-only: keep the instructions already found, but pick up new ones
                    if page.steps and known != "found":
                        entry.update(status="found", steps=page.steps)
                        entry.pop("reason", None)
                elif page.steps:
                    entry.update(status="found", steps=page.steps)
                else:
                    entry.update(status="missing", reason=page.reason)
                summary.pages_read += 1 if node_readable(page) else 0
                summary.yields_found += 1 if page.yield_text else 0

            report_error = entry.pop("_error", None)
            status = "failed" if report_error else entry["status"]
            summary.per_site.setdefault(host, Counter())[status] += 1
            results[row.recipe_id] = entry
            if fetched_ok and yield_only:
                detail = f"yield: {entry['yield']!r}" if entry.get("yield") else "no recipeYield on the page"
            else:
                detail = f"{len(entry['steps'])} steps" if status == "found" else entry.get("reason") or report_error or entry.get("error", "")
            log(f"[{index}/{len(rows)}] {row.recipe_id} {status}: {detail}  ({host})")

            # A site that keeps refusing or erroring is left alone rather than hammered.
            if status == "failed" and "404" not in (report_error or entry.get("error", "")):
                failures_in_a_row[host] = failures_in_a_row.get(host, 0) + 1
                if failures_in_a_row[host] >= STOP_AFTER_CONSECUTIVE_FAILURES:
                    stopped.add(host)
                    log(f"  stopping requests to {host}: {STOP_AFTER_CONSECUTIVE_FAILURES} failures in a row")
            else:
                failures_in_a_row[host] = 0

            if not dry_run and attempted % SAVE_EVERY == 0:
                save_results(results, path)
    finally:
        # Also on Ctrl-C: whatever was fetched so far is kept, and the next run carries on from there.
        summary.requests = fetcher.requests
        if not dry_run and attempted:
            save_results(results, path)
    return results, summary


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Backfill catalog instructions from each recipe's own page (local file only).")
    parser.add_argument("--dry-run", action="store_true", help="fetch and report, but write nothing")
    parser.add_argument("--limit", type=int, default=None, help="only fetch this many pages this run")
    parser.add_argument("--refresh", action="store_true", help="re-fetch recipes that already have a result")
    parser.add_argument("--yield-only", action="store_true", help="only fetch recipes that still lack a saved recipeYield (and servings in the catalog); keeps instructions already found")
    parser.add_argument("--output", type=Path, default=None, help=f"results file (default backend/data/{RESULTS_NAME})")
    parser.add_argument("--delay", type=float, default=MIN_DELAY_SECONDS, help=f"seconds between requests to one site (minimum {MIN_DELAY_SECONDS:g})")
    args = parser.parse_args(argv)
    if args.delay < MIN_DELAY_SECONDS:
        parser.error(f"--delay must be at least {MIN_DELAY_SECONDS:g} seconds (be polite to these sites)")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be 1 or more")

    from app.modules.recipes.web import _check_public_url

    path = args.output or results_path()
    rows = catalog_rows()
    print(f"{len(rows)} catalog recipes with a source URL. User-Agent: {USER_AGENT}")
    print(("DRY RUN: nothing will be written." if args.dry_run else f"Results go to {path} (gitignored)."))
    fetcher = PoliteFetcher(delay=args.delay, check_url=_check_public_url)
    try:
        _results, summary = run_backfill(rows, fetcher, path=path, dry_run=args.dry_run, limit=args.limit, refresh=args.refresh, yield_only=args.yield_only)
    except KeyboardInterrupt:
        print("\nInterrupted. Progress up to the last save is kept; run again to continue.")
        return 130
    print()
    print("\n".join(summary.lines()))
    if not args.dry_run and summary.total("found"):
        print("\nTo apply: restart the API (it reseeds the Thyme library when the catalog version changed) or use Admin → Reseed Thyme library.")
    return 0
