"""Backfilling catalog instructions from each recipe's own page. The network is entirely fake
(httpx.MockTransport + a fake clock), so nothing here touches a real site."""

from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.modules.recipes import catalog_instructions as ci
from app.modules.recipes import marks, normalize, seed_import, shared_library
from app.modules.recipes.catalog_instructions import (
    Blocked,
    CatalogRow,
    FetchError,
    PoliteFetcher,
    extract,
    extract_instructions,
    load_steps,
    render_steps,
    run_backfill,
)
from app.modules.recipes.ids import SHARED_USER_ID
from test_shared_library import HEADER, ROWS, USER, shared  # noqa: F401  (fixture + helpers)

BACKEND = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 3)


# ---- extraction ----------------------------------------------------------------------


def page(instructions=None, *, name="Pie", ingredients=("1 cup flour",), extra=""):
    node = {"@type": "Recipe", "name": name, "recipeIngredient": list(ingredients)}
    if instructions is not None:
        node["recipeInstructions"] = instructions
    return f'<html><head><script type="application/ld+json">{json.dumps(node)}</script>{extra}</head><body>hi</body></html>'


def steps_of(instructions):
    found = extract_instructions(page(instructions))
    assert found is not None
    return found


def test_howto_steps_keep_the_wording_as_written():
    text = "Bake at 350°F (175°C) for 12–15 minutes, until golden. Don't overbake!"
    assert steps_of([{"@type": "HowToStep", "text": "Mix the dry ingredients."}, {"@type": "HowToStep", "text": text}]) == ["Mix the dry ingredients.", text]


def test_howto_sections_become_headings():
    sections = [
        {"@type": "HowToSection", "name": "Dough", "itemListElement": [{"@type": "HowToStep", "text": "Mix."}, {"@type": "HowToStep", "text": "Knead."}]},
        {"@type": "HowToSection", "name": "Notes", "itemListElement": [{"@type": "HowToStep", "text": "Keeps 3 days."}]},
    ]
    assert steps_of(sections) == ["Dough:", "Mix.", "Knead.", "Notes:", "Keeps 3 days."]


def test_plain_strings_are_split_into_steps():
    assert steps_of("Mix well.\nBake it.\n\n  Cool.  ") == ["Mix well.", "Bake it.", "Cool."]
    assert steps_of(["Mix.", "Bake."]) == ["Mix.", "Bake."]
    assert steps_of("One long paragraph. It has two sentences.") == ["One long paragraph. It has two sentences."]  # not guessed at


def test_html_is_stripped_and_words_stay_apart():
    assert steps_of(["<p>Mix &amp; <b>stir</b> well.</p>"]) == ["Mix & stir well."]
    assert steps_of("<p>Mix.</p><p>Bake.</p>") == ["Mix.", "Bake."]
    assert steps_of("Mix.<br>Bake.<br/>Cool.") == ["Mix.", "Bake.", "Cool."]
    assert steps_of([{"@type": "HowToStep", "text": "Whisk the eggs.<br>Add the milk."}]) == ["Whisk the eggs. Add the milk."]
    assert steps_of("<ul><li>Mix</li><li>Bake</li></ul>") == ["Mix", "Bake"]


def test_a_recipe_inside_a_graph_or_after_other_scripts_is_found():
    node = {"@type": "Recipe", "name": "Pie", "recipeInstructions": ["Bake."]}
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebSite"}, node]}
    html = (
        '<script type="application/ld+json">{"@type":"Organization","name":"Blog"}</script>'
        f'<script type="application/ld+json">{json.dumps(graph)}</script>'
    )
    assert extract_instructions(html) == ["Bake."]


@pytest.mark.parametrize(
    "html, reason",
    [
        ("<html><body>No structured data at all.</body></html>", "no recipe data"),
        ('<script type="application/ld+json">{"@type":"Organization"}</script>', "no recipe data"),
        ('<script type="application/ld+json">not json</script>', "no recipe data"),
        (page(None), "no instructions"),
        (page([]), "no instructions"),
        (page(""), "no instructions"),
        (page("   \n  "), "no instructions"),
        (page([{"@type": "HowToSection", "name": "Only a heading", "itemListElement": []}]), "no instructions"),
    ],
)
def test_pages_without_instructions_are_missing_not_guessed(html, reason):
    steps, why = extract(html)
    assert steps is None and reason in why
    assert extract_instructions(html) is None


