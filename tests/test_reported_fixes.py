"""Problems found while testing a Laravel app through the MCP server, each with the check that it stays fixed."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
from pathlib import Path

import pytest

from leanqa.analyzer import analyze_project
from leanqa.analyzer.laravel import artisan_routes, parse
from leanqa.core import LeanQA
from leanqa.mcp.server import _ai_line, build_mcp, run_report
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "laravel_like" / "server.py"


def _load_fixture():
    spec = importlib.util.spec_from_file_location("laravel_like_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def laravel_like():
    module = _load_fixture()
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, project_id: str, **kwargs):
    started = await core.start_run(project_id, **kwargs)
    await core.wait_run(started["id"], timeout=240)
    return core.run_detail(started["id"])


async def tool(core: LeanQA, name: str, **args) -> str:
    result = await build_mcp(core, "http://panel").call_tool(name, args)
    return result.content[0].text


# --- 1. a page that crashes is an issue, and the run does not pass ---------------------------------------------
async def test_a_page_answering_500_is_a_high_issue_and_fails_the_run(core, laravel_like):
    _module, url = laravel_like
    project = await core.create_project(base_url=url)
    detail = await run(core, project["id"], scenarios=[
        Scenario.from_yaml("name: Explore\nsteps:\n  - crawl: {max_pages: 6, interact: false}\n")])
    crashes = [i for i in detail["issues"] if i["title"].startswith("Page crashes with HTTP 500")]
    assert len(crashes) == 1, [i["title"] for i in detail["issues"]]
    assert crashes[0]["severity"] == "high"
    assert "/checkout" in crashes[0]["url"]
    assert "Undefined variable $cart" in crashes[0]["description"]  # the first lines of the answer
    assert not any(i["title"].startswith("Server error 500") and "/checkout" in i["url"] for i in detail["issues"])
    assert detail["status"] == "failed"


async def test_a_guessed_path_that_crashes_is_still_reported(core, laravel_like, tmp_path):
    _module, url = laravel_like
    project = await core.create_project(base_url=url)
    # A route read from the code, opened as a guess (depth 0: the home page's links are not followed).
    core.db.update("projects", project["id"],
                   {"analysis": {"routes": [{"path": "/checkout", "method": "GET", "framework": "Laravel"}]}})
    detail = await run(core, project["id"], scenarios=[
        Scenario.from_yaml("name: Explore\nsteps:\n  - crawl: {max_pages: 3, depth: 0, interact: false}\n")])
    assert any(i["title"] == "Page crashes with HTTP 500: /checkout" for i in detail["issues"])
    assert "/checkout" not in (detail["summary"].get("untested") or {}).get("paths", [])


# --- 2. Laravel routes: prefixes, groups, resources, domains, and the route list ----------------------------------
def laravel_folder(root: Path) -> Path:
    (root / "routes").mkdir(parents=True)
    (root / "bootstrap").mkdir()
    (root / "artisan").write_text("")
    (root / "composer.json").write_text('{"require": {"laravel/framework": "^11"}}')
    (root / "bootstrap" / "app.php").write_text("""<?php
return Application::configure(basePath: dirname(__DIR__))
    ->withRouting(
        web: __DIR__.'/../routes/web.php',
        then: function () {
            Route::middleware(['web', 'auth'])->prefix('agency')->name('agency.')->group(base_path('routes/agency.php'));
        },
    )->create();
""")
    (root / "routes" / "agency.php").write_text("""<?php
Route::get('/wallet', [WalletController::class, 'index']);
Route::get('/sites', [SiteController::class, 'index']);
Route::resource('invoices', InvoiceController::class)->only(['index', 'show']);
""")
    (root / "routes" / "web.php").write_text("""<?php
