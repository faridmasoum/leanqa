"""Round-7 fixes, from checking a chat widget's settings one at a time: given scenarios are the whole run even with a
goal sentence, pixel plugins whose outside scripts LeanQA blocked do not crash every scenario, a scenario can change
server state with a command (once per row of a table), and waits that last a minute are possible and bounded."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leanqa.core import LeanQA
from leanqa.engine.network import NetworkGuard
from leanqa.mcp.server import run_json, run_report
from leanqa.scenarios.export import to_pytest
from leanqa.scenarios.model import Scenario, ScenarioError
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round7" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 3000}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}

OPEN = ("name: Widget opens\nsteps:\n  - goto: /hello-world/\n  - click: {css: .launcher}\n"
        "  - expect_text: Welcome\n  - expect_visible: {css: .chip.track}\n")
TRACK = ("name: Track orders\nsteps:\n  - goto: /hello-world/\n  - click: {css: .launcher}\n"
         "  - click: {css: .chip.track}\n  - expect_text: Your orders\n")
MOBILE = ("name: Mobile panel\nviewport: mobile\nsteps:\n  - goto: /hello-world/\n  - click: {css: .launcher}\n"
          "  - expect_text: Welcome\n  - audit: [layout]\n")
SESSION = ("name: Session endpoint\nsteps:\n  - request: {path: /wp-json/chatomatic/v1/session, "
           "expect_json: {session: abc}}\n")


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round7_server", FIXTURE)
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


def folder_with(tmp_path: Path, extra: str = "") -> Path:
    """A project folder whose leanqa.yml declares nothing about scope: outside hosts are blocked by default."""
    folder = tmp_path / "site"
    folder.mkdir(exist_ok=True)
    (folder / "leanqa.yml").write_text(f"version: 1\nunattended: true\n{extra}", encoding="utf-8")
    return folder


async def run(core: LeanQA, base: str, texts: list[str], folder: Path | None = None,
              settings: dict | None = None, options: dict | None = None) -> dict:
    project = await core.create_project(path=str(folder) if folder else "", base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts],
                                   options=options or {})
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


def by_name(detail: dict) -> dict:
    return {r["name"]: r for r in detail["results"]}


# --- 1. a goal sentence never widens given scenarios ---------------------------------------------------------------
def test_a_goal_with_scenarios_runs_only_those(settings, db, site, tmp_path):
    _, url = site
    folder = folder_with(tmp_path)
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as client:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "test_website", "arguments": {
            "url": url + "/hello-world/", "goal": "Check the chat widget settings. Only run the given scenarios.",
            "scenarios": [OPEN, TRACK, MOBILE, SESSION], "project_path": str(folder), "wait_seconds": 170,
            "include_json": True, "settings": QUIET}}}
        response = client.post("/mcp", json=body, headers=MCP_HEADERS)
        text = response.json()["result"]["content"][0]["text"]
        assert "PLAN: only your 4 scenarios (the goal adds nothing to them)" in text, text
        assert "Explore every page" not in text
        assert re.search(r"Scenarios: 3/4 passed[ .]", text), text
        data = json.loads(text.split("\nJSON: ", 1)[1])
        plan = data["resolved_plan"]
        assert [s["name"] for s in plan["scenarios"]] == ["Widget opens", "Track orders", "Mobile panel",
                                                          "Session endpoint"]
        assert not any(s["added"] for s in plan["scenarios"]) and plan["goal_used"] is False
        assert plan["pages_opened"] == ["/hello-world"], plan
        assert data["scenarios"]["total"] == 4 and "added" not in data["scenarios"]
        # the known bug: the failed request is the reason, and the screenshot says when it was taken
        assert [f["name"] for f in data["scenarios"]["failures"]] == ["Track orders"]
        failure = next(i for i in data["findings"]["new_on_changed_pages"] + data["findings"]["new_elsewhere"]
                       if i["kind"] == "assertion")
        detail = client.post("/mcp", json={**body, "params": {"name": "get_issue",
                                                              "arguments": {"issue_id": failure["id"]}}},
                             headers=MCP_HEADERS).json()["result"]["content"][0]["text"]
        assert "Screenshot (taken right after the failing step" in detail, detail


async def test_added_scenarios_are_counted_apart(core, site):
    _, url = site
    project = await core.create_project(base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    from leanqa.scenarios.scope import scenarios_for_scope

    added = scenarios_for_scope(["/hello-world/"], ["links"])
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(SESSION), *added],
                                   options={"agent": True})
    await core.wait_run(started["id"], timeout=180)
    counts = core.run_detail(started["id"])["summary"]["scenarios"]
    assert counts["total"] == 1 and counts["passed"] == 1, counts
    assert counts["added"]["total"] == len(added) and counts["added"]["names"][0].startswith("Requested:"), counts
    assert "(+ added by LeanQA: " in run_report(core, started["id"], "http://panel")


# --- 2. pixel plugins whose outside scripts were blocked -----------------------------------------------------------
async def test_blocked_pixels_do_not_stop_scenarios_without_a_scope(core, site, tmp_path):
    _, url = site
    detail = await run(core, url, [OPEN, MOBILE], folder_with(tmp_path))
    results = by_name(detail)
    for name in ("Widget opens", "Mobile panel"):
        assert results[name]["status"] == "passed", results[name]["error"]
        assert all(s["status"] == "passed" for s in results[name]["steps"]), results[name]["steps"]
    pixels = [i for i in detail["issues"] if "not implemented" in i["title"]]
    assert {re.search(r"(rdt|snaptr)", i["title"]).group(1) for i in pixels} == {"rdt", "snaptr"}, pixels
    for issue in pixels:
        assert issue["origin"] == "third_party", issue
        assert "Possibly caused by the blocked request to" in issue["description"], issue["description"]
        assert issue["details"]["source_root"].endswith(("/wp-content/plugins/reddit-pixel",
                                                         "/wp-content/plugins/snap-pixel"))
    blocked = {b["host"]: b for b in detail["summary"]["blocked"]}
    assert blocked["pixel.leanqa-guard.test"].get("related") and blocked["snap.leanqa-guard.test"].get("related")
    report = run_report(core, detail["id"], "http://panel")
    assert "Blocked outside requests that may explain an error: " in report and "network" in report


async def test_a_plugin_that_throws_by_itself_is_reported_but_does_not_stop(core, site, tmp_path):
    _, url = site
    detail = await run(core, url, ["name: Slider\nsteps:\n  - goto: /slider/\n  - expect_text: Photos\n"],
                       folder_with(tmp_path))
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]
    issue = next(i for i in detail["issues"] if "Uncaught JavaScript exception" in i["title"])
    assert issue["origin"] == "own" and issue["details"].get("soft"), issue
    assert "/wp-content/plugins/broken-slider" in issue["description"] and "scope.scripts" in issue["description"]
    # the start page's pixels were blocked before the scenario, with no error tied to them: one short line
    assert "may explain an error" not in run_report(core, detail["id"], "http://panel")


async def test_a_declared_scope_still_decides(core, site, tmp_path):
    """With scope.scripts naming the slider, its crash is the project's own and fails the step, as before."""
    _, url = site
    folder = folder_with(tmp_path, "scope:\n  scripts: [/wp-content/plugins/broken-slider/]\n")
    detail = await run(core, url, ["name: Slider\nsteps:\n  - goto: /slider/\n  - expect_text: Photos\n"], folder)
    assert detail["results"][0]["status"] == "failed"
    assert "the page crashed" in detail["results"][0]["error"]


