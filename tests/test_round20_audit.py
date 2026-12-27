"""Round 20: the network audit, which turns the request log into findings (rules in engine.checks.network_rules)."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
from pathlib import Path
from typing import Any

import pytest

from leanqa import project_settings
from leanqa.core import LeanQA
from leanqa.engine import hostload
from leanqa.engine.checks import network_rules as rules
from leanqa.engine.checks import page as page_checks
from leanqa.scenarios import generator, scope
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round20" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 4000}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round20_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(autouse=True)
def fresh_state(site):
    site[0].reset()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def audit_page(path: str) -> str:
    return f"name: Audit\nsteps:\n  - goto: {path}\n  - audit: [network]\n"


async def findings(core: LeanQA, base: str, path: str, settings: dict | None = None) -> list[dict[str, Any]]:
    detail = await run(core, base, audit_page(path), settings)
    return [i for i in detail["issues"] if i["kind"] == "network" and i["details"].get("rule")]


def of_rule(issues: list[dict[str, Any]], rule: str) -> list[dict[str, Any]]:
    return [i for i in issues if i["details"]["rule"] == rule]


async def only_rule(core, base, path, rule, settings=None):
    """The audit's findings of ``path``: the one rule asked about, and (to show the page is isolated) no other."""
    found = await findings(core, base, path, settings)
    assert {i["details"]["rule"] for i in found} <= {rule}, [i["title"] for i in found]
    return of_rule(found, rule)


def paths(issue: dict[str, Any]) -> list[str]:
    return [r["path"] for r in issue["details"]["requests"]]


