"""Round-11 fixes, from a run on a WordPress chat plugin whose widget lives in an open shadow root, and a run on a
catering SPA: text checks, waits and failure quotes see open shadow roots, a selector into a closed root says so,
a panel that opens empty is reported, ..."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round11" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round11_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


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


def failed_step(detail: dict) -> dict:
    return next(s for s in detail["results"][0]["steps"] if s["status"] == "failed")


# --- A1. text inside an open shadow root -----------------------------------------------------------------------------
async def test_wait_until_sees_text_inside_an_open_shadow_root(core, site):
    _, base = site
    detail = await run(core, base, """
name: Widget asks the name
steps:
  - goto: /widget
  - wait_until: {text: "What is your full name?", timeout_ms: 2000}
  - expect_text: "What is your full name?"
  - expect_no_text: "Connecting"
""")
    result = detail["results"][0]
    assert result["status"] == "passed", result["error"]


async def test_wait_until_for_absent_widget_text_fails_and_quotes_the_shadow_root(core, site):
    _, base = site
    detail = await run(core, base, """
name: Widget asks the name
steps:
  - goto: /widget-other
  - wait_until: {text: "What is your full name?", timeout_ms: 1500}
""")
    step = failed_step(detail)
    assert "inside div#chat-root (an open shadow root)" in step["error"], step["error"]
    assert "Hello there, pick a topic" in step["error"]
    assert "Skip to content" not in step["error"]  # for screen readers only: not what the page shows
    assert step["cause"] == "app"


async def test_expect_no_text_sees_widget_text(core, site):
    _, base = site
    detail = await run(core, base, """
name: Widget question gone
steps:
  - goto: /widget
  - wait_until: {text: "What is your full name?", timeout_ms: 2000}
  - expect_no_text: "What is your full name?"
""", {**QUIET, "step_timeout_ms": 800})
    assert detail["results"][0]["status"] == "failed"
    assert failed_step(detail)["label"].startswith("expect_no_text")


# --- A2. selectors through a shadow host ------------------------------------------------------------------------------
async def test_a_selector_from_the_host_clicks_into_an_open_shadow_root(core, site):
    _, base = site
    detail = await run(core, base, """
name: Send in the widget
steps:
  - goto: /widget
  - click: {css: "#chat-root .send"}
  - wait_until: {text: "Sent", timeout_ms: 2000}
""")
    result = detail["results"][0]
    assert result["status"] == "passed", result["error"]


async def test_a_selector_into_a_closed_shadow_root_says_it_is_closed(core, site):
    _, base = site
    detail = await run(core, base, """
name: Send in a closed widget
steps:
  - goto: /closed
  - click: {css: "#chat-root .send"}
""", {**QUIET, "step_timeout_ms": 1000})
    step = failed_step(detail)
    assert "closed shadow root" in step["error"], step["error"]
    assert step["cause"] == "scenario"


# --- A3. a panel that opens empty ----------------------------------------------------------------------------------
async def test_a_click_that_opens_an_empty_panel_is_not_a_clean_pass(core, site):
    _, base = site
    detail = await run(core, base, """
name: Mobile open
steps:
  - goto: /panel?fill=3000
  - click: Open chat
""")
    result = detail["results"][0]
    assert result["status"] == "failed"
    step = failed_step(detail)
    assert "stayed empty" in step["error"] and "«Chat»" in step["error"], step["error"]


async def test_a_panel_that_fills_quickly_passes(core, site):
    _, base = site
    detail = await run(core, base, """
name: Mobile open
steps:
  - goto: /panel?fill=200
  - click: Open chat
  - expect_text: Hi! How can I help?
