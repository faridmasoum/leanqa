"""Regressions from an agent's first session over JSON-RPC: an SPA behind a sign-in, tested unattended without a
project file. Each test names the reported item it covers."""

from __future__ import annotations

from test_server import client, mcp, tool  # noqa: F401  (client is a fixture)


# --- 1. per-call settings accept the project-setting keys get_capabilities lists -------------------------------
def test_item1_headless_is_accepted_per_call(client, demo_url):  # noqa: F811
    text = tool(client, "test_website", url=demo_url, settings={"headless": True},
                scenarios="name: Home\nsteps:\n  - goto: /\n", unattended=True, goal="")
    assert "unknown setting" not in text, text
    assert "Run " in text


def test_item1_unknown_key_names_both_vocabularies(client, demo_url):  # noqa: F811
    text = tool(client, "test_website", url=demo_url, settings={"headles": True},
                scenarios="name: Home\nsteps:\n  - goto: /\n")
    assert "headles" in text and "headless" in text and "leanqa.yml" in text, text


def test_item1_capabilities_say_settings_work_per_call(client):  # noqa: F811
    text = tool(client, "get_capabilities")
    line = next(x for x in text.splitlines() if x.startswith("PROJECT SETTINGS"))
    assert "settings=" in line and "headless" in line, line


# --- 2. the scenarios parameter has a real schema and takes a list of YAML strings ------------------------------
def test_item2_scenarios_schema_is_typed(client):  # noqa: F811
    tools = {t["name"]: t for t in mcp(client, "tools/list")["tools"]}
    schema = tools["test_website"]["inputSchema"]["properties"]["scenarios"]
    assert schema != {"default": None}
    text = str(schema)
    assert "string" in text and "array" in text and "steps" in text, schema


def test_item2_list_of_yaml_strings_is_accepted(client, demo_url):  # noqa: F811
    text = tool(client, "test_website", url=demo_url, unattended=True,
                scenarios=["name: One\nsteps:\n  - goto: /\n", "name: Two\nsteps:\n  - goto: /\n"])
    assert "not valid" not in text, text
    assert "Scenarios: 2/2 passed" in text, text


def test_item2_bad_shape_is_one_line(client, demo_url):  # noqa: F811
    text = tool(client, "test_website", url=demo_url, scenarios=[1, 2])
    assert len(text.splitlines()) == 1, text
    assert "list of numbers" in text and "a list of those objects or of YAML strings" in text
    assert "get_scenario_format" in text, text


# --- 10. no Python repr in the server instructions ------------------------------------------------------------
def test_item10_instructions_have_no_repr():
    from leanqa.mcp.server import INSTRUCTIONS

    assert "Ellipsis" not in INSTRUCTIONS
    assert "update_project_settings(project_id, {...})" in INSTRUCTIONS


# --- report-only items: a real run on the demo site, then its stored summary is shaped like the reported one ----
import pytest  # noqa: E402

from leanqa.core import LeanQA  # noqa: E402
from leanqa.mcp.server import coverage_text, run_report  # noqa: E402
from leanqa.scenarios.model import Scenario  # noqa: E402


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def finished_run(core: LeanQA, demo_url: str) -> dict:
    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def reshape(core: LeanQA, run: dict, status: str | None = None, **summary) -> None:
    core.db.update("runs", run["id"], {**({"status": status} if status else {}),
                                       "summary": {**run["summary"], **summary}})


def add_issue(core: LeanQA, run: dict, severity: str, title: str, **details) -> None:
    core.db.insert("issues", {"run_id": run["id"], "project_id": run["project_id"], "scenario": "Home",
                              "severity": severity, "kind": "console", "title": title, "description": title,
                              "url": "http://x/", "details": details, "fingerprint": title, "rule": f"console:{title}",
                              "stable": title, "status": "open"})


