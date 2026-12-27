"""Round 24: what counts as tested and whose issue it is. A requested page that only showed the sign-in page is not
tested; a scenario's own failure is not an audit finding; a slow REST route of another plugin is the site's, not the
plugin's under test. Each has a look-alike that must stay as before."""

from __future__ import annotations

import importlib.util
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from leanqa.core import LeanQA
from leanqa.mcp.server import run_report
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round24" / "scope_server.py"
PLUGIN = Path(__file__).parent / "fixtures" / "wp_like" / "chatomatic"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round24_scope_server", FIXTURE)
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


async def plugin_project(core: LeanQA, base: str, folder: Path) -> dict:
    """A project whose folder is the plugin (REST namespace chatomatic/v1), tested on a site that runs elsewhere."""
    shutil.copytree(PLUGIN, folder)
    project = await core.create_project(path=str(folder), base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    return project


async def run_in(core: LeanQA, project: dict, text: str, **options: Any) -> dict:
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


def network_audit(path: str) -> str:
    return (f"name: Audit\nsteps:\n  - goto: {path}\n  - wait_for: {{css: 'body[data-ready]'}}\n"
            "  - audit: [network]\n")


def slow(detail: dict) -> list[dict[str, Any]]:
    return [i for i in detail["issues"] if i["kind"] == "network" and i["details"].get("rule") == "slow-requests"]


def log_lines(core: LeanQA, detail: dict) -> list[str]:
    return [e.get("message", "") for e in core.db.run_events(detail["id"])]


# --- 9. a slow REST route of another plugin ------------------------------------------------------------------------
async def test_a_slow_rest_route_of_another_plugin_is_the_sites_issue_not_the_plugins(core, site, tmp_path):
    project = await plugin_project(core, site[1], tmp_path / "chatomatic")
    detail = await run_in(core, project, network_audit("/theirs"))
    (issue,) = slow(detail)
    assert issue["details"]["origin"] == "site" and issue["details"]["rest_namespaces"] == ["wc/store"]
    assert "other plugins (wc/store)" in issue["description"]
    assert [r["path"] for r in issue["details"]["requests"]] == ["/wp-json/wc/store/v1/cart"]
    assert detail["summary"]["issues"]["by_kind"].get("network") is None  # not among the project's own issues
    assert any("REST routes of other plugins (wc/store)" in line for line in log_lines(core, detail))


async def test_a_slow_rest_route_of_the_plugin_itself_is_still_its_own_issue(core, site, tmp_path):
    project = await plugin_project(core, site[1], tmp_path / "chatomatic")
    detail = await run_in(core, project, network_audit("/ours"))
    (issue,) = slow(detail)
    assert issue["details"]["origin"] == "own" and "rest_namespaces" not in issue["details"]
    assert [r["path"] for r in issue["details"]["requests"]] == ["/wp-json/chatomatic/v1/session"]


async def test_a_page_with_both_files_two_findings_one_for_each_owner(core, site, tmp_path):
    project = await plugin_project(core, site[1], tmp_path / "chatomatic")
    found = {i["details"]["origin"]: i for i in slow(await run_in(core, project, network_audit("/both")))}
    assert sorted(found) == ["own", "site"]
    assert found["own"]["details"]["total"] == 1 and found["site"]["details"]["total"] == 1


async def test_without_a_plugin_project_every_same_origin_route_is_the_apps_own(core, site):
    # look-alike: an address-only project has no code that says which REST namespaces are its own
    project = await core.create_project(base_url=site[1], with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    (issue,) = slow(await run_in(core, project, network_audit("/theirs")))
    assert issue["details"]["origin"] == "own"


# --- 5. a scenario's own failure is not an audit finding -----------------------------------------------------------
FAILING = "name: Order\nsteps:\n  - goto: /\n  - expect_text: This text is nowhere on the page\n"


async def test_a_failed_scenario_alone_reads_scenarios_failed_and_audit_passed(core, site):
    project = await core.create_project(base_url=site[1], with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    detail = await run_in(core, project, FAILING)
    assert detail["status"] == "failed"
    high = [i for i in detail["issues"] if i["severity"] == "high"]
    assert [i["kind"] for i in high] == ["assertion"]  # the failure is still filed, high, as the project's own
    verdicts = detail["summary"]["verdicts"]
    assert verdicts["scenarios"] == "failed" and verdicts["audit"] == "passed" and verdicts["blocking"] == 0
    head = run_report(core, detail["id"], "http://panel").splitlines()[0]
    assert "FAILED (scenarios failed; audit passed)" in head, head
    assert any("scenarios' own failures" in line for line in log_lines(core, detail))


async def test_changing_a_failure_cause_keeps_third_party_and_scenario_issues_out_of_the_audit_count(core, site):
    project = await core.create_project(base_url=site[1], with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    detail = await run_in(core, project, FAILING)
    # a tracker's exception, filed high and third-party, beside the failed scenario
    core.db.insert("issues", {
        "id": "pixel0000001", "run_id": detail["id"], "project_id": project["id"], "kind": "console",
        "severity": "high", "title": "Uncaught JavaScript exception: Function rdt not implemented.",
        "description": "", "url": site[1] + "/", "fingerprint": "console|pixel", "created_at": 0,
        "details": {"third_party": True, "origin": "third_party", "source_root": "pixel"}})
    # the caller says the scenario was written wrongly: nothing of the app's is left to fail the run
    core.reclassify_failure(detail["id"], "Order", "scenario")
    run = core.run(detail["id"])
    assert run["status"] == "incomplete", run["summary"]["verdicts"]
    assert run["summary"]["verdicts"]["audit"] == "passed"


async def test_an_audit_finding_of_the_projects_own_still_fails_the_audit(core, site):
    # look-alike: a high issue an audit or the monitor found is still the audit's, and still blocks
    from leanqa.engine.context import audit_blocking

    own = {"severity": "high", "kind": "console", "details": {"origin": "own"}}
    assert audit_blocking([own]) == 1
    assert audit_blocking([{**own, "kind": "assertion"}]) == 0
    assert audit_blocking([{**own, "details": {"third_party": True}}]) == 0
    assert audit_blocking([{**own, "details": {"origin": "site"}}]) == 0
    assert audit_blocking([{**own, "severity": "medium"}]) == 0


# --- 2. requested pages that only showed the sign-in page ----------------------------------------------------------
ADMIN_PAGES = ["/wp-admin/admin.php?page=chatomatic", "/wp-admin/admin.php?page=chatomatic-settings",
               "/wp-admin/index.php"]


async def requested(core: LeanQA, base: str, paths: list[str], checks: list[str]) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": {"step_timeout_ms": 2500}})
    started = await core.start_run(project["id"], options={"scope": {"paths": paths, "checks": checks}})
    await core.wait_run(started["id"], timeout=240)
    return core.run_detail(started["id"])


async def test_requested_pages_that_only_showed_the_sign_in_page_are_not_tested_and_the_run_is_incomplete(core, site):
    detail = await requested(core, site[1], ADMIN_PAGES, ["seo", "a11y"])
    summary = detail["summary"]
    assert detail["status"] == "incomplete", (detail["status"], summary.get("verdicts"))
    assert [item["path"] for item in summary["requested_not_tested"]] == ADMIN_PAGES
    assert {item["why"] for item in summary["requested_not_tested"]} == {"it redirects to sign-in"}
    report = run_report(core, detail["id"], "http://panel")
    assert "NOT TESTED: 3 requested page(s) only showed the sign-in page" in report, report
    assert "/wp-admin/admin.php?page=chatomatic-settings" in report
    lines = log_lines(core, detail)
    assert any("3 requested page(s) only showed the sign-in page" in line for line in lines)
    assert any("run is incomplete, not passed: requested pages need a signed-in role" in line for line in lines)
    # the sign-in page was opened three times, and looked at once
    assert len([u for u in site[0].STATE["log"] if u.startswith("/wp-admin/")]) >= 3
    untested = {row["path"]: row["reason"] for row in (summary.get("untested") or [])} if isinstance(
        summary.get("untested"), list) else {}
    assert all(reason.startswith("needs_signin") for reason in untested.values())


async def test_one_public_and_one_protected_requested_page_is_incomplete_and_names_only_the_protected_one(core, site):
    detail = await requested(core, site[1], ["/about", "/wp-admin/index.php"], ["seo"])
    assert detail["status"] == "incomplete"
    assert [item["path"] for item in detail["summary"]["requested_not_tested"]] == ["/wp-admin/index.php"]


async def test_requested_public_pages_still_pass(core, site):
    # look-alike: nothing redirected, nothing is "not tested"
    detail = await requested(core, site[1], ["/", "/about"], ["seo"])
    assert detail["status"] == "passed", (detail["summary"].get("verdicts"), [i["title"] for i in detail["issues"]])
    assert "requested_not_tested" not in detail["summary"]
    assert "NOT TESTED:" not in run_report(core, detail["id"], "http://panel")


async def test_the_sign_in_page_requested_by_name_counts_as_opened(core, site):
    # look-alike: the caller asked for the sign-in page itself
    detail = await requested(core, site[1], ["/wp-login.php"], ["seo"])
    assert "requested_not_tested" not in detail["summary"]