""")
    result = detail["results"][0]
    assert result["status"] == "passed", result["error"]


# --- A6. a JSON-only MCP client ----------------------------------------------------------------------------------------
def test_a_json_only_mcp_client_gets_answers_and_get_is_post_only(settings, db):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as client:
        for accept in ("application/json", "*/*"):
            response = client.post("/mcp", json=body, headers={"accept": accept, "content-type": "application/json"})
            assert response.status_code == 200, (accept, response.text)
            assert response.json()["result"]["tools"]
        stream = client.get("/mcp", headers={"accept": "application/json"})
        assert stream.status_code == 405 and stream.headers["allow"] == "POST", stream.text


# --- A7. project file blocks through update_project_settings --------------------------------------------------------
def test_update_project_settings_takes_the_signin_block_and_names_both_key_sets(settings, db):
    from test_server import tool

    core = LeanQA(settings, db)
    project = core.db.insert("projects", {"name": "wp", "base_url": "http://127.0.0.1:9", "path": "", "settings": {}})
    with TestClient(create_app(core=core), base_url="http://localhost") as client:
        saved = tool(client, "update_project_settings", project_id=project["id"], changes={
            "signin": {"preset": "wordpress", "roles": {"admin": {"identifier_env": "WP_USER",
                                                                  "password_env": "WP_PASSWORD"}}}})
        assert saved.startswith("Saved for this project: signin="), saved
        stored = core.project(project["id"])["settings"]["project_file"]
        assert stored["signin"]["preset"] == "wordpress"
        wrong = tool(client, "update_project_settings", project_id=project["id"], changes={"sign_in": {}})
        assert "Project settings:" in wrong and "Project file blocks" in wrong and "signin" in wrong
        secret = tool(client, "update_project_settings", project_id=project["id"], changes={
            "signin": {"roles": {"admin": {"identifier": "admin", "password": "x"}}}})
        assert not secret.startswith("Saved"), secret


async def test_declared_form_submit_on_localhost_does_not_stop_a_run_on_127(core, demo_url):
    project = await core.create_project(base_url=demo_url)  # served on 127.0.0.1
    core.update_project(project["id"], {"settings": {"auto_audit": False, "project_file": {
        "forms": {"submit": True, "hosts": ["localhost"]}, "signin": {"on_missing": "skip"}}}})
    scenario = [Scenario.from_yaml("name: Forms\nsteps:\n  - goto: /contact\n  - fuzz_forms: {max_forms: 1}\n")]
    run = await core.start_run(project["id"], scenarios=scenario,
                               options={"agent": True, "settings": {"network": {"block_external": False}}})
    detail = core.run_detail((await core.wait_run(run["id"], timeout=120))["id"])
    assert not core.db.query("SELECT kind FROM permissions WHERE run_id = ?", [run["id"]])
    assert any(i["kind"] == "form" for i in detail["issues"])  # it did submit


# --- A9. the app's other host ----------------------------------------------------------------------------------------
async def test_actions_shown_on_one_host_only_are_reported(core, site):
    _, base = site
    port = base.rsplit(":", 1)[1]
    detail = await run(core, base, "name: Menu\nsteps:\n  - goto: /menu\n  - expect_text: Start chat\n",
                       options={"settings": {"unattended": True, "also_hosts": [f"http://localhost:{port}"]}})
    assert detail["results"][0]["host"] == f"127.0.0.1:{port}"
    differ = [i for i in detail["issues"] if i["kind"] == "host-difference"]
    assert len(differ) == 1, [i["title"] for i in detail["issues"]]
    assert differ[0]["details"]["only_other"] == ["Upgrade to Pro"] and differ[0]["severity"] == "medium"


async def test_a_declared_host_that_does_not_answer_fails_the_run(core, site):
    _, base = site
    detail = await run(core, base, "name: Menu\nsteps:\n  - goto: /menu\n  - expect_text: Start chat\n",
                       options={"settings": {"unattended": True, "also_hosts": ["http://127.0.0.1:9"]}})
    down = [i for i in detail["issues"] if i["kind"] == "host-difference"]
    assert down and down[0]["severity"] == "high" and detail["status"] == "failed"


# --- A10. a pass that checked nothing --------------------------------------------------------------------------------
async def test_a_scenario_with_no_check_after_its_last_click_is_incomplete(core, site):
    _, base = site
    detail = await run(core, base, "name: Shop search\nsteps:\n  - goto: /widget\n  - click: {css: \"#chat-root .send\"}\n")
    result = detail["results"][0]
    assert result["status"] == "incomplete" and "no check after step 2" in result["error"], result
    # Changed in round 14 (user report, 2026-12-20): a run whose own scenario is incomplete is not "passed".
    assert detail["summary"]["scenarios"]["incomplete"] == 1 and detail["status"] == "incomplete"
    from leanqa.mcp.server import run_report

    assert "1 incomplete (no check after their last action: Shop search)" in run_report(core, detail["id"], "")


async def test_the_result_lists_the_checks_that_ran(core, site):
    _, base = site
    detail = await run(core, base, """