# --- one page that must be flagged and a look-alike that must not, per rule --------------------------------------
async def test_text_sent_without_compression_is_one_finding_and_the_gzip_twin_is_clean(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/plain", "uncompressed-text")
    assert issue["title"].startswith("2 text files are sent uncompressed (")
    assert issue["severity"] == "medium" and issue["details"]["total"] == 2  # 213 KB in all
    assert sorted(paths(issue)) == ["/audit/res/big.js", "/audit/res/data.json"]
    assert {r["type"] for r in issue["details"]["requests"]} == {"script", "fetch"}
    assert await only_rule(core, base, "/audit/gzip", "uncompressed-text") == []  # also holds a 501-byte script


async def test_a_development_server_makes_the_compression_finding_info(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/plain?dev=1", "uncompressed-text")
    assert issue["severity"] == "info" and issue["details"]["dev_server"] == "Python's http.server"
    assert "development server" in issue["description"]


async def test_static_files_without_caching_are_one_finding_and_the_cached_twin_is_clean(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/nocache", "uncached-static")
    assert issue["title"].startswith("3 static files are served without caching")
    assert issue["severity"] == "low" and issue["details"]["total"] == 3
    assert sorted(paths(issue)) == ["/audit/res/nocache.css", "/audit/res/nocache.js", "/audit/res/nostore.png"]
    assert [r["cache_control"] for r in issue["details"]["requests"] if r["path"].endswith("nostore.png")] \
        == ["no-store"]
    assert await only_rule(core, base, "/audit/cached", "uncached-static") == []  # max-age, ETag only, immutable


async def test_a_slow_answer_is_a_finding_and_a_quick_one_is_not(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/slow", "slow-requests")
    assert issue["title"].startswith("1 request takes over 1.0 s to start answering")
    assert issue["severity"] in ("low", "info")  # info when the machine running the test was busy
    assert paths(issue) == ["/audit/api/slow"] and issue["details"]["requests"][0]["wait_ms"] >= 1000
    assert await only_rule(core, base, "/audit/quick", "slow-requests") == []


async def test_two_redirects_in_a_row_are_a_finding_and_one_is_not(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/hops", "redirect-chains")
    assert issue["title"].startswith("1 request goes through a chain of redirects (longest: 2 in a row)")
    assert paths(issue) == ["/audit/res/hop.js"] and issue["details"]["requests"][0]["redirects"] == 2
    assert await only_rule(core, base, "/audit/onehop", "redirect-chains") == []


async def test_the_same_get_three_times_is_a_finding_twice_and_posts_are_not(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/thrice", "repeated-requests")
    assert issue["title"].startswith("1 request is sent 3 or more times (most often 3 times)")
    assert issue["details"]["requests"] == [{"path": "/audit/api/ping", "type": "fetch", "times": 3}]
    assert await only_rule(core, base, "/audit/twice", "repeated-requests") == []
    assert await only_rule(core, base, "/audit/posts", "repeated-requests") == []


async def test_a_heavy_image_is_a_finding_and_a_small_one_is_not(core, site):
    _, base = site
    (issue,) = await only_rule(core, base, "/audit/bigimage", "heavy-images")
    assert issue["title"].startswith("1 image is heavy on the wire (")
    assert issue["severity"] == "low" and paths(issue) == ["/audit/res/big.png"]
    assert issue["details"]["requests"][0]["bytes"] >= 600 * 1024
    assert await only_rule(core, base, "/audit/smallimage", "heavy-images") == []


async def test_a_page_that_is_sent_well_files_no_network_issue_at_all(core, site):
    _, base = site
    detail = await run(core, base, audit_page("/audit/clean"))
    assert [i["title"] for i in detail["issues"] if i["kind"] == "network"] == []
    assert "network" in detail["summary"]["coverage"]["pages"][0]["done"]


async def test_the_same_finding_on_the_same_page_has_the_same_fingerprint_in_every_run(core, site):
    _, base = site
    first = await only_rule(core, base, "/audit/thrice", "repeated-requests")
    second = await only_rule(core, base, "/audit/thrice", "repeated-requests")
    assert first[0]["fingerprint"] == second[0]["fingerprint"] and first[0]["ref"] == second[0]["ref"]


async def test_with_capture_off_nothing_is_filed_and_the_coverage_says_why(core, site):
    _, base = site
    detail = await run(core, base, audit_page("/audit/plain"), {**QUIET, "capture_network": "off"})
    assert [i for i in detail["issues"] if i["kind"] == "network"] == []
    page = detail["summary"]["coverage"]["pages"][0]
    assert "network" not in page["done"] and page["skipped"]["network"] == "capture_network is off"
    lines = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert any("network:" in line and "capture_network is off" in line for line in lines)


# --- the rules on hand-built entries (no browser) ----------------------------------------------------------------
KB = 1024
HOST = "http://shop.test"


def entry(path: str = "/a.js", kind: str = "script", **fields: Any) -> dict[str, Any]:
    """A log entry as netlog writes it, for an own-host answer that came; ``fields`` replace what is given."""
    base: dict[str, Any] = {
        "url": HOST + path, "method": "GET", "resource_type": kind, "status": 200, "failure": "",
        "page_path": "/home", "started_ms": 100.0, "duration_ms": 20.0, "dns": None, "connect": None, "tls": None,
        "wait": 20.0, "receive": 1.0, "request_bytes": 300, "response_bytes": 1000, "body_bytes": None,
        "encoded_bytes": 800, "content_type": "", "content_encoding": "", "cache_control": "max-age=60",
        "etag": False, "protocol": "h2", "from_cache": False, "redirected_from": "", "third_party": False,
        "blocked": False}
    return {**base, **fields}


def text(path: str = "/a.js", size: int | None = 5 * KB, **fields: Any) -> dict[str, Any]:
    return entry(path, "script", encoded_bytes=size, response_bytes=None if size is None else size + 200,
                 content_type="text/javascript", **fields)


def test_text_must_be_own_plain_200_and_at_least_two_kilobytes():
    assert rules.uncompressed_text([text(size=2 * KB - 1)]) is None
    assert rules.uncompressed_text([text(size=2 * KB)]).total == 1
    assert rules.uncompressed_text([text(size=None)]) is None  # no size known: not flagged
    assert rules.uncompressed_text([text(content_encoding="gzip"), text(content_encoding="br")]) is None
    assert rules.uncompressed_text([text(third_party=True), text(third_party=None)]) is None
    assert rules.uncompressed_text([text(status=304), text(status=404), text(status=0), text(status=None)]) is None
    assert rules.uncompressed_text([entry("/p.png", "image", encoded_bytes=9 * KB, content_type="image/png")]) is None


def test_text_size_falls_back_to_the_counted_response_when_the_body_size_is_unknown():
    only_response = entry("/a.js", "script", encoded_bytes=None, response_bytes=3 * KB)
    assert rules.uncompressed_text([only_response]).numbers == {"bytes": 3 * KB}


def test_text_is_decided_by_the_type_or_by_the_content_type():
    fetch = entry("/api", "fetch", encoded_bytes=4 * KB, content_type="")
    svg = entry("/logo.svg", "image", encoded_bytes=4 * KB, content_type="image/svg+xml")
    font = entry("/f.woff2", "font", encoded_bytes=40 * KB, content_type="font/woff2")
    assert rules.uncompressed_text([fetch]).total == 1
    assert rules.uncompressed_text([svg]).total == 1
    assert rules.uncompressed_text([font]) is None


def test_uncompressed_text_is_low_below_a_hundred_kilobytes_in_all_and_medium_from_there():
    assert rules.uncompressed_text([text("/a.js", 50 * KB), text("/b.js", 49 * KB)]).severity == "low"
    assert rules.uncompressed_text([text("/a.js", 50 * KB), text("/b.js", 50 * KB)]).severity == "medium"
    found = rules.uncompressed_text([text("/a.js", 3 * KB)])
    assert found.title == "1 text file is sent uncompressed (3 KB)" and found.dev_sensitive


def test_the_listing_holds_eight_requests_and_the_total_counts_them_all():
    found = rules.uncompressed_text([text(f"/s{n}.js", (10 + n) * KB) for n in range(12)])
    assert found.total == 12 and len(found.requests) == rules.MAX_LISTED == 8
    assert found.requests[0]["path"] == "/s11.js"  # the biggest first
    assert found.title.startswith("12 text files are sent uncompressed")
    assert "and 4 more" in found.detail


def static(kind: str = "script", **fields: Any) -> dict[str, Any]:
    return entry("/s." + kind, kind, **{"cache_control": "", "etag": False, **fields})


def test_a_static_file_with_no_lifetime_and_no_etag_is_flagged_and_revalidation_is_fine():
    assert rules.uncached_static([static()]).total == 1
    assert rules.uncached_static([static(cache_control="max-age=60")]) is None
    assert rules.uncached_static([static(cache_control="public, immutable")]) is None
    assert rules.uncached_static([static(etag=True)]) is None
    assert rules.uncached_static([static(etag=None)]) is None  # not known: not flagged


def test_no_store_is_flagged_even_with_an_etag_or_a_lifetime():
    assert rules.uncached_static([static(cache_control="no-store", etag=True)]).total == 1
    assert rules.uncached_static([static(cache_control="max-age=60, No-Store")]).total == 1
    assert rules.uncached_static([static(cache_control="no-cache", etag=True)]) is None


def test_caching_covers_only_own_static_answers_that_came():
    for kind in ("stylesheet", "script", "image", "font", "media"):
        assert rules.uncached_static([static(kind)]).total == 1, kind
    assert rules.uncached_static([static("document"), static("fetch"), static("xhr")]) is None
    assert rules.uncached_static([static(third_party=True), static(status=404), static(status=304)]) is None
    found = rules.uncached_static([static()])
    assert found.severity == "low" and found.dev_sensitive
    assert found.title == "1 static file is served without caching"


def waits(ms: float | None, **fields: Any) -> dict[str, Any]:
    return entry("/api/x", "fetch", wait=ms, **fields)


def test_a_slow_first_byte_is_low_from_a_second_and_medium_from_three():
    assert rules.slow_requests([waits(999.0)]) is None
    assert rules.slow_requests([waits(1000.0)]).severity == "low"
    assert rules.slow_requests([waits(2999.0)]).severity == "low"
    found = rules.slow_requests([waits(1500.0), waits(3000.0)])
    assert found.severity == "medium" and found.total == 2 and found.timing
    assert found.title == "2 requests take over 1.0 s to start answering (slowest 3.0 s)"
    assert found.requests[0]["wait_ms"] == 3000.0


def test_a_wait_that_is_not_known_or_not_the_apps_is_not_judged():
    assert rules.slow_requests([waits(None)]) is None
    assert rules.slow_requests([waits(5000.0, third_party=True), waits(5000.0, third_party=None)]) is None
    assert rules.slow_requests([waits(5000.0, status=0, failure="net::ERR_FAILED"), waits(5000.0, status=500)]) is None
    assert rules.slow_requests([waits(5000.0, blocked=True, status=0, failure="blocked")]) is None
    assert rules.slow_requests([entry("/", "document", wait=5000.0)]) is None  # perf reports the page's own wait


def chain(*paths: str, kind: str = "script") -> list[dict[str, Any]]:
    """Requests that each redirected to the next; the last one answered."""
    out = []
    for n, path in enumerate(paths):
        last = n == len(paths) - 1
        out.append(entry(path, kind, status=200 if last else 302, started_ms=100.0 + n,
                         redirected_from=HOST + paths[n - 1] if n else ""))
    return out


def test_one_redirect_is_normal_and_two_in_a_row_are_a_finding():
    assert rules.redirect_chains(chain("/a", "/b")[1:], chain("/a", "/b")) is None
    log = chain("/a", "/b", "/c")
    found = rules.redirect_chains([log[2]], log)
    assert found.total == 1 and found.requests == [{"path": "/c", "type": "script", "redirects": 2}]
    assert found.severity == "low" and "longest: 2 in a row" in found.title


def test_a_longer_chain_is_counted_once_at_its_end_and_the_hops_of_other_paths_are_found_in_the_log():
    log = chain("/a", "/b", "/c", "/d")
    page = [e for e in log if e["status"] == 200]  # the hops themselves answered 302 and belong to other paths
    found = rules.redirect_chains(page, log)
    assert found.total == 1 and found.requests[0]["redirects"] == 3


def test_the_pages_own_document_reached_through_two_redirects_is_a_finding():
    log = chain("/old", "/older", "/home", kind="document")
    found = rules.redirect_chains([log[2]], log)
    assert found.total == 1 and found.requests[0]["type"] == "document"


def test_a_chain_with_a_missing_start_or_a_loop_still_ends():
    log = chain("/a", "/b", "/c")
    assert rules.redirect_chains([log[2]], log[1:]).requests[0]["redirects"] == 2  # the first hop was never logged
    loop = [entry("/a", status=302, redirected_from=HOST + "/b"), entry("/b", status=302, redirected_from=HOST + "/a")]
    last = entry("/a", redirected_from=HOST + "/b", started_ms=300.0)
    assert rules.redirect_chains([last], [*loop, last]) is not None  # ended at MAX_CHAIN or when no hop was left


def test_a_redirected_request_that_failed_is_not_reported_as_a_chain():
    log = chain("/a", "/b", "/c")
    log[2].update(status=404)
    assert rules.redirect_chains([log[2]], log) is None


def get(path: str = "/api/ping", **fields: Any) -> dict[str, Any]:
    return entry(path, "fetch", **fields)


def test_the_same_get_three_times_is_a_finding_and_twice_is_not():
    assert rules.repeated_requests([get(), get()]) is None
    found = rules.repeated_requests([get(), get(), get(), get("/api/other")])
    assert found.total == 1 and found.requests == [{"path": "/api/ping", "type": "fetch", "times": 3}]
    assert found.title == "1 request is sent 3 or more times (most often 3 times)"


def test_repeats_need_the_same_method_and_the_exact_address_on_the_own_host():
    assert rules.repeated_requests([get("/api/p?page=1"), get("/api/p?page=2"), get("/api/p?page=3")]) is None
    assert rules.repeated_requests([get(method="POST")] * 3) is None
    assert rules.repeated_requests([entry("/", "document")] * 3) is None
    assert rules.repeated_requests([get(third_party=True)] * 3) is None
    assert rules.repeated_requests([get(status=0, failure="x"), get(blocked=True), get(status=500), get()]) is None
    assert rules.repeated_requests([get("/api/p?page=1")] * 3).requests[0]["path"] == "/api/p?page=1"


def image(size: int | None, **fields: Any) -> dict[str, Any]:
    return entry("/i.jpg", "image", response_bytes=size, content_type="image/jpeg", **fields)


def test_an_image_is_low_from_five_hundred_kilobytes_and_medium_from_one_and_a_half_megabytes():
    assert rules.heavy_images([image(500 * KB - 1)]) is None
    assert rules.heavy_images([image(500 * KB)]).severity == "low"
    assert rules.heavy_images([image(1536 * KB - 1)]).severity == "low"
    found = rules.heavy_images([image(1536 * KB), image(600 * KB)])
    assert found.severity == "medium" and found.total == 2
    assert found.title == "2 images are heavy on the wire (2.1 MB)"


def test_an_image_whose_size_is_unknown_or_that_did_not_come_is_not_judged():
    assert rules.heavy_images([image(None)]) is None
    assert rules.heavy_images([image(900 * KB, status=0, failure="x"), image(900 * KB, status=404)]) is None
    assert rules.heavy_images([entry("/v.mp4", "media", response_bytes=9 * 1024 * KB)]) is None


def weight(kind: str, size: int, third: bool | None = True) -> dict[str, Any]:
    return entry(f"/{kind}-{size}", kind, response_bytes=size, third_party=third)


def test_third_party_weight_needs_more_than_half_of_the_bytes_and_more_than_five_hundred_kilobytes():
    both = [weight("script", 600 * KB), weight("image", 300 * KB, False)]
    found = rules.third_party_weight(both)
    assert found.severity == "info" and found.numbers["share_percent"] == 67 and found.site_wide
    assert found.title == "Third-party requests are 67% of the page's weight (600 KB)"
    assert rules.third_party_weight([weight("script", 400 * KB), weight("image", 50 * KB, False)]) is None  # small
    assert rules.third_party_weight([weight("script", 600 * KB), weight("image", 700 * KB, False)]) is None  # <50%
    assert rules.third_party_weight([weight("script", 600 * KB), weight("image", 600 * KB, False)]) is None  # =50%
    assert rules.third_party_weight([weight("script", 900 * KB, None), weight("image", 10 * KB, False)]) is None
    assert rules.third_party_weight([weight("script", 900 * KB), entry(response_bytes=None)]) is not None
    assert rules.third_party_weight([]) is None


def test_third_party_weight_names_the_hosts():
    other = entry("/x.js", "script", url="https://cdn.other.test/x.js", response_bytes=700 * KB, third_party=True)
    found = rules.third_party_weight([other])
    assert found.requests == [{"path": "cdn.other.test/x.js", "type": "script", "bytes": 700 * KB}]


def over(protocol: str, count: int = 20, **fields: Any) -> list[dict[str, Any]]:
    return [entry(f"/r{n}.js", protocol=protocol, **fields) for n in range(count)]


def test_twenty_requests_all_over_http_one_on_an_https_page_are_info():
    found = rules.old_protocol(over("http/1.1"), https=True)
    assert found.severity == "info" and found.total == 20 and found.dev_sensitive
    assert found.title == "The page's 20 requests all use HTTP/1.1"
    assert rules.old_protocol(over("http/1.1", 19), https=True) is None
    assert rules.old_protocol([*over("http/1.1", 25), entry("/x.js", protocol="h2")], https=True) is None
    assert rules.old_protocol(over("h3", 30), https=True) is None


def test_the_protocol_is_never_judged_on_a_local_or_development_address_and_unknown_ones_are_ignored():
    assert rules.old_protocol(over("http/1.1", 30), https=False) is None
    assert rules.old_protocol([*over("http/1.1", 20), *over("", 5)], https=True).total == 20
    assert rules.old_protocol(over("http/1.1", 30, third_party=True), https=True) is None


# --- the audit around the rules, with a stand-in for the page and the run ----------------------------------------
class FakePage:
    def __init__(self, url: str) -> None:
        self.url = url


class FakeLog:
    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries = entries
        self.settled = 0

    async def settle(self) -> None:
        self.settled += 1


class FakeContext:
    def __init__(self, entries: list[dict[str, Any]] | None, headers: dict[str, str] | None = None) -> None:
        self.netlog = None if entries is None else FakeLog(entries)
        self.main_headers: dict[str, dict[str, str]] = {}
        self.host_load: dict[str, Any] = {}
        self.scoped = False
        self.notices: dict[str, Any] = {}
        self.lines: list[str] = []
        self.issues: list[dict[str, Any]] = []
        self.covered: list[tuple[str, str, str, str]] = []
        self.headers = headers

    def log(self, message: str, level: str = "info") -> None:
        self.lines.append(message)

    def notice(self, code: str, *args: Any, **kwargs: Any) -> None:
        self.notices[code] = args

    def cover(self, url: str, check: str, status: str = "done", reason: str = "") -> None:
        self.covered.append((url, check, status, reason))

    async def add_issue(self, kind: str, severity: str, title: str, description: str = "", **fields: Any) -> None:
        self.issues.append({"kind": kind, "severity": severity, "title": title, "description": description, **fields})


def audit(url: str, entries: list[dict[str, Any]] | None, monkeypatch, busy: bool | None = False,
          headers: dict[str, str] | None = None) -> FakeContext:
    ctx = FakeContext(entries)
    if headers is not None:
        ctx.main_headers[url] = headers
    sample = None if busy is None else {"load1": 9.0, "cpus": 2, "per_cpu": 4.5, "busy": True} if busy else \
        {"load1": 0.1, "cpus": 8, "per_cpu": 0.01, "busy": False}
    monkeypatch.setattr(hostload, "sample", lambda: sample)
    asyncio.run(page_checks.audit_network(FakePage(url), ctx))  # type: ignore[arg-type]
    return ctx


def test_the_audit_reads_only_the_entries_of_the_page_it_audits(monkeypatch):
    mine = [text("/a.js", 9 * KB, page_path="/home")]
    other = [text("/b.js", 9 * KB, page_path="/about"), text("/c.js", 9 * KB, page_path="")]
    ctx = audit(HOST + "/home", [*mine, *other], monkeypatch)
    assert [i["details"]["requests"][0]["path"] for i in ctx.issues] == ["/a.js"]
    assert ctx.netlog.settled == 1
    assert any(line.startswith(f"network: {HOST}/home: 1 request(s) looked at, 1 finding(s)") for line in ctx.lines)


def test_only_what_started_with_the_last_navigation_to_the_page_counts():
    doc = lambda ms: entry("/home", "document", page_path="/home", started_ms=ms)  # noqa: E731
    log = [doc(10.0), text("/old.js", page_path="/home", started_ms=20.0), doc(500.0),
           text("/new.js", page_path="/home", started_ms=520.0), text("/x.js", page_path="/else", started_ms=530.0)]
    assert [e["url"] for e in page_checks.page_requests(log, "/home")] == [HOST + "/home", HOST + "/new.js"]
    # without a navigation to the path in the log (a route change in a single-page app) every entry of the path counts
    assert len(page_checks.page_requests([log[1], log[4]], "/home")) == 1


def test_a_local_address_or_development_server_is_never_judged_on_its_protocol(monkeypatch):
    many = over("http/1.1", 25, page_path="/home")
    assert audit("http://localhost:3000/home", many, monkeypatch).issues == []
    public = audit("https://shop.test/home", [dict(e, url=e["url"].replace("http:", "https:")) for e in many],
                   monkeypatch)
    assert [(i["severity"], i["details"]["rule"]) for i in public.issues] == [("info", "old-protocol")]


def test_a_development_server_makes_compression_and_caching_info_and_a_production_one_does_not(monkeypatch):
    log = [text("/a.js", 150 * KB, page_path="/home"), static(page_path="/home")]
    plain = audit("http://127.0.0.1:8000/home", log, monkeypatch, headers={"server": "nginx"})
    assert sorted((i["details"]["rule"], i["severity"]) for i in plain.issues) == [
        ("uncached-static", "low"), ("uncompressed-text", "medium")]
    dev = audit("http://127.0.0.1:8000/home", log, monkeypatch, headers={"server": "BaseHTTP/0.6 Python/3.12"})
    assert {i["severity"] for i in dev.issues} == {"info"}
    assert all(i["details"]["dev_server"] == "Python's http.server" for i in dev.issues)


def test_on_a_busy_machine_a_slow_answer_is_info_with_the_load_and_one_notice(monkeypatch):
    log = [waits(4000.0, page_path="/home")]
    ctx = audit(HOST + "/home", log, monkeypatch, busy=True)
    (issue,) = ctx.issues
    assert issue["severity"] == "info" and issue["details"]["busy_host"] is True and "busy-host" in ctx.notices
    assert issue["details"]["host_load"]["busy"] and any("filed as info: this machine was busy" in x for x in ctx.lines)
    calm = audit(HOST + "/home", log, monkeypatch, busy=False).issues[0]
    assert calm["severity"] == "medium" and "busy_host" not in calm["details"]
    unknown = audit(HOST + "/home", log, monkeypatch, busy=None).issues[0]
    assert unknown["severity"] == "medium" and "host_load" not in unknown["details"]


def test_a_site_wide_finding_is_the_sites_origin_only_when_the_project_declared_a_scope(monkeypatch):
    log = [weight("script", 900 * KB) | {"page_path": "/home"}, weight("image", 100 * KB, False) | {"page_path": "/home"}]
    assert "origin" not in audit(HOST + "/home", log, monkeypatch).issues[0]["details"]

    ctx = FakeContext(log)
    ctx.scoped = True
    monkeypatch.setattr(hostload, "sample", lambda: None)
    asyncio.run(page_checks.audit_network(FakePage(HOST + "/home"), ctx))  # type: ignore[arg-type]
    assert ctx.issues[0]["details"]["origin"] == "site"


def test_without_a_request_log_the_audit_files_nothing_and_says_so(monkeypatch):
    ctx = audit(HOST + "/home", None, monkeypatch)
    assert ctx.issues == [] and ctx.covered == [(HOST + "/home", "network", "skipped", "capture_network is off")]
    assert any("could not be audited: capture_network is off" in line for line in ctx.lines)
    assert page_checks._not_measurable(ctx, HOST + "/home", "network") == "capture_network is off"  # type: ignore[arg-type]
    assert page_checks._not_measurable(FakeContext([]), HOST + "/home", "network") == ""  # type: ignore[arg-type]


def test_the_audit_makes_every_finding_once_per_page_and_none_for_a_page_without_problems(monkeypatch):
    fine = [text("/a.js", 500, page_path="/home")]
    ctx = audit(HOST + "/home", fine, monkeypatch)
    assert ctx.issues == [] and any("0 finding(s)" in line for line in ctx.lines)
    two = [get(page_path="/home")] * 3 + [text("/a.js", 5 * KB, page_path="/home")]
    ctx = audit(HOST + "/home", two, monkeypatch)
    assert sorted(i["details"]["rule"] for i in ctx.issues) == ["repeated-requests", "uncompressed-text"]
    assert {i["fingerprint"] for i in ctx.issues} == {f"network|{r}|{HOST}/home" for r in
                                                      ("repeated-requests", "uncompressed-text")}


# --- registered where the other audits are -----------------------------------------------------------------------
def test_network_is_a_known_check_a_default_audit_and_a_project_setting():
    assert "network" in page_checks.AUDIT_FUNCS and "network" in scope.PAGE_AUDITS
    assert scope.split_checks(["network"]) == (["network"], [])
    assert "network" in scope.split_checks(None)[0] and "network" in scope.CHECKS
    assert project_settings.clean({"audits": ["network"]}) == {"audits": ["network"]}
    (scenario,) = scope.scenarios_for_scope(["/shop"], ["network"])[:1]
    assert scenario.steps[0].value["audits"] == ["network"]


@pytest.mark.parametrize("goal", ["check the network", "look at the requests this page makes", "is caching set up",
                                  "is the text compression on", "list the network requests"])
def test_a_goal_about_the_wire_selects_the_network_audit(goal):
    assert "network" in generator.checks_for_goal(goal)


def test_a_goal_about_failed_requests_or_something_else_does_not():
    assert "network" not in generator.checks_for_goal("watch for failed requests")
    assert "network" not in generator.checks_for_goal("Report any failed network request to /public/v1")
    assert "network" not in generator.checks_for_goal("look for network errors")
    assert "network" not in generator.checks_for_goal("check the contrast on the home page")


def test_a_hint_for_the_words_people_use_points_at_the_audit():
    assert scope.suggest("caching") == "network" and scope.suggest("compression") == "network"


def test_a_file_with_only_a_last_modified_date_is_not_without_caching():
    from leanqa.engine.checks.network_rules import _not_cacheable

    bare = {"cache_control": "", "etag": False, "last_modified": False}
    assert _not_cacheable(bare)
    assert not _not_cacheable({**bare, "last_modified": True})  # the browser can ask whether it changed
    assert _not_cacheable({"cache_control": "no-store", "etag": True, "last_modified": True})
    assert not _not_cacheable({**bare, "etag": None})  # not known is not "none"