# --- 6. two verdicts: the headline says which part failed --------------------------------------------------------
async def test_item6_headline_names_the_failing_part(core, demo_url):
    run = await finished_run(core, demo_url)
    add_issue(core, run, "high", "Uncaught TypeError in app.js")
    assert run["summary"]["verdicts"] == {"scenarios": "passed", "audit": "passed", "blocking": 0}
    reshape(core, run, "failed", issues={"total": 1, "by_severity": {"high": 1}, "by_kind": {"console": 1}},
            verdicts={"scenarios": "passed", "audit": "failed", "blocking": 1})
    head = run_report(core, run["id"], "http://panel").splitlines()[0]
    assert "Scenarios: 1/1 passed" in head
    assert "FAILED (audit: 1 blocking issue (critical/high); scenarios passed)" in head, head
    # a run stored before verdicts existed gets the same headline from its counts
    old = {k: v for k, v in core.run(run["id"])["summary"].items() if k != "verdicts"}
    core.db.update("runs", run["id"], {"summary": old})
    assert "FAILED (audit: 1 blocking issue" in run_report(core, run["id"], "http://panel").splitlines()[0]


async def test_item6_known_blocking_issue_does_not_read_as_clean(core, demo_url):
    run = await finished_run(core, demo_url)
    add_issue(core, run, "high", "Uncaught TypeError in app.js")
    core.accept_baseline(run["id"])
    reshape(core, run, "failed", issues={"total": 1, "by_severity": {"high": 1}, "by_kind": {"console": 1}})
    report = run_report(core, run["id"], "http://panel")
    assert "No new issues." not in report, report
    assert "already in the baseline" in report, report


# --- 11. notes end on a whole sentence ------------------------------------------------------------------------
async def test_item11_note_is_not_cut_mid_sentence(core, demo_url):
    run = await finished_run(core, demo_url)
    detail = ("Not declared: when a page asks to sign in and no account is declared: skip it, or ask (signin: "
              "skip|ask). The run went on without them (forms not submitted, sign-in skipped, the app not started). "
              "Declare them in leanqa.yml (get_project_file_format), or pass approve_side_effects=true.")
    reshape(core, run, notices=[{"key": "undeclared", "title": "Some decisions were not declared", "detail": detail,
                                 "needs_model": ""}])
    line = next(x for x in run_report(core, run["id"], "http://panel").splitlines() if x.startswith("Note:"))
    assert "without them (form" not in line or "(forms not submitted" in line, line
    assert line.endswith((".", ")", "…")), line
    from leanqa.mcp.server import clip

    real = ("Not declared: submit test data (empty, invalid and hostile values) into forms (submit_forms: true|false)."
            " The run went on without them (forms not submitted). Declare them in leanqa.yml (get_project_file_format)"
            ", or pass approve_side_effects=true to allow the side effects the file leaves open (a \"no\" in the file "
            "always wins).")
    assert clip(real, 320).endswith("(forms not submitted). …"), clip(real, 320)
    assert "(forms not submitted, sign-in skipped, the app not started)" in line, line


# --- 13. route counts say what they count --------------------------------------------------------------------
async def test_item13_untested_counts_agree_past_the_list_cap(core, demo_url):
    run = await finished_run(core, demo_url)
    items = [{"path": f"/p{i}", "reason": "needs_params", "role": ""} for i in range(200)]
    reshape(core, run, untested={"total": 248, "by_reason": {"needs_params": 248}, "items": items})
    report = run_report(core, run["id"], "http://panel")
    coverage = coverage_text(core.run(run["id"])["summary"])
    assert "248" in report and "Routes not opened at all (200)" not in coverage, coverage
    assert "248" in coverage and "200" in coverage, coverage  # the full count, and how many are listed


async def test_item13_connect_says_where_routes_and_scenarios_come_from(core, demo_url):
    from test_server import DEMO

    from leanqa.mcp.server import agent_connect

    text = await agent_connect(core, project_path=str(DEMO), url=demo_url)
    line = next(x for x in text.splitlines() if x.startswith("LeanQA found by itself"))
    assert "page routes" in line and "generated" in line and "project's own tests" in line, line


# --- 3 and 4. blocked outside hosts: named, explained, and never taken for a blank app ---------------------------
from test_overlays import serve  # noqa: E402

SPA = """<html><head><title>App</title>
<link rel="stylesheet" href="https://fonts.bunny.net/css?family=inter:400">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/some-lib/dist/lib.min.css">
<script src="/app.js" defer></script></head><body><div id="app"></div></body></html>"""
APP_JS = """setTimeout(() => { document.getElementById('app').innerHTML =
  '<main><h1>Dashboard</h1><p>Welcome back</p><button>Save</button></main>'; }, 3000);"""