name: Send
steps:
  - goto: /widget
  - click: {css: "#chat-root .send"}
  - wait_until: {text: Sent, timeout_ms: 2000}
""")
    result = detail["results"][0]
    assert result["status"] == "passed" and len(result["checks"]) == 1 and "wait_until" in result["checks"][0]


# --- B1. a crawl after a client-side redirect ------------------------------------------------------------------------
ORDERS = "name: Orders\nsteps:\n  - goto: /app/orders\n  - crawl: {interact: true, max_pages: 1, stay_under: here}\n"


async def test_a_crawl_after_an_spa_redirect_audits_the_page_it_landed_on(core, site):
    _, base = site
    detail = await run(core, base, ORDERS, options={"scope": {"paths": ["/app/orders"]}})
    steps = detail["results"][0]["steps"]
    assert steps[0]["note"].endswith("the app moved to /app/main?dash_tab=list"), steps[0]
    assert steps[1]["status"] == "passed", steps[1]
    assert "visited 1 pages" in steps[1]["note"]


async def test_a_start_page_outside_the_paths_says_why_and_names_the_redirect(core, site):
    _, base = site
    detail = await run(core, base, ORDERS.replace("stay_under: here", "stay_under: /app/orders"))
    error = failed_step(detail)["error"]
    assert "is outside stay_under (/app/orders) (the app redirected there from /app/orders)" in error, error


async def test_wait_until_settled_waits_for_the_route(core, site):
    _, base = site
    detail = await run(core, base, """
name: Settled
steps:
  - goto: {path: /app/orders, expect_status: 200}
  - wait_until: {settled: true, timeout_ms: 3000}
  - expect_url: /app/main
""")
    result = detail["results"][0]
    assert result["status"] == "passed", result["error"]


# --- B2. some elements of an issue fixed between runs ----------------------------------------------------------------
async def test_the_next_run_says_which_elements_were_fixed_and_which_remain(core, site):
    module, base = site
    from leanqa.mcp.server import issue_text, run_report

    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    text = "name: Log\nsteps:\n  - goto: /event-log\n  - audit: a11y\n"
    runs = []
    for fixed, paths in ((False, ["/event-log"]), (True, ["/event-log", "/menu"])):  # the second tests more paths
        module.STATE["contrast_fixed"] = fixed
        started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)],
                                       options={"scope": {"paths": paths}})
        await core.wait_run(started["id"], timeout=120)
        runs.append(core.run_detail(started["id"]))
    module.STATE["contrast_fixed"] = False
    first, second = ([i for i in r["issues"] if i["rule"] == "a11y:color-contrast"] for r in runs)
    assert first[0]["ref"] == second[0]["ref"]
    assert first[0]["details"]["element_count"] == 3 and second[0]["details"]["element_count"] == 1
    # the footer note is the shared layout's: its own issue, not part of this page's
    assert any(i["rule"] == "a11y:color-contrast:layout" for i in runs[1]["issues"])
    compare = core.compare(runs[1]["id"])
    assert second[0]["ref"] not in {i["ref"] for i in compare["new"]}  # seen before: not new
    change = compare["changed"][0]
    assert sorted(change["fixed_elements"]) == ["#from", "#to"] and len(change["remaining"]) == 1
    report = run_report(core, runs[1]["id"], "")
    assert f"Partly fixed: #{second[0]['ref']}" in report and "2 elements fixed, 1 remain" in report, report
    assert "2 element(s) fixed, 1 remain" in issue_text(core, core.issue(second[0]["id"]), "")


# --- B3. a drawer a click opened, and the shared footer ---------------------------------------------------------------
async def test_a_drawer_finding_names_its_click_and_the_footer_is_one_site_issue(core, site):
    _, base = site
    from leanqa.mcp.server import run_report

    detail = await run(core, base, """