def test_blocks_unrelated_to_an_error_get_one_short_line():
    guard = NetworkGuard("http://127.0.0.1:1")
    guard.note("https://stats.example.com/a.js", "script", "http://127.0.0.1:1/x")
    guard.note("https://fonts.example.com/f.woff", "font", "http://127.0.0.1:1/x")
    assert guard.cause_note("http://127.0.0.1:1/other") == ""  # another page
    assert guard.cause_note("http://127.0.0.1:1/x").startswith("possibly caused by the blocked request to "
                                                               "stats.example.com")
    assert [b["host"] for b in guard.summary() if b.get("related")] == ["stats.example.com"]
    from leanqa.mcp.server import _blocked_lines

    quiet = _blocked_lines({}, {"blocked": [{"host": "pixel.wp.com", "count": 4, "types": [], "example": ""}]})
    assert quiet == ["Blocked outside requests: 4 to 1 host (no error followed them; list in summary.blocked)."]


# --- 3. commands and a table of values -----------------------------------------------------------------------------
async def test_each_row_sets_a_value_with_a_command_then_checks_the_widget(core, site, tmp_path):
    module, url = site
    folder = folder_with(tmp_path, "commands: {allow: true}\n")
    module.STATE["mode_file"] = str(folder / "mode.txt")
    text = """name: Theme
each: [{mode: dark}, {mode: light}]
setup:
  - command: "printf '%s' ${mode} > mode.txt"
steps:
  - goto: /hello-world/
  - click: {css: .launcher}
  - expect_text: "Theme: ${mode}"
  - command: {run: "cat mode.txt", save: written}
  - request: {path: /wp-json/chatomatic/v1/session, expect_json: {mode: "${written}"}}
teardown:
  - command: rm -f mode.txt
"""
    detail = await run(core, url, [text], folder)
    results = by_name(detail)
    assert set(results) == {"Theme [mode=dark]", "Theme [mode=light]"}, list(results)
    for result in results.values():
        assert result["status"] == "passed", result["error"]
    steps = results["Theme [mode=dark]"]["steps"]
    assert steps[0]["label"].startswith("setup: command") and steps[0]["command"]["exit"] == 0
    assert steps[-1]["label"] == "teardown: command rm -f mode.txt" and steps[-1]["status"] == "passed"
    assert "→ exit 0" in steps[4]["note"] and steps[4]["command"]["output"] == "dark", steps[4]
    assert not (folder / "mode.txt").exists()