@pytest.fixture
def late_spa():
    def routes(path: str, _n: int):
        if path == "/app.js":
            return 200, APP_JS, {"Content-Type": "application/javascript"}
        return 200, SPA, {}

    yield from serve(routes)


def test_item4_blocked_fonts_do_not_interrupt_a_late_spa(client, late_spa):  # noqa: F811
    url, _hits = late_spa
    text = tool(client, "test_website", url=url, unattended=True, include_json=True,
                scenarios="name: Dash\nsteps:\n  - goto: /\n  - expect_text: Welcome back\n")
    assert "INTERRUPTED" not in text and "does not render" not in text, text
    assert "Scenarios: 1/1 passed" in text, text
    # 3: blocks that no error followed get one short line; the hosts are in the JSON (round 7)
    assert "Blocked outside requests: " in text and "no error followed them" in text, text
    assert "project file's network guard" not in text, text
    data = json.loads(text.split("\nJSON: ", 1)[1])
    hosts = {b["host"]: b for b in data["blocked_hosts"]}
    assert hosts["fonts.bunny.net"]["count"] >= 1 and not hosts["fonts.bunny.net"]["related"], hosts


# --- 5. a loader that went away is not blamed for a failed check ------------------------------------------------
LOADER_PAGE = """<html><head><title>Dashboard</title></head><body>
<div id="loader" role="dialog" aria-modal="true"
     style="position:fixed;inset:0;background:#fff;z-index:1000;display:flex;align-items:center;justify-content:center">
<div><h2>Loading Dashboard</h2><p>Preparing your workspace...</p></div></div>
<main><h1>Dashboard</h1><p>Your settings are saved.</p></main>
<script>setTimeout(() => document.getElementById('loader').remove(), 1200)</script></body></html>"""


@pytest.fixture
def loader_site():
    yield from serve(lambda path, _n: (200, LOADER_PAGE, {}))


async def test_item5_transient_loader_is_not_blamed(core, loader_site):
    url, _hits = loader_site
    project = await core.create_project(base_url=url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], options={"auto_approve": True}, scenarios=[Scenario.from_yaml(
        "name: Dash\nsteps:\n  - goto: /\n  - expect_text: Connection refused\n")])
    await core.wait_run(started["id"], timeout=120)
    error = core.run_detail(started["id"])["results"][0]["error"]
    assert "Connection refused" in error
    assert "left the dialog" not in error and "Preparing your workspace" not in error, error
    assert "Your settings are saved" in error, error  # what the page showed instead


# --- 7. an expected 4xx is not an issue -------------------------------------------------------------------------
LOGIN_PAGE = """<html><head><title>Sign in</title></head><body><main><h1>Sign in</h1>
<form id="f"><label>Email <input name="email" type="email"></label>
<label>Password <input name="password" type="password"></label><button type="submit">Sign in</button></form>
<p id="err" role="alert"></p></main>
<script>document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const r = await fetch('/api/login', {method: 'POST', body: new FormData(e.target)});
  const data = await r.json();
  document.getElementById('err').textContent = data.message;
});</script></body></html>"""
WRONG = "name: Wrong password\nsteps:\n  - goto: /\n  - fill: {target: {label: Email}, value: a@b.c}\n" \
        "  - fill: {target: {label: Password}, value: nope}\n  - click: {role: button, name: Sign in}\n"


@pytest.fixture
def login_site():
    def routes(path: str, _n: int):
        if path == "/api/login":
            return 422, '{"message": "These credentials do not match our records."}', \
                {"Content-Type": "application/json"}
        return 200, LOGIN_PAGE, {}

    yield from serve(routes)


async def run_on(core: LeanQA, url: str, yaml_text: str) -> dict:
    project = await core.create_project(base_url=url)
    core.update_project(project["id"], {"settings": {"auto_audit": False, "explore_clicks": False}})
    started = await core.start_run(project["id"], options={"auto_approve": True},
                                   scenarios=[Scenario.from_yaml(yaml_text)])
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def failed_requests(run: dict) -> list[str]:
    return [i["title"] for i in run["issues"] if i["kind"] == "network"]