name: Voice
steps:
  - goto: /drawer
  - crawl: {interact: true, max_pages: 2, depth: 1, use_routes: false}
""", {"auto_audit": True, "step_timeout_ms": 2500})
    drawer = [i for i in detail["issues"] if i["title"].startswith("A dialog is not marked as a dialog")]
    assert drawer, [i["title"] for i in detail["issues"]]
    assert drawer[0]["details"].get("layout") == "navigation"
    assert "Toggle sidebar" in drawer[0]["details"]["after_click"] or "Menu" in drawer[0]["details"]["after_click"]
    assert "Seen after LeanQA clicked" in drawer[0]["description"]
    footer = [i for i in detail["issues"] if i["rule"] == "a11y:color-contrast:layout"]
    assert len(footer) == 1 and footer[0]["details"]["layout"] == "footer", [i["title"] for i in detail["issues"]]
    assert not [i for i in detail["issues"] if i["rule"] == "a11y:color-contrast"]  # nothing left per page
    assert "Shared layout" in run_report(core, detail["id"], "")


# --- B4. server speed on a development server -------------------------------------------------------------------------
async def test_server_timings_on_php_s_are_info_and_elsewhere_stay_medium(core, site):
    _, base = site
    detail = await run(core, base, "name: Slow\nsteps:\n  - goto: /slow-php\n  - goto: /slow-nginx\n",
                       {"auto_audit": True, "step_timeout_ms": 4000})
    slow = {i["url"].rsplit("/", 1)[1]: i for i in detail["issues"] if i["title"] == "Slow server response"}
    assert slow["slow-php"]["severity"] == "info" and "php -S" in slow["slow-php"]["details"]["dev_server"]
    assert "development server" in slow["slow-php"]["description"]
    assert slow["slow-nginx"]["severity"] == "medium", slow["slow-nginx"]
    assert any(n["code"] == "dev-server" for n in detail["summary"]["notices"])


# --- B5. a missing storage link ---------------------------------------------------------------------------------------
async def test_storage_files_failing_everywhere_are_one_environment_hint(core, site):
    _, base = site
    detail = await run(core, base, "name: Team\nsteps:\n  - goto: /team\n  - goto: /team-2\n  - goto: /one-missing\n",
                       {"auto_audit": True, "step_timeout_ms": 2500})
    hints = [i for i in detail["issues"] if i["kind"] == "environment"]
    assert len(hints) == 1 and "storage link missing?" in hints[0]["title"], [i["title"] for i in detail["issues"]]
    assert hints[0]["severity"] == "low" and len(hints[0]["details"]["assets"]) == 3
    images = [i for i in detail["issues"] if i["kind"] == "image"]
    assert images and all("/uploads/old-logo.png" in (i["details"].get("resource") or i["details"].get("src") or "")
                          for i in images), [i["title"] for i in images]  # one missing upload stays a broken image


def test_a_text_the_browser_shows_but_leanqa_missed_is_a_leanqa_problem():
    from leanqa.engine.runner import StepFailed, ToolMissed, failure_cause
    from leanqa.scenarios.model import Step

    step = Step.parse({"wait_until": {"text": "Hi"}})
    assert failure_cause(ToolMissed("missed"), step, "missed") == "tool"
    assert failure_cause(StepFailed("waited"), step, "waited") == "app"
