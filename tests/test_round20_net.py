"""Round 20: the request log of a run (netlog): what it records, what it never keeps, and how a run writes it."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from leanqa import __version__, project_settings
from leanqa.config import Settings
from leanqa.core import LeanQA
from leanqa.engine import netlog
from leanqa.engine.netlog import NetLog, endpoint_path, looks_secret, percentile, redact_url
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round20" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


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


def run_folder(core: LeanQA, detail: dict) -> Path:
    return core.settings.artifacts_dir / detail["id"]


def read_entries(core: LeanQA, detail: dict) -> list[dict]:
    lines = (run_folder(core, detail) / "network.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def visit(page: str, pause_ms: int = 800) -> str:
    return f"name: Visit\nsteps:\n  - goto: {page}\n  - wait: {pause_ms}\n"


def on_page(entries: list[dict], path: str) -> list[dict]:
    return [e for e in entries if e["page_path"] == path]


# --- runs against the fixture site ------------------------------------------------------------------------------
# The run's own start page and its build probes (fetches of manifest files) are in the log too, so the numbers of
# one page are read from the page's own entries and from per_page, not from the totals.
async def test_a_page_with_known_requests_is_counted_exactly(core, site):
    module, base = site
    detail = await run(core, base, visit("/net/basic"))
    network = detail["summary"]["network"]
    entries = read_entries(core, detail)
    mine = on_page(entries, "/net/basic")
    assert Counter(e["resource_type"] for e in mine) == {"document": 1, "stylesheet": 1, "script": 1, "image": 1,
                                                         "fetch": 1}
    assert next(p for p in network["per_page"] if p["path"] == "/net/basic")["requests"] == 5
    assert network["requests"] >= 5 and network["requests"] == len(entries)
    for kind in ("document", "stylesheet", "script", "image", "fetch"):
        assert network["by_type"][kind]["count"] >= 1
    image = next(e for e in mine if e["resource_type"] == "image")
    assert image["response_bytes"] >= module.IMAGE_BYTES  # the body plus the headers
    assert image["body_bytes"] == module.IMAGE_BYTES and image["content_type"] == "image/png"
    assert network["by_type"]["image"]["bytes"] >= module.IMAGE_BYTES
    assert network["transfer_bytes"] >= module.IMAGE_BYTES
    assert network["transfer_bytes"] == sum(e["response_bytes"] or 0 for e in entries)
    assert network["third_party"] == {"count": 0, "bytes": 0}
    assert len(json.dumps(network)) < 4096
    document = next(e for e in mine if e["resource_type"] == "document")
    assert document["protocol"] == "http/1.1" and document["status"] == 200 and document["from_cache"] is False
    assert document["started_ms"] >= 0 and document["duration_ms"] > 0
    assert not module.STATE["log"] == []  # the page was really served to the browser


async def test_a_slow_endpoint_shows_in_endpoints_and_slowest(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/slow", 1500))
    network = detail["summary"]["network"]
    endpoint = next(e for e in network["endpoints"] if e["endpoint"] == "GET /api/slow")
    assert endpoint["count"] == 1 and endpoint["errors"] == 0
    assert endpoint["p95_ms"] >= 400 and endpoint["max_ms"] >= 400
    assert any(item["path"] == "/api/slow" and item["ms"] >= 400 for item in network["slowest"])
    slow = next(e for e in read_entries(core, detail) if e["url"].endswith("/api/slow"))
    assert slow["wait"] is not None and slow["wait"] >= 390  # the time to first byte is the server's sleep


async def test_failed_means_a_status_of_400_or_more_or_a_network_failure(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/fail"))
    network = detail["summary"]["network"]
    entries = read_entries(core, detail)
    failed = [e for e in entries if e["failure"] or (e["status"] or 0) >= 400]
    assert network["failed"] == len(failed)  # the build probes of the run's start page may add 404s
    mine = {urlsplit(e["url"]).path: e["status"] for e in on_page(entries, "/net/fail")}
    assert mine["/static/missing.png"] == 404 and mine["/api/boom"] == 500
    assert network["failed"] >= 2
    endpoint = next(e for e in network["endpoints"] if e["endpoint"] == "GET /api/boom")
    assert endpoint["errors"] == 1 and endpoint["count"] == 1


async def test_a_redirect_names_where_it_came_from(core, site):
    _, base = site
    text = ("name: Redirect\nsteps:\n  - goto: /net/redirect\n  - click: Continue to the basic page\n"
            "  - wait: 800\n")
    detail = await run(core, base, text)
    entries = read_entries(core, detail)
    target = next(e for e in entries if urlsplit(e["url"]).path == "/net/basic" and e["resource_type"] == "document")
    assert target["redirected_from"].endswith("/net/old")
    old = next(e for e in entries if urlsplit(e["url"]).path == "/net/old")
    assert old["status"] == 302 and old["redirected_from"] == ""


async def test_a_secret_looking_query_value_is_never_stored(core, site):
    module, base = site
    detail = await run(core, base, visit("/net/secret"), {**QUIET, "capture_network": "full"})
    folder = run_folder(core, detail)
    for text in ((folder / "network.jsonl").read_text(encoding="utf-8"), (folder / "network.har").read_text("utf-8"),
                 json.dumps(detail["summary"]["network"])):
        assert module.SECRET_VALUE not in text
    call = next(e for e in read_entries(core, detail) if urlsplit(e["url"]).path == "/api/items"
                and "access_token" in e["url"])
    assert "access_token=REDACTED" in call["url"] and "page=2" in call["url"]
    har = json.loads((folder / "network.har").read_text("utf-8"))
    queries = [q for e in har["log"]["entries"] for q in e["request"]["queryString"] if q["name"] == "page"]
    assert queries == [{"name": "page", "value": "2"}]


async def test_a_gzip_answer_records_its_headers(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/gzip"))
    text = next(e for e in read_entries(core, detail) if urlsplit(e["url"]).path == "/api/text")
    assert text["content_encoding"] == "gzip"
    assert text["cache_control"] == "max-age=600"
    assert text["etag"] is True
    assert text["content_type"] == "text/plain"
    assert text["body_bytes"] is None  # the decoded size would need the body, which is never read
    assert text["response_bytes"] > 0


async def test_no_request_header_or_body_is_stored(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/basic"))
    allowed = {"url", "method", "resource_type", "status", "failure", "page_path", "started_ms", "duration_ms", "dns",
               "connect", "tls", "wait", "receive", "request_bytes", "response_bytes", "body_bytes", "encoded_bytes",
               "content_type", "content_encoding", "cache_control", "etag", "last_modified", "protocol",
               "from_cache", "redirected_from", "third_party", "blocked"}
    assert all(set(e) == allowed for e in read_entries(core, detail))


async def test_capture_network_off_attaches_nothing(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/basic"), {**QUIET, "capture_network": "off"})
    assert "network" not in detail["summary"]
    folder = run_folder(core, detail)
    assert not (folder / "network.jsonl").exists() and not (folder / "network.har").exists()


async def test_capture_network_summary_writes_the_entries_but_no_har(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/basic"))  # the default is summary
    folder = run_folder(core, detail)
    assert "network" in detail["summary"]
    assert (folder / "network.jsonl").exists() and not (folder / "network.har").exists()


async def test_capture_network_full_adds_a_valid_har(core, site):
    _, base = site
    detail = await run(core, base, visit("/net/basic"), {**QUIET, "capture_network": "full"})
    folder = run_folder(core, detail)
    assert (folder / "network.jsonl").exists()
    log = json.loads((folder / "network.har").read_text("utf-8"))["log"]
    assert log["version"] == "1.2" and log["creator"] == {"name": "LeanQA", "version": __version__}
    assert len(log["entries"]) == detail["summary"]["network"]["requests"]
    ids = {p["id"] for p in log["pages"]}
    for entry in log["entries"]:
        assert {"startedDateTime", "time", "request", "response", "cache", "timings"} <= set(entry)
        assert entry["pageref"] in ids
        assert {"blocked", "dns", "connect", "ssl", "send", "wait", "receive"} == set(entry["timings"])


# --- the setting ------------------------------------------------------------------------------------------------
def test_capture_network_is_a_global_default_and_a_project_setting():
    assert Settings().capture_network == "summary"
    assert "capture_network" in project_settings.PROJECT_KEYS
    assert project_settings.clean({"capture_network": "full"}) == {"capture_network": "full"}
    with pytest.raises(project_settings.SettingError):
        project_settings.clean({"capture_network": "everything"})
    applied = project_settings.apply_overrides(Settings(), {"capture_network": "off"})
    assert applied.capture_network == "off"


# --- units without a browser ------------------------------------------------------------------------------------
class FakeFrame:
    def __init__(self, url: str) -> None:
        self.page = type("FakePage", (), {"url": url})()


class FakeRequest:
    def __init__(self, url: str = "http://shop.test/api/x", kind: str = "fetch", method: str = "GET",
                 page: str = "http://shop.test/home") -> None:
        self.url, self.resource_type, self.method = url, kind, method
        self.redirected_from = None
        self.frame = FakeFrame(page)

    def is_navigation_request(self) -> bool:
        return self.resource_type == "document"


class FakeContext:
    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event: str, handler) -> None:
        self.handlers[event].remove(handler)


def test_query_values_that_look_like_secrets_are_replaced():
    url = "https://api.test/v1/items?access_token=abc123&page=2&api_key=k1&sessionId=s9&X-Auth=z&q=shoes&code=77"
    out = redact_url(url)
    assert out == ("https://api.test/v1/items?access_token=REDACTED&page=2&api_key=REDACTED&sessionId=REDACTED"
                   "&X-Auth=REDACTED&q=shoes&code=REDACTED")
    for name in ("token", "key", "secret", "password", "passwd", "auth", "signature", "sig", "code", "session", "sid",
                 "jwt", "TOKEN", "refresh_token", "client-secret", "userPassword", "oauth_signature"):
        assert looks_secret(name), name
    for name in ("page", "q", "design", "monkey", "sort", "tokenizer", "limit", "postcode_hint", "inside"):
        assert not looks_secret(name), name
    assert redact_url("http://a.test/p?x=1#frag") == "http://a.test/p?x=1"
    assert redact_url("http://a.test/p") == "http://a.test/p"
    assert redact_url("http://a.test/p?flag&k=") == "http://a.test/p?flag&k="


def test_a_value_equal_to_a_run_secret_is_replaced_whatever_the_name():
    secret = "-".join(("quiet", "harbor"))

    def redact(value):
        return value.replace(secret, "••••") if isinstance(value, str) else value

    assert redact_url(f"http://a.test/p?note={secret}&page=2", redact) == "http://a.test/p?note=REDACTED&page=2"
    assert redact_url(f"http://a.test/{secret}/p?page=2", redact) == "http://a.test/••••/p?page=2"


def test_ids_in_paths_are_grouped():
    assert endpoint_path("/api/orders/1042/items") == "/api/orders/:id/items"
    assert endpoint_path("/api/users/3f2b8c1e-9d4a-4b7e-8a11-0c5d6e7f8a9b") == "/api/users/:id"
    assert endpoint_path("/files/deadbeef0123") == "/files/:id"
    assert endpoint_path("/api/v2/items/9f8a7b6c5d") == "/api/v2/items/:id"
    assert endpoint_path("/api/orders/list") == "/api/orders/list"
    assert endpoint_path("/api/v2/items") == "/api/v2/items"
    assert endpoint_path("/") == "/"


def test_percentiles_use_the_nearest_rank():
    values = [float(n) for n in range(1, 11)]
    assert percentile(values, 50) == 5.0 and percentile(values, 95) == 10.0 and percentile(values, 10) == 1.0
    assert percentile([7.0], 95) == 7.0
    assert percentile([30.0, 10.0, 20.0], 50) == 20.0
    assert percentile([], 50) == 0.0


def test_the_log_is_capped_and_counts_what_it_dropped():
    log = NetLog(max_entries=3)
    for kind in ("document", "image", "image", "image", "fetch", "script"):
        log._on_request(FakeRequest(kind=kind))
    assert len(log.entries) == 3 and log.dropped == {"image": 1, "fetch": 1, "script": 1}
    assert log.summary()["dropped"] == {"image": 1, "fetch": 1, "script": 1}
    assert netlog.MAX_ENTRIES == 5000


def test_a_handler_that_raises_does_not_raise_into_playwright():
    class Broken:
        @property
        def url(self):
            raise RuntimeError("no url")

        def __getattr__(self, name):
            raise RuntimeError(name)

    log = NetLog()
    log._on_request(Broken())
    log._on_response(Broken())
    log._on_failed(Broken())  # not a request the log knows: ignored
    assert log.handler_errors == 2 and log.entries == []
    assert log.summary()["handler_errors"] == 2


async def test_a_finish_that_raises_is_counted_and_goes_on():
    log = NetLog()
    request = FakeRequest()
    log._on_request(request)  # a fake without timing or sizes: the finish handler fails inside
    log._on_finished(request)
    await log.settle()
    assert log.handler_errors == 1 and len(log.entries) == 1


def test_attach_listens_on_the_context_once_and_detach_removes_it():
    context = FakeContext()
    log = NetLog()
    log.attach(context)
    log.attach(context)
    assert set(context.handlers) == set(netlog.EVENTS) and all(len(v) == 1 for v in context.handlers.values())
    log.detach()
    assert all(not v for v in context.handlers.values())


def test_the_summary_stays_small_with_many_pages_and_endpoints():
    log = NetLog(is_own=lambda host: host == "shop.test")
    for page in range(60):
        for call in range(6):
            kind = "fetch" if call % 2 else "script"
            url = f"http://shop.test/api/section-{page}/items/{page * 100 + call}/details-with-a-long-name"
            log._on_request(FakeRequest(url, kind, page=f"http://shop.test/pages/{page}/with/a/long/path/to/show"))
    for entry in log.entries:
        entry.update(status=200, duration_ms=12.0, response_bytes=500)
    summary = log.summary()
    assert summary["requests"] == 360
    assert len(json.dumps(summary)) <= netlog.SUMMARY_LIMIT
    assert len(summary["per_page"]) <= 20 and len(summary["endpoints"]) <= 20


def test_third_party_hosts_are_counted_apart():
    log = NetLog(is_own=lambda host: host == "shop.test")
    log._on_request(FakeRequest("http://shop.test/a.js", "script"))
    log._on_request(FakeRequest("https://cdn.other.test/lib.js", "script"))
    log.entries[1].update(status=200, response_bytes=900, duration_ms=5.0)
    summary = log.summary()
    assert summary["third_party"] == {"count": 1, "bytes": 900}
    assert [e["third_party"] for e in log.entries] == [False, True]


def test_the_har_has_every_required_key_without_a_browser():
    log = NetLog()
    log._on_request(FakeRequest("http://shop.test/p?token=x&a=1", "fetch"))
    log._on_request(FakeRequest("http://shop.test/", "document", page="about:blank"))
    log.entries[0].update(status=200, duration_ms=12.5, response_bytes=300, encoded_bytes=200, content_type="text/plain")
    har = log.to_har()["log"]
    assert har["version"] == "1.2" and len(har["entries"]) == 2 and len(har["pages"]) == 2
    first = har["entries"][0]
    assert first["request"]["queryString"] == [{"name": "token", "value": "REDACTED"}, {"name": "a", "value": "1"}]
    assert first["startedDateTime"].endswith("Z") and first["time"] == 12.5
    assert first["timings"]["dns"] == -1 and first["response"]["bodySize"] == 200
    for key in ("method", "url", "httpVersion", "headers", "queryString", "cookies", "headersSize", "bodySize"):
        assert key in first["request"]
    for key in ("status", "statusText", "httpVersion", "headers", "cookies", "content", "redirectURL", "headersSize",
                "bodySize"):
        assert key in first["response"]
    json.dumps(har)


async def test_nothing_runs_in_the_background_after_settle():
    log = NetLog()
    await log.settle()
    assert not log._tasks
    await asyncio.sleep(0)