async def test_item7_declared_expected_request_is_not_an_issue(core, login_site):
    url, _ = login_site
    run = await run_on(core, url, WRONG + "  - expect_request: {path: /api/login, method: POST, status: 422}\n"
                                          "  - expect_text: do not match our records\n")
    assert run["results"][0]["status"] == "passed", run["results"][0]["error"]
    assert failed_requests(run) == [], failed_requests(run)


async def test_item7_4xx_answered_by_a_passing_text_check_is_not_an_issue(core, login_site):
    url, _ = login_site
    run = await run_on(core, url, WRONG + "  - expect_text: do not match our records\n")
    assert run["results"][0]["status"] == "passed", run["results"][0]["error"]
    assert failed_requests(run) == [], failed_requests(run)


async def test_item7_wrong_expected_status_fails_the_step(core, login_site):
    url, _ = login_site
    run = await run_on(core, url, WRONG + "  - expect_request: {path: /api/login, status: 200}\n")
    error = run["results"][0]["error"]
    assert run["results"][0]["status"] == "failed" and "422" in error and "/api/login" in error, error


async def test_item7_unexplained_4xx_is_still_reported(core, login_site):
    url, _ = login_site
    run = await run_on(core, url, WRONG + "  - wait: 500\n")
    assert any("Request failed (422)" in t for t in failed_requests(run)), run["issues"]


# --- 8. a finding names the step whose page state it was taken in ---------------------------------------------
AUDIT_PAGE = """<html lang="en"><head><title>Settings</title></head><body><main><h1>Settings</h1>
<img src="/logo.png" width="40" height="40"><button onclick="document.querySelector('h1').textContent='Saved'">Save
</button></main></body></html>"""


@pytest.fixture
def audit_site():
    yield from serve(lambda path, _n: (200, AUDIT_PAGE, {}))


async def test_item8_findings_name_the_step_they_were_taken_after(core, audit_site):
    from leanqa.mcp.server import build_mcp

    url, _ = audit_site
    run = await run_on(core, url, "name: Settings\nsteps:\n  - goto: /\n  - audit: [a11y]\n"
                                  "  - click: {role: button, name: Save}\n  - audit: [a11y]\n")
    assert run["results"][0]["status"] == "passed", run["results"][0]["error"]
    image = next(i for i in run["issues"] if i["kind"] == "a11y" and "image" in i["title"].lower())
    assert image["details"]["after_step"] == "step 2 (audit [a11y]) of “Settings”", image["details"]
    assert image["details"]["occurrences"] == 2
    assert image["details"]["seen_after"][-1].startswith("step 4 (audit"), image["details"]
    assert "without reloading it" in run_report(core, run["id"], "http://panel")
    server = build_mcp(core)
    result = await server.call_tool("get_issue", {"issue_id": image["id"]})
    text = str(result)
    assert "Captured after: step 2" in text and "without reloading" in text and "Seen 2 times" in text, text


# --- 9. a URL that already answers gets no guessed start command -------------------------------------------------
async def test_item9_live_url_gets_no_guessed_start_command(core, demo_url, tmp_path):
    from test_runtime import laravel_project

    from leanqa.mcp.server import agent_connect

    folder = laravel_project(tmp_path / "worktree")  # its compose file would suggest `docker compose up -d`
    text = await agent_connect(core, project_path=str(folder), url=demo_url)
    assert "docker compose" not in text, text
    assert "already running" in text, text
    assert core.find_project_by_path(str(folder))["start_command"] == ""


async def test_item9_a_url_that_does_not_answer_keeps_the_guess(core, tmp_path):
    from test_runtime import laravel_project

    folder = laravel_project(tmp_path / "app")
    project = await core.create_project(path=str(folder), base_url="http://127.0.0.1:9")  # nothing listens on 9
    assert project["start_command"] == "docker compose up -d"


