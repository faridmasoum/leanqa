"""Runs a coding agent can start and get back finished, with nobody answering anything (real browser, no AI).

The demo shop stands in for an app: started from a project file on a "throwaway database" (a file the setup
creates), two roles that sign in from environment variables, a page only one role can open, a route with a
parameter, and a page that loads files from outside hosts.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.mcp.server import run_report
from leanqa.scenarios.model import Scenario

DEMO = Path(__file__).parent / "fixtures" / "demo_site"
PY = sys.executable


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def statuses(core: LeanQA) -> list[str]:
    queue = core.hub.subscribe()
    seen: list[str] = []

    def drain() -> list[str]:
        while not queue.empty():
            event = queue.get_nowait()
            if event["type"] == "run.status":
                seen.append(event["status"])
        return seen

    return drain  # type: ignore[return-value]


def shop_project(folder: Path, extra: str = "") -> None:
    (folder / "make_db.py").write_text("import sys\nopen(sys.argv[1], 'w').close()\nprint('database ready')\n")
    (folder / "leanqa.yml").write_text(f"""
version: 1
unattended: true
app:
  manage: true
  database: disposable
  env: {{SHOP_ENV: test}}
  setup: ['"{PY}" make_db.py "{{tmp}}/app.db"']
  start: '"{PY}" "{DEMO / 'server.py'}" {{port}} --require "{{tmp}}/app.db"'
  ready_url: "http://127.0.0.1:{{port}}/"
  timeout_s: 30
forms: {{submit: true}}
signin:
  on_missing: skip
  roles:
    user: {{identifier_env: QA_USER, password_env: QA_USER_PASSWORD, login_url: /login, check_url: /account}}
    admin: {{identifier_env: QA_ADMIN, password_env: QA_ADMIN_PASSWORD, login_url: /login, check_url: /admin}}
network: {{block_external: true}}
routes:
  include: [/account, /admin, "/reports/:year", "/missing/:thing"]
  values: {{year: 2024}}