Route::get('/', fn () => view('home'));
Route::group(['prefix' => 'shop', 'middleware' => ['auth']], function () {
    Route::get('/checkout', [CheckoutController::class, 'show']);
});
Route::middleware(['auth', 'verified'])->prefix('panel')->as('panel.')->group(function () {
    Route::get('/reports', [ReportController::class, 'index']);
    Route::prefix('billing')->group(function () {
        Route::get('/orders', [OrderController::class, 'index']);
    });
});
Route::domain('{account}.example.com')->group(function () {
    Route::get('/team', [TeamController::class, 'index']);
});
Route::get('/chatomatic', fn () => view('chat'));
""")
    return root


def test_laravel_group_prefixes_are_applied(tmp_path):
    routes = {r["path"]: r for r in analyze_project(laravel_folder(tmp_path), with_outline=False)["routes"]}
    for path in ("/agency/wallet", "/agency/sites", "/agency/invoices", "/agency/invoices/:invoice",
                 "/shop/checkout", "/panel/reports", "/panel/billing/orders", "/chatomatic", "/"):
        assert path in routes, sorted(routes)
    for wrong in ("/wallet", "/sites", "/invoices", "/reports", "/orders", "/checkout", "/team"):
        assert wrong not in routes, wrong
    assert routes["/agency/wallet"].get("auth") and routes["/panel/billing/orders"].get("auth")
    assert not routes["/chatomatic"].get("auth")


ROUTE_LIST = json.dumps([
    {"domain": None, "method": "GET|HEAD", "uri": "agency/wallet", "name": "agency.wallet",
     "action": "App\\Http\\Controllers\\WalletController@index",
     "middleware": ["web", "auth:sanctum", "App\\Http\\Middleware\\EnsureAgency"]},
    {"domain": None, "method": "GET|HEAD", "uri": "chatomatic", "name": None, "action": "Closure",
     "middleware": ["web", "App\\Http\\Middleware\\HandleInertiaRequests"]},
    {"domain": None, "method": "POST", "uri": "chatomatic", "name": None, "action": "Closure",
     "middleware": ["web", "throttle:5,1"]},
    {"domain": None, "method": "GET|HEAD", "uri": "agency/sites/{site}", "name": "agency.sites.show",
     "action": "App\\Http\\Controllers\\SiteController@show", "middleware": ["web", "auth"]},
    {"domain": None, "method": "GET|HEAD", "uri": "_ignition/health-check", "action": "x", "middleware": []},
    {"domain": "{team}.example.com", "method": "GET|HEAD", "uri": "team", "action": "x", "middleware": []},
])


def test_the_route_list_is_read_with_full_uris_and_middleware():
    routes = {(r["method"], r["path"]): r for r in parse("Warning: something\n" + ROUTE_LIST) or []}
    assert ("GET", "/agency/wallet") in routes and ("GET", "/agency/sites/:site") in routes
    assert ("POST", "/chatomatic") in routes and ("GET", "/chatomatic") in routes
    wallet = routes[("GET", "/agency/wallet")]
    assert wallet["auth"] and wallet["verified"] and wallet["controller"] == "WalletController"
    assert not routes[("GET", "/chatomatic")].get("auth")  # Inertia's middleware does not guard a page
    assert not any("ignition" in path or path == "/team" for _m, path in routes)


def test_the_route_list_wins_over_the_files_and_the_files_are_the_fallback(tmp_path):
    root = laravel_folder(tmp_path)
    calls = []

    def runner(argv, cwd, env):
        calls.append(argv)
        return 0, ROUTE_LIST

    assert artisan_routes(root, runner) and calls == [["php", "artisan", "route:list", "--json"]]
    assert artisan_routes(root, lambda argv, cwd, env: (1, "Class not found")) is None


# --- 3. a rate-limited form is never "accepted" ------------------------------------------------------------------
async def _chatomatic(core: LeanQA, url: str) -> dict:
    project = await core.create_project(base_url=url)
    return await run(core, project["id"], scenarios=[
        Scenario.from_yaml("name: Forms\nsteps:\n  - goto: /chatomatic\n  - fuzz_forms: {max_forms: 1}\n")],
        options={"auto_approve": True})


def _form_titles(detail: dict) -> list[str]:
    titles = [i["title"] for i in detail["issues"] if "Send application" in i["title"]]
    # The server refuses an empty agency name (it sends the browser back to the form) or rate-limits the attempt:
    # neither is "accepted".
    assert not any("Agency name" in t or "empty submission" in t for t in titles), titles
    # What the server really accepts is still reported: this fixture takes any email address.
    assert any("accepts an invalid email address" in t for t in titles), titles
    return titles


async def test_a_form_whose_limit_is_announced_is_paced_instead_of_hitting_it(core, laravel_like):
    module, url = laravel_like
    module.SEND_LIMIT_HEADERS = True
    refused = module.LIMITER.refused
    detail = await _chatomatic(core, url)
    _form_titles(detail)
    events = [e for e in core.db.run_events(detail["id"]) if e.get("type") == "log"]
    logs = " ".join(e.get("message", "") for e in events)
    # X-RateLimit-Remaining: 0 was waited out, never answered 429 (on failure: what the run logged, with times)
    assert module.LIMITER.refused == refused, [(round(e["ts"] % 1000, 2), e.get("message", "")[:110]) for e in events]
    assert "limits how often it may be sent" in logs


async def test_a_throttled_form_with_server_validation_is_not_reported_as_accepting(core, laravel_like):
    module, url = laravel_like
    module.SEND_LIMIT_HEADERS = False  # no warning: the limit is only learnt from 429 answers
    module.THROTTLE_WINDOW_S = 8.0  # 2 submissions per 8 seconds: slower than the checks go
    refused = module.LIMITER.refused
    try:
        detail = await _chatomatic(core, url)
    finally:
        module.SEND_LIMIT_HEADERS = True
        module.THROTTLE_WINDOW_S = 3.0
    _form_titles(detail)
    assert module.LIMITER.refused > refused  # the limit was really hit along the way


# --- 8. a required <select> is filled without a model --------------------------------------------------------
async def test_a_required_select_gets_its_first_real_option(core, laravel_like):
    module, url = laravel_like
    before = len(module.ACCEPTED)
    project = await core.create_project(base_url=url)
    detail = await run(core, project["id"], scenarios=[
        Scenario.from_yaml("name: Forms\nsteps:\n  - goto: /inquiry\n  - fuzz_forms: {max_forms: 1}\n")],
        options={"auto_approve": True})
    notices = [n["title"] for n in detail["summary"]["notices"]]
    assert not any("No valid test values" in title for title in notices), notices
    assert any(item.get("product") == "hosting" for item in module.ACCEPTED[before:])


# --- 4. sign-in details: every value given is kept, `extra` may be an object ----------------------------------
async def test_a_signin_answer_keeps_details_the_request_did_not_list(core):
    project = await core.create_project(base_url="http://127.0.0.1:9")
    core.hub.subscribe()  # someone is watching: the request is made
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: X\nsteps:\n  - wait: 1\n")])
    await core.wait_run(started["id"], timeout=60)
    task = asyncio.ensure_future(core.ask_credentials(
        project["id"], started["id"], "http://127.0.0.1:9/login", [{"kind": "password", "label": "Password"}]))
    for _ in range(50):
        if core.signin_requests(started["id"]):
            break
        await asyncio.sleep(0.05)
    request = core.signin_requests(started["id"])[0]
    text = await tool(core, "answer_signin", request_id=request["id"], identifier="owner@example.com",
                      password="secret-pass", extra={"Invitation code": "XYZ123"})
    assert text.startswith("Recorded")
    values = await task
    assert values == {"identifier": "owner@example.com", "password": "secret-pass", "extra": "XYZ123"}


# --- 7. list_issues groups one rule across pages --------------------------------------------------------------
async def test_list_issues_groups_by_rule_and_honours_a_minimum_severity(core):
    project = await core.create_project(base_url="http://127.0.0.1:9")
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: X\nsteps:\n  - wait: 1\n")])
    await core.wait_run(started["id"], timeout=60)
    run_id = started["id"]
    rows = [("medium", "a11y", "Page has no main landmark", "a11y:landmark-one-main", f"/agency/{p}") for p in
            ("wallet", "sites", "orders", "invoices", "reports")]
    rows += [("high", "network", "Page crashes with HTTP 500: /checkout", "", "/checkout")]
    for severity, kind, title, rule, path in rows:
        core.db.insert("issues", {"run_id": run_id, "project_id": project["id"], "severity": severity, "kind": kind,
                                  "title": title, "url": f"http://127.0.0.1:9{path}", "rule": rule,
                                  "fingerprint": f"{rule or title}|{path}", "details": {}})
    grouped = (await tool(core, "list_issues", run_id=run_id)).splitlines()
    flat = (await tool(core, "list_issues", run_id=run_id, group=False)).splitlines()
    assert len(flat) == 6 and len(grouped) == 2
    assert grouped[0].startswith("[high]")  # worst first
    assert "5 pages: /agency/wallet, /agency/sites, /agency/orders…" in grouped[1]
    high = (await tool(core, "list_issues", run_id=run_id, min_severity="high")).splitlines()
    assert high[0].startswith("[high]") and "5 below high not shown" in high[-1] and len(high) == 2


# --- 9. the report says what it counted --------------------------------------------------------------------------
def test_the_ai_line_separates_model_calls_from_cache_and_agent_questions():
    assert _ai_line({"calls": 1, "cached": 0, "agent": 1, "cost_usd": 0}, 0) == "0 model calls (0 tokens, $0.0000), 1 question to you"
    line = _ai_line({"calls": 3, "cached": 1, "agent": 0, "cost_usd": 0.0012}, 420)
    assert line == "2 model calls (420 tokens, $0.0012), 1 answered from cache (0 tokens)"


async def test_a_visual_change_without_an_accepted_look_says_previous_run(core, laravel_like, settings):
    _module, url = laravel_like
    project = await core.create_project(base_url=url)
    scenario = Scenario.from_yaml("name: Look\nsteps:\n  - goto: /\n  - audit: visual\n")
    await run(core, project["id"], scenarios=[scenario])  # the first run only stores the look
    folder = settings.home / "baselines" / project["id"]
    reference = next(folder.glob("*.png"))
    from PIL import Image

    Image.new("RGB", Image.open(reference).size, (255, 0, 0)).save(reference)  # as if the page had changed
    detail = await run(core, project["id"], scenarios=[scenario])
    visual = [i for i in detail["issues"] if i["kind"] == "visual"]
    assert visual and visual[0]["title"].startswith("Page differs from the previous run")
    assert visual[0]["severity"] == "info"
    core.accept_baseline(detail["id"])
    Image.new("RGB", Image.open(reference).size, (255, 0, 0)).save(reference)
    detail = await run(core, project["id"], scenarios=[scenario])
    visual = [i for i in detail["issues"] if i["kind"] == "visual"]
    assert visual and visual[0]["title"].startswith("Page looks different from the last accepted version")


# --- pause, resume and cancel: the agent hears about it once, with where the run was ---------------------------
async def test_a_person_pausing_and_cancelling_is_reported_once_to_the_agent(core, demo_url):
    from leanqa.mcp.server import _needs_input

    project = await core.create_project(base_url=demo_url)
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml("name: Long\nsteps:\n  - crawl: {max_pages: 40, interact: false}\n")])
    events = core.hub.subscribe()
    while (await events.get())["type"] != "page":
        pass
    run_id = started["id"]
    core.pause_run(run_id, by="user:bar")
    assert core.run(run_id)["status"] == "paused"
    assert _needs_input(core, run_id, "paused")  # the next wait returns: the agent is told...
    report = run_report(core, run_id, "http://panel")
    assert "STATE: paused" in report and "PAUSED BY: a person, with the test bar in the page" in report
    assert "do nothing unless the user tells you to" in report
    assert not _needs_input(core, run_id, "paused")  # ...once: later waits hold quietly
    progress = core.progress(run_id)["percent"]
    await asyncio.sleep(1.5)
    assert core.progress(run_id)["percent"] == progress  # nothing moves while paused
    core.resume_run(run_id, by="user:panel")
    assert core.run(run_id)["status"] == "running"
    core.cancel_run(run_id, by="user:bar")
    detail = await core.wait_run(run_id, timeout=60)
    assert detail["status"] == "cancelled"
    assert detail["summary"]["stopped"]["by"] == "user:bar"
    report = run_report(core, run_id, "http://panel")
    assert "CANCELLED BY: a person, with the test bar in the page, at " in report


async def test_closing_the_window_pauses_the_run_until_it_is_resumed(settings, db, demo_url):
    from leanqa.engine.browser import extension_available

    if not extension_available():
        return
    core = LeanQA(settings.model_copy(update={"extension": True, "headless": True}), db)
    core.api_url = "http://127.0.0.1:7878"  # a panel runs: someone can resume the run
    try:
        project = await core.create_project(base_url=demo_url)
        started = await core.start_run(project["id"], scenarios=[
            Scenario.from_yaml("name: Slow\nsteps:\n  - goto: /\n  - wait: 4000\n"),
            Scenario.from_yaml("name: Next\nsteps:\n  - goto: /about\n")])
        run_id = started["id"]
        events = core.hub.subscribe()
        while not ((e := await events.get())["type"] == "step" and e.get("label", "").startswith("goto")):
            pass
        window = core.browser.window(project["id"])
        assert window is not None and window.context is not None
        await window.context.close()  # a person closes the test window
        for _ in range(100):
            if core.run(run_id)["status"] == "paused":
                break
            await asyncio.sleep(0.1)
        detail = core.run_detail(run_id)
        assert detail["status"] == "paused" and detail["paused"]["by"] == "user:window_closed"
        assert "PAUSED BY: a person, who closed the test window" in run_report(core, run_id, "http://panel")
        core.resume_run(run_id, by="user:panel")
        await core.wait_run(run_id, timeout=90)
        detail = core.run_detail(run_id)
        assert detail["status"] in ("passed", "failed")
        names = [r["name"] for r in detail["results"]]
        assert names == ["Slow", "Next"]  # the interrupted scenario ran again, once
        assert {r["status"] for r in detail["results"]} == {"passed"}
        assert core.browser.launches == 2  # the project's window, opened again once
    finally:
        await core.shutdown()