# --- 12. no "no account declared" note when the scenario signed in by itself -------------------------------------
SIGNIN_SPA = """<html><head><title>Sign in</title></head><body><div id="app"><main><h1>Sign in</h1>
<form id="f"><label>Email <input name="email" type="email"></label>
<label>Password <input name="password" type="password"></label><button type="submit">Sign in</button></form>
</main></div>
<script>document.getElementById('f').addEventListener('submit', (e) => {
  e.preventDefault();
  document.getElementById('app').innerHTML = '<main><h1>Dashboard</h1><p>Signed in</p></main>';
});</script></body></html>"""


@pytest.fixture
def signin_spa():
    yield from serve(lambda path, _n: (200, SIGNIN_SPA, {}))


def test_item12_no_signin_note_when_the_scenario_signed_in(client, signin_spa):  # noqa: F811
    url, _ = signin_spa
    text = tool(client, "test_website", url=url, unattended=True, scenarios=(
        "name: Sign in\nsteps:\n  - goto: /\n  - fill: {target: {label: Email}, value: a@b.c}\n"
        "  - fill: {target: {label: Password}, value: \"${QA_PASSWORD}\"}\n"
        "  - click: {role: button, name: Sign in}\n  - expect_text: Signed in\n"), secrets={"QA_PASSWORD": "pw"})
    assert "Scenarios: 1/1 passed" in text, text
    assert "skip it" not in text and "no account is declared" not in text, text
    run_id = text.split()[1].rstrip(":")
    summary = client.get(f"/api/runs/{run_id}").json()["summary"]
    assert summary["signed_in_by_scenario"] is True, summary


def test_item12_signin_note_stays_when_nothing_signed_in(client, signin_spa):  # noqa: F811
    url, _ = signin_spa
    text = tool(client, "test_website", url=url, unattended=True,
                scenarios="name: Look\nsteps:\n  - goto: /\n  - expect_text: Sign in\n")
    assert "asked to sign in and no account is declared" in text, text


# --- 14. no search-engine findings on sign-in pages or behind sign-in --------------------------------------------
def seo_titles(run: dict) -> list[str]:
    return [i["title"] for i in run["issues"] if i["kind"] == "seo"]


async def test_item14_no_meta_description_finding_on_the_signin_page(core, login_site):
    url, _ = login_site
    run = await run_on(core, url, "name: Login\nsteps:\n  - goto: /\n  - audit: [seo]\n")
    assert "Page has no meta description" not in seo_titles(run), seo_titles(run)


async def test_item14_no_meta_description_finding_after_the_scenario_signed_in(core, signin_spa):
    url, _ = signin_spa
    run = await run_on(core, url, "name: In\nsteps:\n  - goto: /\n  - fill: {target: {label: Email}, value: a@b.c}\n"
                                  "  - fill: {target: {label: Password}, value: pw}\n"
                                  "  - click: {role: button, name: Sign in}\n  - audit: [seo]\n")
    assert run["results"][0]["status"] == "passed", run["results"][0]["error"]
    assert "Page has no meta description" not in seo_titles(run), seo_titles(run)


async def test_item14_public_pages_still_get_seo_findings(core, audit_site):
    url, _ = audit_site
    run = await run_on(core, url, "name: Public\nsteps:\n  - goto: /\n  - audit: [seo]\n")
    assert "Page has no meta description" in seo_titles(run), seo_titles(run)


# --- ideas -----------------------------------------------------------------------------------------------------
import json  # noqa: E402
import subprocess  # noqa: E402


def git_repo_with_worktree(root):
    repo, worktree = root / "app", root / "app-feature"
    repo.mkdir()
    (repo / "index.html").write_text("<h1>x</h1>")
    for args in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"],
                 ["worktree", "add", "-q", str(worktree)]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo, worktree


