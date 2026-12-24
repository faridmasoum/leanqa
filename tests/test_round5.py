"""Round-5 fixes, from a full feature sweep of a Laravel + Vue app. One test per reported defect: each fixture page
holds the false positive and a real defect of the same kind, so the check is shown to stay quiet about the first and
still find the second."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leanqa.core import LeanQA
from leanqa.engine.checks.api import _secret_fields
from leanqa.mcp.server import run_report
from leanqa.projectfile import REFERENCE
from leanqa.reports import html_report
from leanqa.scenarios.model import Scenario
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round5" / "server.py"
ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round5_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", module
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, text: str | list[str], settings: dict | None = None, *,
              path: str = "", secrets: dict | None = None) -> dict:
    project = await core.create_project(base_url=base, path=path, with_outline=False)
    if settings:
        core.update_project(project["id"], {"settings": settings})
    texts = [text] if isinstance(text, str) else text
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts],
                                   options={"auto_approve": True}, secrets=secrets)
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


def titles(detail: dict, kind: str = "") -> list[str]:
    return [i["title"] for i in detail["issues"] if not kind or i["kind"] == kind]


def events(core: LeanQA, run_id: str) -> list[dict]:
    return [json.loads(r["data"]) for r in core.db.query("SELECT data FROM events WHERE run_id = ?", [run_id])]


CLICK = "  - crawl: {max_pages: 1, depth: 0, use_routes: false, interact: true, audits: []}\n"


# --- 1. hidden image ---------------------------------------------------------------------------------------------
async def test_an_empty_image_in_a_closed_modal_is_not_broken(core, site):
    base, _ = site
    detail = await run(core, base, "name: Gallery\nsteps:\n  - goto: /hidden-image\n  - audit: images\n",
                       {"auto_audit": False})
    broken = [t for t in titles(detail) if t.startswith("Broken image")]
    assert len(broken) == 1 and "missing-photo.png" in broken[0], broken  # the visible one, still found
    assert not any("hidden-image" in t for t in broken), broken  # src="" resolves to the page: never reported


# --- 2. skip link, and 4. a modal opened on purpose --------------------------------------------------------------
async def test_a_skip_link_is_not_covered_but_a_button_under_a_layer_is(core, site):
    base, _ = site
    detail = await run(core, base, "name: Orders\nsteps:\n  - goto: /skip-link\n" + CLICK, {"auto_audit": False})
    covered = [t for t in titles(detail, "interaction") if "something covers it" in t]
    assert not any("Skip to content" in t for t in covered), covered
    assert any("Refresh orders" in t for t in covered), titles(detail)


async def test_a_modal_opened_on_purpose_hides_the_page_without_issues(core, site):
    base, _ = site
    detail = await run(core, base, "name: Planner\nsteps:\n  - goto: /open-modal\n" + CLICK, {"auto_audit": False})
    assert not any("something covers it" in t for t in titles(detail)), titles(detail)
    notices = detail["summary"]["notices"]
    assert any(n["code"].startswith(("modal-open", "overlay")) for n in notices), notices
    clicked = [e.get("control") for e in events(core, detail["id"]) if e.get("type") == "action"]
    assert not {"Add dish", "Print menu", "Share menu"} & set(clicked), clicked  # the page behind was left alone


# --- 3. inert, collapsed sidebar ---------------------------------------------------------------------------------
async def test_a_control_in_a_collapsed_inert_sidebar_is_not_stuck(site):
    from playwright.async_api import async_playwright

    from leanqa.engine import js

    base, _ = site
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.add_init_script(js.HELPERS)
        await page.goto(base + "/sidebar")
        gates = await page.evaluate(js.GATES, None)
        labels = [g["label"] for g in gates]
        assert "Continue" in labels and "Close sidebar" not in labels, labels
        # the same element is neither offered for clicking nor seen as rendered
        actions = [a["label"] for a in await page.evaluate(js.ACTIONS, {"withSubmit": True})]
        assert "Close sidebar" not in actions, actions
        assert await page.evaluate("() => window.__leanqa.clipped(document.querySelector('aside button'))")
        await browser.close()


# --- 5. loading screen -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("forever", [False, True])
async def test_a_loading_screen_is_not_a_dialog_that_cannot_be_closed(core, site, forever):
    base, module = site
    module.STATE["loader_forever"] = forever
    try:
        detail = await run(core, base, "name: Dashboard\nsteps:\n  - goto: /loading\n" + CLICK, {"auto_audit": False})
    finally:
        module.STATE["loader_forever"] = False
    assert not any("cannot be closed" in t for t in titles(detail)), titles(detail)
    stuck = [n for n in detail["summary"]["notices"] if n["code"].startswith("loading-stuck")]
    assert bool(stuck) == forever, detail["summary"]["notices"]


# --- 6. a request that changes nothing visible -------------------------------------------------------------------
async def test_a_refetch_of_the_same_data_is_a_request_not_a_dead_button(core, site):
    base, module = site
    module.STATE["today"] = 0
    detail = await run(core, base, "name: Packer\nsteps:\n  - goto: /today\n" + CLICK, {"auto_audit": False})
    dead = [t for t in titles(detail, "interaction") if "does nothing when clicked" in t]
    assert any("Dead" in t for t in dead) and not any("Today" in t for t in dead), dead
    assert module.STATE["today"] >= 1
    actions = {e["control"]: e for e in events(core, detail["id"]) if e.get("type") == "action"}
    assert actions["Today"]["result"] == "refetched", actions.get("Today")
    assert "GET /api/packer?date=2026-12-15" in actions["Today"]["note"], actions["Today"]


# --- 7. secrets and debug controls -------------------------------------------------------------------------------
@pytest.mark.parametrize("data", [
    {"fields": [{"name": "password", "type": "password", "description": "Your account password"}]},
    {"properties": {"password": {"type": "string", "description": "The password used to sign in"}}},
    {"form": {"password": "Your password"}},
    {"password": "Password"},
    {"settings": {"password": "string", "secret_key": "hidden"}},
    {"user": {"password": "********"}},
])
def test_words_about_passwords_are_not_secrets(data):
    assert not _secret_fields(data), data


@pytest.mark.parametrize("data, key", [
    ({"user": {"password_hash": "$2y$10$abcdefghijklmnopqrstuv"}}, "password_hash"),
    ({"password": "hunter22"}, "password"),
    # put together here so that no key-shaped or token-shaped text stands in the repository
    ({"client_secret": "".join(["a8f5f167", "f44f4964", "e6c998de", "e827110c"])}, "client_secret"),
    ({"remember_token": ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTYifQ", "c2lnbmF0dXJlLXZhbHVl"])},
     "remember_token"),
])
def test_real_secret_values_are_still_found(data, key):
    assert _secret_fields(data) == {key}


async def test_dish_names_and_emails_are_not_debug_controls(core, site):
    base, _ = site
    detail = await run(core, base, "name: Menu\nsteps:\n  - goto: /menu\n  - audit: security\n", {"auto_audit": False})
    debug = [i for i in detail["issues"] if "debug control" in i["title"]]
    assert len(debug) == 1, titles(detail)
    found = debug[0]["details"]["controls"]
    assert "[DEV] Skip login" in found and "Laravel Debugbar" in found, found
    assert not any(word in " ".join(found) for word in ("Dev's Special", "QA Burger", "Debug Fries", "@")), found


# --- 8, 9, 11. roles: who signed in, redirects that are expected, a run that cannot pass on skipped steps ----------
ROLES_FILE = """
version: 1
unattended: true
forms: {submit: false}
signin:
  logout_url: /logout
  roles:
    admin: {identifier_env: R5_ADMIN, password_env: R5_ADMIN_PASSWORD, login_url: /login}
    sales: {identifier_env: R5_SALES, password_env: R5_SALES_PASSWORD, login_url: /login}