report: {{min_severity: medium}}
{extra}""", encoding="utf-8")


async def test_one_call_starts_signs_in_per_role_tests_and_cleans_up(core, tmp_path, monkeypatch):
    monkeypatch.setenv("QA_USER", "demo")
    monkeypatch.setenv("QA_USER_PASSWORD", "demo123")
    monkeypatch.setenv("QA_ADMIN", "admin")
    monkeypatch.setenv("QA_ADMIN_PASSWORD", "admin123")
    folder = tmp_path / "shop"
    folder.mkdir()
    shop_project(folder)
    project = await core.create_project(path=str(folder), with_outline=False)
    drain = statuses(core)
    scenarios = [Scenario.from_yaml("name: Explore\nsteps:\n  - crawl: {max_pages: 10, depth: 1}\n"),
                 Scenario.from_yaml("name: Forms\nsteps:\n  - goto: /contact\n  - fuzz_forms: {max_forms: 1}\n")]
    started = await core.start_run(project["id"], scenarios=scenarios, options={"agent": True})
    await core.wait_run(started["id"], timeout=400)
    detail = core.run_detail(started["id"])
    summary = detail["summary"]

    assert not any(s.startswith("waiting_") for s in drain()), drain()  # nobody was ever asked anything
    assert detail["status"] in ("passed", "failed") and not detail["error"], detail["error"]
    assert summary["roles"] == ["user", "admin"]
    results = {r["name"]: r for r in detail["results"]}
    assert {"Explore", "Explore [user]", "Explore [admin]", "Forms [admin]"} <= set(results)
    assert all(r["status"] == "passed" for r in results.values()), [(r["name"], r["error"]) for r in results.values()]

    visited = set(summary["visited"])
    assert {"/account", "/admin", "/reports/2024", "/invoices/sale/1"} <= visited, visited
    untested = {i["path"]: i["reason"] for i in summary["untested"]["items"]}
    assert untested.get("/missing/:thing") == "needs_params"

    blocked = {b["host"] for b in summary["blocked"]}
    assert {"cdn.leanqa-guard.test", "fonts.leanqa-guard.test"} <= blocked
    assert not any("leanqa-guard" in i["title"] for i in detail["issues"])  # blocked on purpose: not a defect
    assert any(i["kind"] == "form" and "invalid email" in i["title"] for i in detail["issues"])  # forms were sent

    # the app was stopped and its throwaway folder removed
    logs = [json.loads(r["data"]) for r in core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]])]
    text = json.dumps(logs)
    tmp_dir = re.search(r'make_db\.py \\\\?"([^"\\\\]+)/app\.db', text)
    assert tmp_dir and not Path(tmp_dir.group(1)).exists()
    up = re.search(r"the app is up at (http://127\.0\.0\.1:\d+)", text)
    assert up and not await core.reachable(up.group(1))

    # no password anywhere: events, results, issues, the report
    stored = text + json.dumps(detail["results"]) + json.dumps(detail["issues"]) + run_report(core, started["id"], "x")
    assert "demo123" not in stored and "admin123" not in stored
    # nothing about the project was stored with a password either
    assert "admin123" not in json.dumps(core.project(project["id"]))


async def test_a_failing_start_says_which_command_and_why(core, tmp_path):
    folder = tmp_path / "shop"
    folder.mkdir()
    shop_project(folder)
    project = await core.create_project(path=str(folder), with_outline=False)
    scenario = [Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")]
    drain = statuses(core)

    # the start command dies: the setup that makes its database was left out
    run = await core.start_run(project["id"], scenarios=scenario, options={"settings": {"app": {"setup": []}}})
    detail = await core.wait_run(run["id"], timeout=60)
    assert detail["status"] == "interrupted"
    assert "exited before the app came up with exit code 3" in detail["error"], detail["error"]
    assert "database file" in detail["error"] and "Last lines of its output" in detail["error"]

    # a setup command fails: its command, exit code and last lines
    run = await core.start_run(project["id"], scenarios=scenario, options={"settings": {"app": {"setup": [
        f'"{PY}" -c "print(\'migrating\'); print(\'SQLSTATE: no such table users\'); raise SystemExit(4)"']}}})
    detail = await core.wait_run(run["id"], timeout=60)
    assert detail["status"] == "interrupted"
    assert "exit code 4" in detail["error"] and "no such table users" in detail["error"], detail["error"]

    # setup never runs against a database that is not declared disposable
    run = await core.start_run(project["id"], scenarios=scenario, options={"settings": {"app": {"database": ""}}})
    detail = await core.wait_run(run["id"], timeout=60)
    assert detail["status"] == "interrupted" and "disposable" in detail["error"]
    assert not any(s.startswith("waiting_") for s in drain())


async def test_undeclared_answers_are_asked_once_before_the_browser_starts(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    scenario = [Scenario.from_yaml("name: Forms\nsteps:\n  - goto: /contact\n  - fuzz_forms: {max_forms: 1}\n")]
    events = core.hub.subscribe()
    run = await core.start_run(project["id"], scenarios=scenario,
                               options={"agent": True, "settings": {"network": {"block_external": False}}})
    while True:
        event = await events.get()
        if event["type"] == "permission.request":
            request = event["permission"]
            break
    assert request["kind"] == "run_setup" and "submit test data" in request["detail"]
    report = run_report(core, run["id"], "http://x")
    assert "SETUP #" in report and f"answer_run_setup('{run['id']}'" in report and "STATE: needs_user" in report
    core.answer_run_setup(run["id"], submit_forms=True, signin="skip")
    detail = core.run_detail((await core.wait_run(run["id"], timeout=120))["id"])
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]
    assert any(i["kind"] == "form" for i in detail["issues"])
    # one question for the whole run, none in the middle of it
    assert [r["kind"] for r in core.db.query("SELECT kind FROM permissions WHERE run_id = ?", [run["id"]])] == \
        ["run_setup"]


async def test_unattended_takes_the_safe_answer_and_says_so(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    scenario = [Scenario.from_yaml("name: Forms\nsteps:\n  - goto: /contact\n  - fuzz_forms: {max_forms: 1}\n")]
    drain = statuses(core)
    run = await core.start_run(project["id"], scenarios=scenario, options={"agent": True, "settings": {
        "unattended": True}})
    detail = core.run_detail((await core.wait_run(run["id"], timeout=120))["id"])
    assert not any(s.startswith("waiting_") for s in drain())
    assert not any(i["kind"] == "form" for i in detail["issues"])  # not declared: no test data was sent
    notices = {n["code"]: n for n in detail["summary"]["notices"]}
    assert "undeclared" in notices and "submit test data" in notices["undeclared"]["detail"]
    assert detail["results"][0]["steps"][-1]["status"] == "skipped"


async def test_the_answer_lists_only_what_is_new_and_stays_short(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    scenario = [Scenario.from_yaml("name: Pages\nsteps:\n  - goto: /\n  - goto: /about\n  - goto: /rtl\n")]
    settings = {"unattended": True, "report": {"min_severity": "medium"}, "network": {"block_external": False}}
    first = await core.start_run(project["id"], scenarios=scenario, options={"agent": True, "settings": settings})
    await core.wait_run(first["id"], timeout=120)
    report = run_report(core, first["id"], "http://127.0.0.1:7878")
    assert "New issues (worst first):" in report and "no baseline yet" in report
    assert not re.search(r"\[(low|info)\]", report)  # below the minimum severity: kept out of the answer
    # the same accessibility rule on several pages is one line listing the pages
    a11y = [line for line in report.splitlines() if "alternative text" in line]
    assert len(a11y) <= 1

    assert core.accept_baseline(first["id"]) > 0
    second = await core.start_run(project["id"], scenarios=scenario, options={"agent": True, "settings": settings})
    await core.wait_run(second["id"], timeout=120)
    report = run_report(core, second["id"], "http://127.0.0.1:7878")
    assert "New: 0" in report and "No new issues" in report, report  # (a FAILED run says why: known blocking issues)
    assert "tokens" in report  # the run's own AI use is reported
    assert len(report) / 4 < 300, (len(report), report)  # about 4 characters per token