async def test_a_failing_command_shows_its_exit_code_and_output_and_teardown_still_runs(core, site, tmp_path):
    _, url = site
    folder = folder_with(tmp_path, "commands: {allow: true}\n")
    text = ("name: Broken\nsteps:\n  - command: \"echo 'Error: option missing'; exit 3\"\n  - goto: /hello-world/\n"
            "teardown:\n  - command: touch cleaned.txt\n")
    detail = await run(core, url, [text], folder)
    result = detail["results"][0]
    assert result["status"] == "failed"
    assert "exited with 3, expected 0" in result["error"] and "Error: option missing" in result["error"]
    assert result["steps"][0]["command"] == {"run": "echo 'Error: option missing'; exit 3", "exit": 3,
                                             "output": "Error: option missing"}
    assert [s["status"] for s in result["steps"]] == ["failed", "not_reached", "passed"]
    assert (folder / "cleaned.txt").exists()


async def test_a_command_is_not_run_unless_allowed(core, site, tmp_path):
    _, url = site
    folder = folder_with(tmp_path)  # unattended, commands not declared
    detail = await run(core, url, ["name: Not allowed\nsteps:\n  - command: touch ran.txt\n"], folder)
    assert detail["results"][0]["status"] == "failed"
    assert "commands: {allow: true}" in detail["results"][0]["error"]
    assert not (folder / "ran.txt").exists()


# --- 4. long waits -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("step", "message"), [
    ("wait: abc", "wait needs milliseconds"),
    ("wait: 200000", "it takes 0 to 120000 ms"),
    ("wait_until: {text: a, timeout_ms: 400000}", "it takes 0 to 300000 ms"),
    ("wait_until: {text: a, url: /b}", "exactly one of text, no_text, url, target"),
    ("request: {method: POST, path: /a, retry_until: {status: 200}}", "add resend: true"),
    ("command: {run: ls, retries: 2}", "command does not know retries"),
])
def test_long_waits_and_commands_are_checked_before_the_run(step, message):
    with pytest.raises(ScenarioError, match=re.escape(message)):
        Scenario.from_yaml(f"name: x\nsteps:\n  - {step}\n")


def test_a_misspelt_scenario_key_is_refused():
    with pytest.raises(ScenarioError, match="did you mean teardown"):
        Scenario.from_yaml("name: x\nsteps:\n  - goto: /\nteardwon:\n  - goto: /\n")
    Scenario.from_yaml("name: x\nwhy: a model's note\nsteps:\n  - goto: /\n")  # other extra keys are left alone


async def test_wait_until_and_retry_until_wait_for_what_comes_later(core, site):
    module, url = site
    module.STATE["status_calls"] = 0
    text = """name: Later
steps:
  - goto: /delayed/
  - wait: 0
  - wait_until: {text: Chat ended, timeout_ms: 10000}
  - request: {path: /wp-json/chatomatic/v1/status, retry_until: {json: {state: sent}, timeout_ms: 10000, every_ms: 300}}
"""
    detail = await run(core, url, [text])
    result = detail["results"][0]
    assert result["status"] == "passed", result["error"]
    assert result["steps"][2]["note"].startswith("the text “Chat ended” after "), result["steps"][2]
    assert "true after 3 tries" in result["steps"][3]["note"], result["steps"][3]


async def test_wait_until_says_how_long_it_waited(core, site):
    _, url = site
    detail = await run(core, url, ["name: Never\nsteps:\n  - goto: /delayed/\n"
                                   "  - wait_until: {text: Agent joined, timeout_ms: 1200}\n"])
    assert "waited 1.2s for the text “Agent joined” to show" in detail["results"][0]["error"]


def test_export_keeps_setup_teardown_and_wait_until():
    scenario = Scenario.from_yaml("name: X\nsetup:\n  - goto: /a\nsteps:\n  - wait_until: {text: Done, timeout_ms: 5000}\n"
                                  "teardown:\n  - command: echo hi\n")
    code = to_pytest([scenario], "http://x")
    assert "page.goto(BASE_URL + '/a')" in code and "to_be_visible(timeout=5000)" in code
    assert "# LeanQA smart step with no Playwright equivalent: command" in code
    assert run_json  # imported for the JSON shape used above