audits: {api_access: false, links: false}
"""
SECRETS = {"R5_ADMIN": "admin@example.com", "R5_ADMIN_PASSWORD": "admin-pass-1",
           "R5_SALES": "sales@example.com", "R5_SALES_PASSWORD": "sales-pass-1"}
ADMIN_CRAWL = ("  - crawl: {start: [/admin/a, /admin/b, /admin/c, /admin/d, /admin/e], max_pages: 6, depth: 0, "
               "use_routes: false, interact: false, audits: []}\n")


def roles_project(tmp_path: Path) -> str:
    folder = tmp_path / "kitchen"
    folder.mkdir()
    (folder / "leanqa.yml").write_text(ROLES_FILE, encoding="utf-8")
    return str(folder)


async def test_each_role_is_signed_in_as_itself_and_redirects_it_may_not_see_are_notes(core, site, tmp_path):
    base, module = site
    module.REQUESTS.clear()
    scenarios = [f"name: Admin pages as {role}\nrole: {role}\nsteps:\n  - goto: /dashboard\n" + ADMIN_CRAWL
                 for role in ("admin", "sales")]
    detail = await run(core, base, scenarios, path=roles_project(tmp_path), secrets=SECRETS)
    summary = detail["summary"]
    identities = summary["identities"]
    assert identities["admin"]["status"] == "confirmed" and identities["sales"]["status"] == "confirmed", identities
    assert identities["sales"]["shown"] == "s***@example.com"
    assert "GET /logout" in module.REQUESTS  # the app's own session was ended between the roles
    assert detail["status"] == "passed", (detail["status"], summary.get("verdicts"))
    same = [n for n in summary["notices"] if n["code"].startswith("same-landing")]
    assert same and all(n["level"] == "info" and "sales" in n["title"] for n in same), same
    report = run_report(core, detail["id"], "http://panel")
    assert "Role sales: signed in as s***@example.com" in report
    assert not any(line.startswith("Note:") and "same page" in line for line in report.splitlines()), report


async def test_a_role_signed_in_as_another_user_fails_the_run(core, site, tmp_path):
    base, module = site
    module.STATE["login_as_admin"] = True
    try:
        scenarios = [f"name: Dashboard as {role}\nrole: {role}\nsteps:\n  - goto: /dashboard\n  - goto: /contact\n"
                     for role in ("admin", "sales")]
        detail = await run(core, base, scenarios, path=roles_project(tmp_path), secrets=SECRETS)
    finally:
        module.STATE["login_as_admin"] = False
    summary = detail["summary"]
    assert summary["identities"]["sales"]["status"] == "mismatch", summary["identities"]
    assert "signed in as “admin”" in summary["identities"]["sales"]["problem"]
    assert detail["status"] == "failed" and summary["verdicts"]["roles"] == "failed", summary["verdicts"]
    results = {r["name"]: r for r in detail["results"]}
    sales = results["Dashboard as sales"]
    assert sales["status"] == "skipped"
    assert [s["status"] for s in sales["steps"]] == ["not_reached", "not_reached"], sales["steps"]
    assert summary["not_reached"]["Dashboard as sales"] == ["goto /dashboard", "goto /contact"]
    report = run_report(core, detail["id"], "http://panel")
    assert "WRONG ACCOUNT" in report and "Not reached: 2 steps" in report, report


async def test_steps_after_a_failed_step_are_recorded_as_not_reached(core, site):
    base, _ = site
    detail = await run(core, base, "name: Broken\nsteps:\n  - goto: /\n  - expect_text: Nowhere to be found\n"
                                   "  - goto: /menu\n  - goto: /today\n", {"auto_audit": False, "step_timeout_ms": 1500})
    steps = detail["results"][0]["steps"]
    assert [s["status"] for s in steps] == ["passed", "failed", "not_reached", "not_reached"], steps
    assert detail["summary"]["not_reached"] == {"Broken": ["goto /menu", "goto /today"]}


# --- 10. writes: listed, and settings / identifiers are never submitted ------------------------------------------
async def test_forms_that_edit_settings_are_protected_and_every_write_is_listed(core, site, tmp_path):
    base, module = site
    module.STATE.update(slug="leanqa-kitchen", contact=0)
    folder = tmp_path / "forms"
    folder.mkdir()
    (folder / "leanqa.yml").write_text(ROLES_FILE.replace("forms: {submit: false}", "forms: {submit: true}"),
                                       encoding="utf-8")
    scenario = ("name: Forms as admin\nrole: admin\nsteps:\n  - goto: /dashboard\n"
                "  - crawl: {start: [/contact, /settings], max_pages: 3, depth: 0, use_routes: false, interact: false, "
                "audits: []}\n  - fuzz_forms: {}\n")
    detail = await run(core, base, scenario, path=str(folder), secrets=SECRETS)
    assert module.STATE["slug"] == "leanqa-kitchen"  # the shop's address was never changed
    assert "POST /settings" not in module.REQUESTS
    assert module.STATE["contact"] >= 1  # other forms are still tested
    writes = detail["summary"]["writes"]
    paths = {(w["method"], w["path"]) for w in writes["grouped"]}
    assert ("POST", "/contact") in paths and ("POST", "/login") in paths, writes
    assert all(w["role"] == "admin" for w in writes["items"] if w["path"] == "/contact"), writes["items"]
    untested = json.dumps(detail["summary"]["coverage"])
    assert "forms.protect" in untested or any("forms.protect" in e.get("message", "")
                                              for e in events(core, detail["id"]))
    page = html_report(core, detail)
    assert "Writes this run made" in page and "/contact" in page


# --- 12. the issue API -------------------------------------------------------------------------------------------
async def test_a_runs_issues_as_json(core, site, settings, db):
    base, _ = site
    detail = await run(core, base, "name: Gallery\nsteps:\n  - goto: /hidden-image\n  - audit: images\n",
                       {"auto_audit": False})
    client = TestClient(create_app(core=core), base_url="http://localhost")
    answer = client.get(f"/api/runs/{detail['id']}/issues")
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert data["count"] == len(data["issues"]) >= 1
    image = next(i for i in data["issues"] if i["kind"] == "image")
    assert set(image) >= {"id", "severity", "rule", "url", "evidence"}
    assert image["id"].startswith("#") and isinstance(image.get("selector", ""), str)
    # a field with nothing to say (signed out: no role) is left out, never sent empty
    assert "role" not in image and not any(v in ("", None, [], {}) for v in image.values()), image
    assert "missing-photo.png" in image["evidence"]["description"] + json.dumps(image["evidence"])
    assert client.get(f"/api/runs/{detail['id']}/issues?min_severity=critical").json()["count"] == 0
    assert client.get("/api/runs/nope/issues").status_code == 404
    assert client.get(f"/api/runs/{detail['id']}/issues?min_severity=worst").status_code == 400


def test_the_issue_api_is_documented_for_agents():
    agents = (ROOT / "docs" / "agents.md").read_text()
    assert "format='json'" in agents and "/api/runs/{run_id}/issues" in agents
    assert "/api/runs/{id}/issues" in (ROOT / "docs" / "api.md").read_text()
    assert "/api/runs/{run_id}/issues" in (ROOT / "docs" / "protocol.md").read_text()


# --- 13. a report never repeats a section ------------------------------------------------------------------------
async def test_reports_do_not_repeat_a_section(core, site):
    base, _ = site
    detail = await run(core, base, "name: Pages\nsteps:\n  - goto: /\n  - goto: /menu\n  - audit: security\n",
                       {"auto_audit": False})
    headings = re.findall(r"<h2>([^<]+)</h2>", html_report(core, detail))
    assert len(headings) == len(set(headings)), headings
    labels = [line.split(":")[0] for line in run_report(core, detail["id"], "http://panel").splitlines()
              if re.match(r"^[A-Z][A-Za-z ]+:", line) and not line.startswith(("- ", "Note:", "Info:", "Role "))]
    assert len(labels) == len(set(labels)), labels


# --- 14. the docs no longer call a real defect "expected" --------------------------------------------------------
def test_the_expected_answers_example_is_neutral():
    for text in (REFERENCE, (ROOT / "docs" / "project-file.md").read_text()):
        assert "pending-company-selection" not in text
        assert "/api/cart" in text


# --- 15. the build under test ------------------------------------------------------------------------------------
async def test_each_run_records_the_build_it_tested(core, site, tmp_path):
    base, _ = site
    folder = tmp_path / "versioned"
    folder.mkdir()
    (folder / "leanqa.yml").write_text("version: 1\nunattended: true\napp: {version_url: /api/version}\n",
                                       encoding="utf-8")
    first = await run(core, base, "name: Home\nsteps:\n  - goto: /\n", {"auto_audit": False}, path=str(folder))
    build = first["build"]
    assert build["version"] == "1.2.3" and build["source"] == "version_url", build
    assert first["summary"]["build"]["label"].startswith("1.2.3")
    assert "Build: 1.2.3" in run_report(core, first["id"], "http://panel")
    assert "build 1.2.3" in html_report(core, first)
    project_id = first["project_id"]
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=120)
    second = core.run_detail(started["id"])
    assert second["build"]["same_as_previous"] is True
    assert "(same build as the previous run)" in run_report(core, second["id"], "http://panel")


# --- after round 5: a click that times out names what covers its target --------------------------------------------
async def test_a_blocked_click_names_the_element_and_dialog_over_it(core, site):
    from leanqa.mcp.server import build_mcp

    base, _ = site
    detail = await run(core, base, "name: New order\nsteps:\n  - goto: /covered\n"
                                   "  - click: {role: button, name: New order}\n",
                       {"auto_audit": False, "close_dialogs": False, "step_timeout_ms": 2500})
    step = detail["results"][0]["steps"][1]
    assert step["status"] == "failed"
    assert "covered by <div" in step["error"] and "“Choose a company”" in step["error"], step["error"]
    issue = next(i for i in detail["issues"] if i["kind"] == "assertion")
    assert "intercepts pointer events" in issue["details"]["call_log"], issue["details"]
    text = str(await build_mcp(core).call_tool("get_issue", {"issue_id": issue["id"]}))
    assert "Browser call log" in text and "intercepts pointer events" in text
    listed = core.run_issues(detail["id"])["issues"]
    assert any(i["evidence"].get("call_log") for i in listed)


# --- after round 5: test ids in data-test / data-cy, or the attribute the project names --------------------------
async def test_test_ids_are_found_in_data_test_and_data_cy(core, site):
    base, _ = site
    detail = await run(core, base, "name: Test ids\nsteps:\n  - goto: /test-ids\n  - click: {testid: save-menu}\n"
                                   "  - expect_text: Saved\n  - click: {testid: clear-menu}\n"
                                   "  - expect_text: Cleared\n", {"auto_audit": False})
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]


def test_testid_attribute_goes_first_and_is_a_setting():
    from leanqa import project_settings
    from leanqa.engine.locator import testid_attributes
    from leanqa.projectfile import ProjectFile

    assert testid_attributes("data-hook")[0] == "data-hook"
    assert testid_attributes("")[:3] == ["data-testid", "data-test", "data-cy"]
    assert project_settings.clean({"testid_attribute": "data-test"}) == {"testid_attribute": "data-test"}
    assert ProjectFile.model_validate({"testid_attribute": "data-test"}).testid_attribute == "data-test"
    assert "testid_attribute" in REFERENCE


async def test_a_missing_test_id_says_where_it_was_looked_for(core, site):
    base, _ = site
    detail = await run(core, base, "name: Missing\nsteps:\n  - goto: /test-ids\n  - expect_visible: {testid: nope}\n",
                       {"auto_audit": False, "step_timeout_ms": 1000})
    error = detail["results"][0]["steps"][1]["error"]
    assert "data-test, data-cy" in error and "testid_attribute" in error, error


# --- after round 5: checks "scenarios" / "none" / [] runs only the given scenarios, without audits -------------------
@pytest.mark.parametrize("checks", ["scenarios", "none", ["scenarios"], "Scenarios"])
def test_scenarios_only_is_a_known_choice(checks):
    from leanqa.scenarios.scope import NONE, clean_checks, describe, scenarios_only

    assert clean_checks(checks) == [NONE]
    assert scenarios_only(clean_checks(checks))
    assert "only the given scenarios" in describe({"checks": [NONE]})


def test_an_explicit_empty_checks_list_means_scenarios_only():
    from leanqa.mcp.server import _scope
    from leanqa.scenarios.scope import NONE, ScopeError, clean_checks

    assert _scope(None, [], "", False)["checks"] == [NONE]
    assert _scope(None, None, "", False) is None  # not given: everything, as before
    with pytest.raises(ScopeError, match="scenarios"):
        clean_checks(["bogus"])


async def test_a_scenarios_only_run_runs_no_audit(core, site):
    base, _ = site
    project = await core.create_project(base_url=base, with_outline=False)
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Menu\nsteps:\n  - goto: /menu\n  - goto: /hidden-image\n")],
        options={"auto_approve": True, "scope": {"checks": "scenarios"}})
    await core.wait_run(started["id"], timeout=120)
    detail = core.run_detail(started["id"])
    assert detail["results"][0]["status"] == "passed"
    kinds = {i["kind"] for i in detail["issues"]}
    assert not kinds & {"a11y", "seo", "images", "layout", "debug", "perf", "security"}, kinds
    report = run_report(core, detail["id"], "http://panel")
    assert "checks: none (only the given scenarios" in report
    # Checks nobody asked for are not "missing": the scope is complete, not incomplete (round 6).
    assert "SCOPE INCOMPLETE" not in report, report
    assert "no checks were requested" in report, report
    assert detail["summary"]["coverage"]["gaps"] == 0, detail["summary"]["coverage"]