async def run_project_once(core: LeanQA, project: dict) -> dict:
    core.update_project(project["id"], {"settings": {**project["settings"], "auto_audit": False}})
    started = await core.start_run(project["id"], options={"auto_approve": True},
                                   scenarios=[Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")])
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


async def test_idea_a_worktree_inherits_the_baseline_of_its_repository(core, demo_url, tmp_path):
    repo, worktree = git_repo_with_worktree(tmp_path)
    main = await core.create_project(path=str(repo), base_url=demo_url)
    first = await run_project_once(core, main)
    add_issue(core, first, "medium", "Shell contrast too low")
    core.accept_baseline(first["id"])

    other = await core.create_project(path=str(worktree), base_url=demo_url)
    second = await run_project_once(core, other)
    add_issue(core, second, "medium", "Shell contrast too low")
    add_issue(core, second, "medium", "New button has no name")
    compare = core.compare(second["id"])
    assert [i["title"] for i in compare["new"]] == ["New button has no name"]
    assert compare["baseline_from"]["id"] == main["id"]
    assert "another checkout of the same git repository" in run_report(core, second["id"], "http://panel")


async def test_idea_findings_split_by_changed_pages_and_json(core, demo_url):
    from leanqa.mcp.server import run_json

    run = await finished_run(core, demo_url)
    add_issue(core, run, "medium", "Settings form has no labels")
    add_issue(core, run, "medium", "Shell nav contrast", pages=["http://x/", "http://x/settings", "http://x/about"])
    core.db.execute("UPDATE issues SET url = 'http://x/settings' WHERE run_id = ? AND url = 'http://x/'", [run["id"]])
    options = {**core.run(run["id"])["options"], "impact": {"files": 1, "paths": ["/settings"], "unmapped": []}}
    core.db.update("runs", run["id"], {"options": options})
    report = run_report(core, run["id"], "http://panel")
    assert "New issues on the pages your change touches (1):" in report, report
    assert "New issues elsewhere (" in report, report
    data = run_json(core, run["id"])
    json.dumps(data)
    assert [i["title"] for i in data["findings"]["new_on_changed_pages"]] == ["Settings form has no labels"]
    assert "Shell nav contrast" in [i["title"] for i in data["findings"]["new_elsewhere"]]
    assert data["verdicts"]["scenarios"] == "passed" and data["scenarios"]["failures"] == []


def test_idea_json_line_and_validate_without_a_browser(client, demo_url):  # noqa: F811
    text = tool(client, "test_website", url=demo_url, unattended=True, include_json=True,
                scenarios="name: Home\nsteps:\n  - goto: /\n")
    data = json.loads(next(x for x in text.splitlines() if x.startswith("JSON: "))[6:])
    assert data["verdicts"]["scenarios"] == "passed" and data["status"] in ("passed", "failed")
    assert data["run_id"] in text.splitlines()[0]
    assert tool(client, "validate_scenarios", scenarios="name: A\nsteps:\n  - goto: /\n") == "Valid: “A” (1 steps)."
    bad = tool(client, "validate_scenarios", scenarios="name: A\nsteps:\n  - jump: /\n")
    assert bad.startswith("The scenarios are not valid: step 1: unknown action 'jump'"), bad


async def test_idea_expect_text_says_how_long_it_waited(core, audit_site):
    url, _ = audit_site
    run = await run_on(core, url, "name: Wait\nsteps:\n  - goto: /\n  - expect_text: Never here\n")
    assert "after waiting 3s" in run["results"][0]["error"], run["results"][0]["error"]


def test_small_stateless_transport_is_documented(client):  # noqa: F811
    from leanqa.mcp.server import INSTRUCTIONS

    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           headers={"accept": "application/json, text/event-stream", "content-type": "application/json"})
    assert "mcp-session-id" not in {k.lower() for k in response.headers}
    assert "issues no Mcp-Session-Id and needs none" in INSTRUCTIONS


# --- 4, found again end to end: the page audit after goto must not call a late-mounting SPA empty ---------------
async def test_item4_audit_waits_for_a_late_spa_before_calling_it_empty(core, late_spa):
    url, _ = late_spa
    project = await core.create_project(base_url=url)
    core.update_project(project["id"], {"settings": {"audits": ["layout"], "explore_clicks": False}})
    started = await core.start_run(project["id"], options={"auto_approve": True}, scenarios=[Scenario.from_yaml(
        "name: Dash\nsteps:\n  - goto: /\n  - expect_text: Welcome back\n")])
    await core.wait_run(started["id"], timeout=120)
    run = core.run_detail(started["id"])
    assert run["results"][0]["status"] == "passed", run["results"][0]["error"]
    assert "Page renders nothing" not in [i["title"] for i in run["issues"]], run["issues"]