def test_extraction_never_uses_a_model(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the AI must not be used")

    monkeypatch.setattr(normalize, "_invoke_structured", boom)
    monkeypatch.setattr(normalize, "_user_model", boom)
    assert steps_of("Mix.\nBake.") == ["Mix.", "Bake."]


# ---- a fake internet -------------------------------------------------------------------


class Net:
    """Sites by host: robots.txt text (or a status) and pages by path. Records every request."""

    def __init__(self):
        self.pages: dict[str, tuple[int, str, dict]] = {}  # "host/path" -> (status, body, headers)
        self.robots: dict[str, tuple[int, str]] = {}
        self.log: list[tuple[str, str, float, dict]] = []  # (host, path, clock, headers)
        self.clock = Clock()
        self.fail_next: dict[str, list[object]] = {}

    def add(self, host, path, body, status=200, ctype="text/html; charset=utf-8", headers=None):
        self.pages[f"{host}{path}"] = (status, body, {"content-type": ctype, **(headers or {})})

    def handler(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        self.log.append((host, path, self.clock.now, dict(request.headers)))
        queue = self.fail_next.get(f"{host}{path}")
        if queue:
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return httpx.Response(int(item), text="", headers={"content-type": "text/html"})
        if path == "/robots.txt":
            status, text = self.robots.get(host, (404, ""))
            return httpx.Response(status, text=text, headers={"content-type": "text/plain"})
        status, body, headers = self.pages.get(f"{host}{path}", (404, "not found", {"content-type": "text/html"}))
        return httpx.Response(status, text=body, headers=headers)

    def page_requests(self, host=None):
        return [(h, p) for h, p, _, _ in self.log if p != "/robots.txt" and (host is None or h == host)]

    def fetcher(self, **kw):
        return PoliteFetcher(transport=httpx.MockTransport(self.handler), sleep=self.clock.sleep, clock=self.clock.read, **kw)


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def read(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture()
def net():
    return Net()


def gap_between(net, host, first, second):
    times = [t for h, p, t, _ in net.log if h == host and p in (first, second)]
    return times[1] - times[0]


# ---- politeness ------------------------------------------------------------------------


def test_every_request_says_who_we_are(net):
    net.add("site.example", "/r", page("Bake."))
    net.fetcher().fetch_page("https://site.example/r")
    assert len(net.log) == 2 and [p for _, p, _, _ in net.log] == ["/robots.txt", "/r"]  # robots first
    assert all(h["user-agent"] == "ThymeRecipeBot/0.1 (class project)" for *_, h in net.log)
    assert ci.USER_AGENT == "ThymeRecipeBot/0.1 (class project)"


def test_a_page_robots_disallows_is_never_requested(net):
    net.robots["site.example"] = (200, "User-agent: *\nDisallow: /private/\n")
    net.add("site.example", "/private/r", page("Bake."))
    net.add("site.example", "/public/r", page("Bake."))
    f = net.fetcher()
    with pytest.raises(Blocked, match="robots.txt"):
        f.fetch_page("https://site.example/private/r")
    assert net.page_requests() == []  # not fetched
    assert f.fetch_page("https://site.example/public/r")[1].startswith("<html>")


def test_a_rule_naming_our_bot_applies(net):
    net.robots["site.example"] = (200, "User-agent: ThymeRecipeBot\nDisallow: /\n\nUser-agent: *\nDisallow:\n")
    net.add("site.example", "/r", page("Bake."))
    with pytest.raises(Blocked):
        net.fetcher().fetch_page("https://site.example/r")


def test_missing_robots_means_allowed_but_a_broken_one_means_stay_away(net):
    net.add("a.example", "/r", page("Bake."))
    assert net.fetcher().fetch_page("https://a.example/r")  # robots.txt 404: no rules
    net.robots["b.example"] = (500, "")
    net.add("b.example", "/r", page("Bake."))
    with pytest.raises(Blocked):
        net.fetcher().fetch_page("https://b.example/r")  # robots.txt 5xx: be careful
    net.add("c.example", "/r", page("Bake."))
    net.fail_next["c.example/robots.txt"] = [httpx.ConnectError("down")]
    with pytest.raises(Blocked):
        net.fetcher().fetch_page("https://c.example/r")  # robots.txt unreachable: be careful


def test_robots_is_read_once_per_site(net):
    net.add("site.example", "/1", page("a"))
    net.add("site.example", "/2", page("b"))
    f = net.fetcher()
    f.fetch_page("https://site.example/1")
    f.fetch_page("https://site.example/2")
    assert [p for _, p, _, _ in net.log].count("/robots.txt") == 1


def test_requests_to_one_site_are_at_least_two_seconds_apart(net):
    for i in (1, 2, 3):
        net.add("site.example", f"/{i}", page("Bake."))
    f = net.fetcher()
    original = net.handler

    def stamped(request):  # record the fake clock at the moment each request is made
        return original(request)

    for i in (1, 2, 3):
        f.fetch_page(f"https://site.example/{i}")
    times = [t for h, p, t, _ in net.log]
    assert all(b - a >= 2.0 for a, b in zip(times, times[1:])), times  # robots.txt, /1, /2, /3


def test_different_sites_do_not_wait_on_each_other(net):
    net.add("a.example", "/r", page("Bake."))
    net.add("b.example", "/r", page("Bake."))
    f = net.fetcher()
    f.fetch_page("https://a.example/r")
    last_a = max(t for h, _, t, _ in net.log if h == "a.example")
    f.fetch_page("https://b.example/r")
    first_b = min(t for h, _, t, _ in net.log if h == "b.example")
    assert first_b == last_a  # b's first request goes out at once; only b's own later requests wait for b


def test_the_delay_cannot_be_set_below_two_seconds(net):
    assert PoliteFetcher(delay=0.1).delay == 2.0 and PoliteFetcher(delay=5).delay == 5


def test_a_crawl_delay_in_robots_is_honoured(net):
    net.robots["slow.example"] = (200, "User-agent: *\nCrawl-delay: 7\n")
    net.add("slow.example", "/1", page("a"))
    net.add("slow.example", "/2", page("b"))
    f = net.fetcher()
    f.fetch_page("https://slow.example/1")
    f.fetch_page("https://slow.example/2")
    assert gap_between(net, "slow.example", "/1", "/2") >= 7.0


def test_requests_have_a_timeout():
    with PoliteFetcher()._client() as client:
        assert client.timeout.read == ci.TIMEOUT_SECONDS == 20.0 and client.timeout.connect == 20.0


def test_a_server_error_is_retried_once_then_it_works(net):
    net.add("site.example", "/r", page("Bake."))
    net.fail_next["site.example/r"] = [503]
    assert net.fetcher().fetch_page("https://site.example/r")
    assert len(net.page_requests()) == 2  # one failure + one retry


def test_a_network_error_is_retried_once(net):
    net.add("site.example", "/r", page("Bake."))
    net.fail_next["site.example/r"] = [httpx.ReadTimeout("slow")]
    assert net.fetcher().fetch_page("https://site.example/r")
    assert len(net.page_requests()) == 2


def test_two_failures_give_up_after_exactly_two_tries(net):
    net.add("site.example", "/r", page("Bake."))
    net.fail_next["site.example/r"] = [500, 500, 500]
    with pytest.raises(FetchError, match="gave up after 2 tries"):
        net.fetcher().fetch_page("https://site.example/r")
    assert len(net.page_requests()) == 2


def test_a_missing_page_is_not_retried(net):
    with pytest.raises(FetchError, match="HTTP 404"):
        net.fetcher().fetch_page("https://site.example/nope")
    assert len(net.page_requests()) == 1


def test_a_refusal_is_not_retried_either(net):
    net.add("site.example", "/r", "forbidden", status=403)
    with pytest.raises(FetchError, match="HTTP 403"):
        net.fetcher().fetch_page("https://site.example/r")
    assert len(net.page_requests()) == 1


def test_redirects_are_followed_and_each_hop_is_checked(net):
    net.add("site.example", "/old", "", status=301, headers={"location": "/new"})
    net.add("site.example", "/new", page("Bake."))
    final, html = net.fetcher().fetch_page("https://site.example/old")
    assert final == "https://site.example/new" and "Bake." in html
    net.robots["other.example"] = (200, "User-agent: *\nDisallow: /\n")
    net.add("site.example", "/away", "", status=302, headers={"location": "https://other.example/x"})
    with pytest.raises(Blocked):  # the redirect target's robots.txt forbids it
        net.fetcher().fetch_page("https://site.example/away")


def test_a_redirect_loop_stops(net):
    net.add("site.example", "/a", "", status=302, headers={"location": "/b"})
    net.add("site.example", "/b", "", status=302, headers={"location": "/a"})
    with pytest.raises(FetchError, match="too many redirects"):
        net.fetcher().fetch_page("https://site.example/a")


def test_only_web_pages_of_sensible_size_are_read(net):
    net.add("site.example", "/pdf", "%PDF", ctype="application/pdf")
    with pytest.raises(FetchError, match="not a web page"):
        net.fetcher().fetch_page("https://site.example/pdf")
    net.add("site.example", "/big", "x" * (ci.MAX_PAGE_BYTES + 10))
    with pytest.raises(FetchError, match="larger than 5 MB"):
        net.fetcher().fetch_page("https://site.example/big")


def test_private_addresses_are_refused(net):
    def refuse(url):
        raise ValueError("That URL points to a private or local address.")

    with pytest.raises(FetchError, match="private or local"):
        net.fetcher(check_url=refuse).fetch_page("http://192.168.0.5/r")
    assert net.log == []


# ---- the backfill run -----------------------------------------------------------------


def rows_for(*specs):
    return [CatalogRow(rid, f"https://{host}{path}", rid) for rid, host, path in specs]


def run(net, rows, tmp_path, **kw):
    out = tmp_path / "catalog_instructions.json"
    logs: list[str] = []
    results, summary = run_backfill(rows, net.fetcher(), path=out, today=lambda: TODAY, log=logs.append, **kw)
    return results, summary, out, logs


def test_found_missing_and_failed_are_recorded_with_what_we_need(net, tmp_path):
    net.add("a.example", "/ok", page(["Mix.", "Bake."]))
    net.add("a.example", "/none", page(None))
    net.add("b.example", "/nodata", "<html>plain</html>")
    rows = rows_for(("R1", "a.example", "/ok"), ("R2", "a.example", "/none"), ("R3", "b.example", "/nodata"), ("R4", "b.example", "/gone"))
    results, summary, out, _ = run(net, rows, tmp_path)

    assert results["R1"] == {"source_url": "https://a.example/ok", "fetched": "2026-12-03", "status": "found", "steps": ["Mix.", "Bake."], "yield": None}
    assert results["R2"]["status"] == "missing" and "no instructions" in results["R2"]["reason"] and "steps" not in results["R2"]
    assert results["R3"]["status"] == "missing" and "no recipe data" in results["R3"]["reason"]
    assert results["R4"]["status"] == "failed" and "404" in results["R4"]["error"] and "steps" not in results["R4"]
    saved = json.loads(out.read_text())
    assert saved == results and list(saved) == ["R1", "R2", "R3", "R4"]  # keyed by the catalog's recipe_id


def test_the_summary_is_per_site(net, tmp_path):
    net.add("a.example", "/1", page("x"))
    net.add("a.example", "/2", page(None))
    net.add("b.example", "/1", page("y"))
    rows = rows_for(("R1", "a.example", "/1"), ("R2", "a.example", "/2"), ("R3", "b.example", "/1"), ("R4", "b.example", "/x"))
    _, summary, _, _ = run(net, rows, tmp_path)
    assert {h: dict(c) for h, c in summary.per_site.items()} == {"a.example": {"found": 1, "missing": 1}, "b.example": {"found": 1, "failed": 1}}
    text = "\n".join(summary.lines())
    assert "a.example" in text and "b.example" in text and "TOTAL" in text and "HTTP requests made" in text
    assert (summary.total("found"), summary.total("missing"), summary.total("failed")) == (2, 1, 1)


def test_dry_run_writes_nothing(net, tmp_path):
    net.add("a.example", "/1", page("x"))
    results, summary, out, _ = run(net, rows_for(("R1", "a.example", "/1")), tmp_path, dry_run=True)
    assert results["R1"]["status"] == "found" and summary.total("found") == 1  # it did the work and reported it
    assert not out.exists() and list(tmp_path.iterdir()) == []


def test_limit_counts_pages_fetched(net, tmp_path):
    for i in range(5):
        net.add("a.example", f"/{i}", page(f"step {i}"))
    rows = rows_for(*[(f"R{i}", "a.example", f"/{i}") for i in range(5)])
    results, summary, out, _ = run(net, rows, tmp_path, limit=2)
    assert sorted(results) == ["R0", "R1"] and len(net.page_requests()) == 2


def test_a_second_run_resumes_and_retries_only_failures(net, tmp_path):
    net.add("a.example", "/1", page("x"))
    net.add("a.example", "/2", page(None))
    rows = rows_for(("R1", "a.example", "/1"), ("R2", "a.example", "/2"), ("R3", "a.example", "/3"))
    run(net, rows, tmp_path)  # R1 found, R2 missing, R3 failed (404)
    net.log.clear()
    net.add("a.example", "/3", page(["Now it exists."]))
    results, summary, _, _ = run(net, rows, tmp_path)
    assert [p for _, p in net.page_requests()] == ["/3"]  # found + missing are left alone, failed is retried
    assert results["R3"]["status"] == "found" and summary.skipped_existing == 2
    net.log.clear()
    run(net, rows, tmp_path, refresh=True)
    assert [p for _, p in net.page_requests()] == ["/1", "/2", "/3"]  # --refresh redoes everything


def test_a_site_that_keeps_failing_is_left_alone(net, tmp_path):
    net.robots["bad.example"] = (200, "User-agent: *\nDisallow: /\n")  # every page is off-limits
    net.add("good.example", "/1", page("x"))
    rows = rows_for(*[(f"B{i}", "bad.example", f"/{i}") for i in range(8)], ("G1", "good.example", "/1"))
    results, summary, _, logs = run(net, rows, tmp_path)
    assert sum(1 for k in results if k.startswith("B")) == ci.STOP_AFTER_CONSECUTIVE_FAILURES
    assert summary.not_attempted == 8 - ci.STOP_AFTER_CONSECUTIVE_FAILURES
    assert results["G1"]["status"] == "found" and any("stopping requests to bad.example" in l for l in logs)
    assert net.page_requests("bad.example") == []  # robots.txt said no, so not one page was fetched


def test_plain_404s_do_not_count_as_a_site_failing(net, tmp_path):
    rows = rows_for(*[(f"R{i}", "a.example", f"/gone{i}") for i in range(9)])
    results, summary, _, _ = run(net, rows, tmp_path)
    assert len(results) == 9 and summary.not_attempted == 0


def test_an_interrupted_run_keeps_what_it_got(net, tmp_path, monkeypatch):
    for i in range(3):
        net.add("a.example", f"/{i}", page(f"step {i}"))
    f = net.fetcher()
    real = f.fetch_page
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] == 3:
            raise KeyboardInterrupt
        return real(url)

    monkeypatch.setattr(f, "fetch_page", flaky)
    out = tmp_path / "catalog_instructions.json"
    rows = rows_for(*[(f"R{i}", "a.example", f"/{i}") for i in range(3)])
    with pytest.raises(KeyboardInterrupt):
        run_backfill(rows, f, path=out, today=lambda: TODAY, log=lambda s: None)
    assert sorted(json.loads(out.read_text())) == ["R0", "R1"]  # saved before the interruption propagated


def test_the_file_is_written_atomically(net, tmp_path):
    net.add("a.example", "/1", page("x"))
    _, _, out, _ = run(net, rows_for(("R1", "a.example", "/1")), tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["catalog_instructions.json"]  # no temp files left behind
    json.loads(out.read_text())


def test_main_prints_a_per_site_summary_and_never_touches_the_csv(net, tmp_path, monkeypatch, capsys):
    csv_path = seed_import.CSV_PATH
    before = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    rows = ci.catalog_rows()
    assert len(rows) == 298
    for row in rows[:6]:
        from urllib.parse import urlparse

        u = urlparse(row.source_url)
        net.add(u.hostname, u.path, page(["Mix.", "Bake."]))
    monkeypatch.setattr(ci, "PoliteFetcher", lambda **kw: net.fetcher(**{k: v for k, v in kw.items() if k != "check_url"}))
    out = tmp_path / "out.json"
    assert ci.main(["--limit", "6", "--output", str(out)]) == 0
    shown = capsys.readouterr().out
    assert "ThymeRecipeBot/0.1 (class project)" in shown and "found" in shown and "TOTAL" in shown and "gitignored" in shown
    assert len(json.loads(out.read_text())) == 6
    assert hashlib.sha256(csv_path.read_bytes()).hexdigest() == before  # the CSV is never written
    assert [p.name for p in tmp_path.iterdir()] == ["out.json"]  # and nothing else is written anywhere


def test_main_dry_run_and_argument_checks(net, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ci, "PoliteFetcher", lambda **kw: net.fetcher())
    out = tmp_path / "out.json"
    assert ci.main(["--dry-run", "--limit", "2", "--output", str(out)]) == 0
    assert "DRY RUN" in capsys.readouterr().out and not out.exists()
    with pytest.raises(SystemExit):
        ci.main(["--delay", "1"])  # too impolite
    with pytest.raises(SystemExit):
        ci.main(["--limit", "0"])


def test_the_script_runs_from_the_command_line():
    script = BACKEND / "scripts" / "backfill_catalog_instructions.py"
    helped = subprocess.run([sys.executable, str(script), "--help"], capture_output=True, text=True, timeout=60)
    assert helped.returncode == 0 and "--dry-run" in helped.stdout and "--limit" in helped.stdout
    rude = subprocess.run([sys.executable, str(script), "--delay", "0.5"], capture_output=True, text=True, timeout=60)
    assert rude.returncode == 2 and "at least 2" in rude.stderr


# ---- the repo is public: scraped text must never be committed -------------------------


def test_the_catalog_csv_has_no_instructions_in_it():
    with seed_import.CSV_PATH.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 298 and all(not (r["instructions"] or "").strip() for r in rows)


def test_the_results_file_is_gitignored():
    repo = BACKEND.parent
    if not (repo / ".git").exists():
        pytest.skip("not a git checkout")
    result = subprocess.run(["git", "check-ignore", "-q", "backend/data/catalog_instructions.json"], cwd=repo)
    assert result.returncode == 0
    assert "backend/data/catalog_instructions.json" in (repo / ".gitignore").read_text()  # and said so explicitly


# ---- merging into the shared library ---------------------------------------------------


def write_results(tmp_data, entries):
    (tmp_data / "catalog_instructions.json").write_text(json.dumps(entries), encoding="utf-8")


def catalog_without_instructions():
    """Like the real catalog: the instructions column is empty (the fixture's own CSV has some)."""
    with seed_import.CSV_PATH.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerows([[*row[:4], "", *row[5:]] for row in ROWS])


def reseed(shared_store):
    catalog_without_instructions()
    shared_library.reseed_shared_catalog(shared_store)
    return {r.recipe_id: r for r in shared_store.list_for_user(SHARED_USER_ID)}


def test_scraped_steps_are_merged_for_found_entries_only(shared, tmp_data):
    write_results(
        tmp_data,
        {
            "R1": {"status": "found", "steps": ["Boil the pasta.", "Toss with garlic."], "source_url": "http://x/1", "fetched": "2026-12-03"},
            "R2": {"status": "missing", "reason": "no instructions", "source_url": "http://x/2"},
            "R3": {"status": "failed", "error": "HTTP 404", "source_url": "http://x/3"},
        },
    )
    recipes = reseed(shared)
    assert recipes["thyme-R1"].steps == ["Boil the pasta.", "Toss with garlic."]
    assert "Instructions\n1. Boil the pasta.\n2. Toss with garlic." in recipes["thyme-R1"].raw_text
    # A missing or failed entry leaves the recipe exactly as it was (no instructions):
    for rid in ("thyme-R2", "thyme-R3"):
        assert recipes[rid].steps == [] and "Instructions" not in recipes[rid].raw_text
    assert recipes["thyme-R1"].source_url == "http://x/1"  # attribution stays on the recipe


def test_without_the_file_nothing_changes(shared, tmp_data):
    before = {rid: (r.steps, r.raw_text) for rid, r in reseed(shared).items()}
    assert not (tmp_data / "catalog_instructions.json").exists()
    after = {rid: (r.steps, r.raw_text) for rid, r in reseed(shared).items()}
    assert before == after and all("Instructions\n1." not in text for _, text in after.values() if text)


def test_a_corrupt_or_odd_file_is_ignored(shared, tmp_data):
    for content in ("not json", "[]", '{"R1": "oops"}', '{"R1": {"status": "found", "steps": "not a list"}}', '{"R1": {"status": "found", "steps": []}}', '{"R1": {"status": "found", "steps": [1, 2]}}'):
        (tmp_data / "catalog_instructions.json").write_text(content)
        assert load_steps() == {}
        assert reseed(shared)["thyme-R1"].steps == []


def test_only_the_shared_library_uses_the_file(shared, tmp_data):
    write_results(tmp_data, {"R1": {"status": "found", "steps": ["Boil."], "source_url": "x"}})
    catalog_without_instructions()
    mine = seed_import.import_seed_catalog(USER, store=shared, shared=False)
    assert all(r.steps == [] for r in mine)


def test_headings_are_kept_out_of_the_numbering_in_the_source_text():
    assert render_steps(["Dough:", "Mix.", "Knead.", "Notes:", "Keeps 3 days."]) == "[Dough]\n1. Mix.\n2. Knead.\n[Notes]\n3. Keeps 3 days."


def test_the_catalog_version_was_bumped_so_libraries_reseed():
    assert seed_import.CATALOG_VERSION >= 5  # 5 added prep_styles / hands_on_minutes


def test_an_older_library_reseeds_with_the_instructions_and_keeps_ratings(shared, tmp_data):
    for recipe in shared.list_for_user(SHARED_USER_ID):  # a library written by catalog v2: no instructions
        shared.put(recipe.model_copy(update={"catalog_version": 2}))
    marks.set_rating(USER, "shared", "thyme-R1", 5)
    copy = shared_library.make_my_own(USER, "thyme-R1", shared)
    write_results(tmp_data, {"R1": {"status": "found", "steps": ["Boil.", "Serve."], "source_url": "x"}})
    catalog_without_instructions()

    assert shared_library.ensure_shared_catalog(shared) == 3  # the version bump triggered the reseed
    assert shared.get(SHARED_USER_ID, "thyme-R1").steps == ["Boil.", "Serve."]
    assert {r.catalog_version for r in shared.list_for_user(SHARED_USER_ID)} == {seed_import.CATALOG_VERSION}
    assert marks.ratings_for_user(USER)["shared#thyme-R1"] == 5  # ratings survive
    assert shared.get(USER, copy.recipe_id).derived_from.recipe_id == "thyme-R1"  # and so do copies
    assert shared_library.ensure_shared_catalog(shared) == 0  # up to date now


def test_the_csv_wins_if_it_ever_has_instructions(shared, tmp_data):
    path = seed_import.CSV_PATH
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow([*HEADER])
        w.writerows([[*ROWS[0][:4], "From the CSV itself.", *ROWS[0][5:]], ROWS[1], ROWS[2]])
    write_results(tmp_data, {"R1": {"status": "found", "steps": ["From a page."], "source_url": "x"}})
    shared_library.reseed_shared_catalog(shared)  # (not reseed(): that helper would blank the CSV again)
    assert shared.get(SHARED_USER_ID, "thyme-R1").steps == ["From the CSV itself."]


def test_seeded_shared_recipes_carry_the_source_name_for_attribution(shared):
    with seed_import.CSV_PATH.open(newline="", encoding="utf-8") as fh:
        names = {r["recipe_id"]: r.get("source_name", "") for r in csv.DictReader(fh)}
    shared_library.reseed_shared_catalog(shared)
    got = {r.recipe_id: r.source_name for r in shared.list_for_user(SHARED_USER_ID)}
    assert got and all(got[f"thyme-{rid}"] == (n or None) for rid, n in names.items())


# ---- recipeYield (filling in the catalog's missing servings) ------------------------------------------------


def page_with_yield(value, instructions=("Mix.", "Bake.")):
    node = {"@type": "Recipe", "name": "Pie", "recipeIngredient": ["1 cup flour"], "recipeYield": value}
    if instructions is not None:
        node["recipeInstructions"] = list(instructions)
    return f'<html><head><script type="application/ld+json">{json.dumps(node)}</script></head><body>hi</body></html>'


@pytest.mark.parametrize("raw,expected", [
    ("4 servings", "4 servings"), ("Makes 24 cookies", "Makes 24 cookies"), (6, "6"), (6.0, "6.0"),
    (["4", "4 servings"], "4 / 4 servings"), (["8", "8"], "8"), ("  12 ", "12"), ("", None), ([], None), (None, None), (True, None),
    ({"unexpected": 1}, None), ("x" * 500, "x" * ci.MAX_YIELD_CHARS),
])
def test_the_yield_is_kept_as_written(raw, expected):
    assert ci.clean_yield(raw) == expected


def test_extract_page_reads_the_yield_alongside_the_steps():
    got = ci.extract_page(page_with_yield("4 servings"))
    assert got.steps == ["Mix.", "Bake."] and got.yield_text == "4 servings"
    no_steps = ci.extract_page(page_with_yield("6", instructions=None))
    assert no_steps.steps is None and "no instructions" in no_steps.reason and no_steps.yield_text == "6"  # a yield without instructions is still useful
    assert ci.extract_page("<html>no data</html>").yield_text is None
    assert extract(page_with_yield("4")) == (["Mix.", "Bake."], "")  # the old entry point is unchanged


def test_the_normal_backfill_also_saves_each_pages_yield(net, tmp_path):
    net.add("a.example", "/y", page_with_yield("4 servings"))
    net.add("a.example", "/n", page(["Mix."]))
    net.add("a.example", "/ny", page_with_yield("2", instructions=None))
    results, *_ = run(net, rows_for(("R1", "a.example", "/y"), ("R2", "a.example", "/n"), ("R3", "a.example", "/ny")), tmp_path)
    assert results["R1"]["yield"] == "4 servings" and results["R1"]["status"] == "found"
    assert results["R2"]["yield"] is None  # checked: the page has none
    assert results["R3"]["status"] == "missing" and results["R3"]["yield"] == "2"
    assert ci.load_yields(tmp_path / "catalog_instructions.json") == {"R1": "4 servings", "R3": "2"}


def yrows(*specs):
    """(id, host, path, csv_has_servings)"""
    return [CatalogRow(rid, f"https://{host}{path}", rid, has_servings=has) for rid, host, path, has in specs]


def test_yield_only_fetches_just_the_recipes_that_still_need_one(net, tmp_path):
    out = tmp_path / "catalog_instructions.json"
    out.write_text(json.dumps({
        "R1": {"source_url": "https://a.example/1", "status": "found", "steps": ["Keep me."], "fetched": "2026-01-01"},  # steps, no yield yet
        "R2": {"source_url": "https://a.example/2", "status": "found", "steps": ["Done."], "fetched": "2026-01-01", "yield": "4"},  # already has one
        "R3": {"source_url": "https://a.example/3", "status": "found", "steps": ["Checked."], "fetched": "2026-01-01", "yield": None},  # asked, page has none
        "R5": {"source_url": "https://a.example/5", "status": "failed", "error": "HTTP 500", "fetched": "2026-01-01"},
    }))
    for n in (1, 3, 4, 5, 6):
        net.add("a.example", f"/{n}", page_with_yield(f"{n} servings", instructions=[f"New steps {n}."]))
    rows = yrows(("R1", "a.example", "/1", False), ("R2", "a.example", "/2", False), ("R3", "a.example", "/3", False),
                 ("R4", "a.example", "/4", False), ("R5", "a.example", "/5", False), ("R6", "a.example", "/6", True))  # R6: the CSV has servings
    results, summary, _, logs = run(net, rows, tmp_path, yield_only=True)
    fetched = sorted(path for _host, path, *_ in net.log if path != "/robots.txt")
    assert fetched == ["/1", "/4", "/5"]  # not R2 (has a yield), R3 (already asked), R6 (the catalog has servings)
    assert results["R1"]["steps"] == ["Keep me."] and results["R1"]["yield"] == "1 servings"  # instructions kept, yield added
    assert results["R4"]["status"] == "found" and results["R4"]["yield"] == "4 servings"  # a new recipe gets the whole result
    assert results["R5"]["status"] == "found" and results["R5"]["steps"] == ["New steps 5."] and "error" not in results["R5"]
    assert results["R2"]["yield"] == "4" and results["R3"]["yield"] is None and "R6" not in results
    assert summary.skipped_have_servings == 1 and summary.skipped_existing == 2
    assert summary.pages_read == 3 and summary.yields_found == 3
    assert any("yield: '1 servings'" in line for line in logs)
    assert "recipeYield found on 3 of 3 readable pages" in "\n".join(summary.lines())


def test_a_page_without_a_yield_is_not_asked_again(net, tmp_path):
    net.add("a.example", "/1", page(["Mix."]))
    rows = yrows(("R1", "a.example", "/1", False))
    first, *_ = run(net, rows, tmp_path, yield_only=True)
    assert first["R1"]["yield"] is None
    net.log.clear()
    run(net, rows, tmp_path, yield_only=True)
    assert net.log == []  # recorded as checked, so no second visit
    net.log.clear()
    run(net, rows, tmp_path, yield_only=True, refresh=True)  # unless asked to
    assert any(path == "/1" for _h, path, *_ in net.log)


def test_a_failed_yield_fetch_keeps_what_was_already_saved(net, tmp_path):
    out = tmp_path / "catalog_instructions.json"
    out.write_text(json.dumps({"R1": {"source_url": "https://a.example/1", "status": "found", "steps": ["Keep me."], "fetched": "2026-01-01"}}))
    results, summary, *_ = run(net, yrows(("R1", "a.example", "/gone", False)), tmp_path, yield_only=True)  # 404
    assert results["R1"]["status"] == "found" and results["R1"]["steps"] == ["Keep me."] and "yield" not in results["R1"] and "_error" not in results["R1"]
    assert summary.total("failed") == 1  # reported, and tried again next time


def test_yield_only_uses_the_same_politeness_and_honours_limit_and_dry_run(net, tmp_path):
    for n in range(4):
        net.add("a.example", f"/{n}", page_with_yield(str(n + 1)))
    rows = yrows(*[(f"R{n}", "a.example", f"/{n}", False) for n in range(4)])
    results, summary, out, _ = run(net, rows, tmp_path, yield_only=True, limit=2, dry_run=True)
    assert len(results) == 2 and not out.exists()  # dry run writes nothing
    assert all(h["user-agent"] == ci.USER_AGENT for *_x, h in net.log)
    gaps = [b[2] - a[2] for a, b in zip(net.log, net.log[1:]) if a[0] == b[0]]
    assert gaps and min(gaps) >= ci.MIN_DELAY_SECONDS


def test_catalog_rows_know_which_recipes_have_servings(tmp_data, monkeypatch):
    path = tmp_data / "c.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["recipe_id", "name", "servings", "yield", "source_url"])
        w.writerows([["A", "a", "4", "", "https://x/a"], ["B", "b", "", "", "https://x/b"], ["C", "c", "", "6 cookies", "https://x/c"], ["D", "d", "serves many", "", "https://x/d"]])
    monkeypatch.setattr(seed_import, "CSV_PATH", path)
    assert {r.recipe_id: r.has_servings for r in ci.catalog_rows()} == {"A": True, "B": False, "C": True, "D": False}


def test_the_cli_has_the_flag():
    result = subprocess.run([sys.executable, str(BACKEND / "scripts" / "backfill_catalog_instructions.py"), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "--yield-only" in result.stdout


# ---- seeding the servings --------------------------------------------------------------------------------------


def catalog_with_servings(servings):
    """The fixture catalog with each recipe's CSV servings replaced (index 6 of the fixture header)."""
    with seed_import.CSV_PATH.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        for row, value in zip(ROWS, servings):
            w.writerow([*row[:6], value, *row[7:]])


def test_missing_servings_are_filled_from_the_pages_yield_and_the_csv_wins(shared, tmp_data):
    write_results(tmp_data, {
        "R1": {"status": "missing", "yield": "6 servings"},  # CSV blank: filled (a yield without instructions counts)
        "R2": {"status": "found", "steps": ["Mix."], "yield": "12 cookies"},  # CSV has 2: stays 2
        "R3": {"status": "found", "steps": ["Toast."], "yield": "Serves 4-6"},  # leading number only; "Serves" isn't one
    })
    catalog_with_servings(["", "2", ""])
    shared_library.reseed_shared_catalog(shared)
    got = {r.recipe_id: r.servings for r in shared.list_for_user(SHARED_USER_ID)}
    assert got == {"thyme-R1": 6, "thyme-R2": 2, "thyme-R3": None}


@pytest.mark.parametrize("raw,expected", [("4 servings", 4), ("24", 24), ("4-6 servings", 4), ("Makes 8", None), ("0 servings", None), ("500 cookies", None), (None, None)])
def test_the_yield_is_parsed_like_the_json_fast_path(shared, tmp_data, raw, expected):
    from app.modules.recipes.structured import parse_servings

    assert parse_servings(raw) == expected
    write_results(tmp_data, {"R1": {"status": "missing", "yield": raw}})
    catalog_with_servings(["", "2", "1"])
    shared_library.reseed_shared_catalog(shared)
    assert shared.get(SHARED_USER_ID, "thyme-R1").servings == expected


def test_without_the_file_servings_are_exactly_what_the_csv_says(shared, tmp_data):
    catalog_with_servings(["", "2", ""])
    shared_library.reseed_shared_catalog(shared)
    assert {r.recipe_id: r.servings for r in shared.list_for_user(SHARED_USER_ID)} == {"thyme-R1": None, "thyme-R2": 2, "thyme-R3": None}


def test_the_version_was_bumped_for_yields():
    assert seed_import.CATALOG_VERSION >= 6
