"""The MCP tools as a machine-readable contract (round 19): every parameter with a fixed set of values shows it in
the schema, loosely typed parameters say what they take, every tool has a title and honest hints, and a snapshot of
the tool list shows any change to it as a readable difference.

Regenerate the snapshot after a deliberate change to a tool, a parameter or a value list:
    LEANQA_UPDATE_SNAPSHOT=1 .venv/bin/pytest -q tests/test_round19.py -k snapshot
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from leanqa.core import LeanQA
from leanqa.load.model import KINDS
from leanqa.mcp import server as server_module
from leanqa.mcp.server import CAUSES, SEVERITY_ORDER, build_mcp
from leanqa.reports import render_report

SNAPSHOT = Path(__file__).parent / "fixtures" / "round19" / "tools.json"
UPDATE_VARIABLE = "LEANQA_UPDATE_SNAPSHOT"

DESTRUCTIVE_TOOLS = {"delete_project", "delete_scenario", "clear_baseline", "cancel_run"}

# Parameters whose values are a fixed set, with the values the code that consumes them accepts.
FIXED_SETS: dict[tuple[str, str], list[str]] = {
    ("list_issues", "severity"): ["", *SEVERITY_ORDER],
    ("list_issues", "min_severity"): ["", *SEVERITY_ORDER],
    ("list_issues", "origin"): ["own", "third_party", "site", "all"],
    ("list_issues", "format"): ["text", "json"],
    ("export_report", "format"): ["json", "xml", "junit", "junit.xml", "html"],
    ("set_failure_cause", "cause"): list(CAUSES),
    ("start_load_test", "kind"): list(KINDS),
    ("answer_run_setup", "signin"): ["", "skip", "ask"],
    ("test_website", "signin"): ["", "skip", "ask"],
}
# Open-ended in the code, so they stay plain text: list_issues.kind is compared to whatever kind an issue was filed
# under (checks file more kinds than the docstring names, and new ones appear), list_untested.reason is a prefix of
# free reason texts ("error: HTTP 500", "needs another role (not admin)", ...).
OPEN_ENDED = [("list_issues", "kind"), ("list_untested", "reason")]


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def enum_of(prop: dict[str, Any]) -> list[Any] | None:
    if "enum" in prop:
        return list(prop["enum"])
    for option in prop.get("anyOf", []):
        if "enum" in option:
            return list(option["enum"])
    return None


async def live_tools(core: LeanQA) -> list[Any]:
    return sorted(await build_mcp(core).list_tools(), key=lambda t: t.name)


def describe(tool: Any) -> dict[str, Any]:
    schema = tool.input_schema or {}
    properties = schema.get("properties", {})
    return {
        "name": tool.name,
        "parameters": sorted(properties),
        "required": sorted(schema.get("required", [])),
        "enums": {name: enum_of(prop) for name, prop in sorted(properties.items()) if enum_of(prop) is not None},
    }


def update_snapshot(tools: list[dict[str, Any]]) -> None:
    """Rewrite tests/fixtures/round19/tools.json from the live tool list (run with LEANQA_UPDATE_SNAPSHOT=1)."""
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(tools, indent=2, ensure_ascii=False) + "\n")


def differences(expected: list[dict[str, Any]], live: list[dict[str, Any]]) -> list[str]:
    want = {t["name"]: t for t in expected}
    have = {t["name"]: t for t in live}
    lines = [f"tool added: {name}" for name in sorted(have.keys() - want.keys())]
    lines += [f"tool removed: {name}" for name in sorted(want.keys() - have.keys())]
    for name in sorted(want.keys() & have.keys()):
        for key in ("parameters", "required"):
            gone = sorted(set(want[name][key]) - set(have[name][key]))
            new = sorted(set(have[name][key]) - set(want[name][key]))
            if gone or new:
                lines.append(f"{name}: {key} changed" + (f"; gone: {', '.join(gone)}" if gone else "")
                             + (f"; new: {', '.join(new)}" if new else ""))
        for param in sorted(want[name]["enums"].keys() | have[name]["enums"].keys()):
            before, after = want[name]["enums"].get(param), have[name]["enums"].get(param)
            if before != after:
                lines.append(f"{name}.{param}: values changed from {before} to {after}")
    return lines


async def test_the_tool_list_matches_the_snapshot(core):
    live = [describe(t) for t in await live_tools(core)]
    if os.environ.get(UPDATE_VARIABLE):
        update_snapshot(live)
        return
    assert SNAPSHOT.exists(), f"{SNAPSHOT} is missing; create it with {UPDATE_VARIABLE}=1 pytest tests/test_round19.py"
    expected = json.loads(SNAPSHOT.read_text())
    found = differences(expected, live)
    assert not found, (
        "The MCP tools differ from tests/fixtures/round19/tools.json:\n  - " + "\n  - ".join(found)
        + f"\nIf the change is intended, regenerate the snapshot with:\n  {UPDATE_VARIABLE}=1 .venv/bin/pytest -q "
          "tests/test_round19.py -k snapshot\nand commit the new file.")


def test_the_difference_report_names_what_changed():
    old = [{"name": "a", "parameters": ["x", "y"], "required": ["x"], "enums": {"y": ["1", "2"]}},
           {"name": "gone", "parameters": [], "required": [], "enums": {}}]
    new = [{"name": "a", "parameters": ["x", "z"], "required": [], "enums": {"y": ["1"]}},
           {"name": "fresh", "parameters": [], "required": [], "enums": {}}]
    text = "\n".join(differences(old, new))
    assert "tool added: fresh" in text and "tool removed: gone" in text
    assert "a: parameters changed; gone: y; new: z" in text and "a: required changed; gone: x" in text
    assert "a.y: values changed from ['1', '2'] to ['1']" in text
    assert differences(old, old) == []


async def test_every_tool_has_a_title_and_honest_hints(core):
    for tool in await live_tools(core):
        assert tool.title and 2 <= len(tool.title.split()) <= 5, f"{tool.name}: title {tool.title!r}"
        hints = tool.annotations
        assert hints is not None, f"{tool.name} has no annotations"
        assert hints.open_world_hint is not None, f"{tool.name}: say whether it reaches outside LeanQA"
        if hints.read_only_hint:
            assert not hints.destructive_hint, f"{tool.name} is marked read-only and destructive"
            assert not hints.idempotent_hint, f"{tool.name}: idempotent says nothing for a read-only tool"
        else:
            assert hints.destructive_hint is not None, f"{tool.name}: say whether it is destructive"


async def test_the_four_destructive_tools_say_so(core):
    tools = {t.name: t for t in await live_tools(core)}
    assert {n for n, t in tools.items() if t.annotations.destructive_hint} == DESTRUCTIVE_TOOLS
    for name in DESTRUCTIVE_TOOLS:
        assert not tools[name].annotations.read_only_hint
    for name in ("test_website", "run_project", "start_load_test"):
        assert tools[name].annotations.open_world_hint is True, name
        assert not tools[name].annotations.read_only_hint, name
    for name in ("get_run", "wait_run", "list_issues", "get_issue", "doctor", "validate_scenarios",
                 "get_scenario_format", "get_load_test_format", "get_project_file_format"):
        assert tools[name].annotations.read_only_hint is True, name


async def test_values_with_a_fixed_set_show_it_in_the_schema(core):
    tools = {t.name: t for t in await live_tools(core)}
    for (tool, param), values in FIXED_SETS.items():
        prop = tools[tool].input_schema["properties"][param]
        assert enum_of(prop) == values, f"{tool}.{param}: {enum_of(prop)} != {values}"
        if "default" in prop:
            assert prop["default"] in values, f"{tool}.{param}: default {prop['default']!r} is not in the set"
    for tool, param in OPEN_ENDED:
        prop = tools[tool].input_schema["properties"][param]
        assert enum_of(prop) is None and prop["type"] == "string", f"{tool}.{param} is open-ended"


async def test_loosely_typed_parameters_say_what_they_take(core):
    tools = {t.name: t for t in await live_tools(core)}
    for tool, param in (("test_website", "settings"), ("run_project", "settings"),
                        ("run_project", "changed_files"), ("run_project", "routes")):
        prop = tools[tool].input_schema["properties"][param]
        kinds = {o.get("type") for o in prop.get("anyOf", [])} | ({prop["type"]} if "type" in prop else set())
        assert kinds >= {"string", "null"} and kinds - {"string", "null"}, f"{tool}.{param}: {prop}"
        assert prop.get("default") is None
    assert {o.get("type") for o in tools["run_project"].input_schema["properties"]["settings"]["anyOf"]} \
        >= {"object", "string"}
    for param in ("changed_files", "routes"):
        options = tools["run_project"].input_schema["properties"][param]["anyOf"]
        assert {"type": "array", "items": {"type": "string"}} in options and {"type": "string"} in options


def test_the_value_lists_match_the_code_that_reads_them():
    from typing import get_args

    aliases = {"Severity": ["", *SEVERITY_ORDER], "FailureCause": list(CAUSES), "LoadKind": list(KINDS)}
    for name, values in aliases.items():
        assert list(get_args(getattr(server_module, name))) == values, name
    assert list(get_args(server_module.IssueFormat)) == ["text", "json"]
    assert list(get_args(server_module.Origin)) == ["own", "third_party", "site", "all"]
    assert list(get_args(server_module.SigninSetup)) == ["", "skip", "ask"]

    class Run:  # the smallest run render_report can turn into JUnit
        def run_detail(self, run_id: str) -> dict[str, Any]:
            return {"results": [], "issues": [], "summary": {}, "project": {}}

    for fmt in get_args(server_module.ReportFormat):
        if fmt in ("xml", "junit", "junit.xml"):
            assert render_report(Run(), "r", fmt)[1] == "application/xml"  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        render_report(Run(), "r", "pdf")  # type: ignore[arg-type]


async def test_a_value_outside_the_set_starts_nothing_and_changes_nothing(core, settings):
    project = await core.create_project(base_url="http://127.0.0.1:9")
    server = build_mcp(core)
    before = core.db.query("SELECT id FROM runs")

    with pytest.raises(ToolError, match="kind"):
        await server.call_tool("start_load_test", {"project_id": project["id"], "kind": "chaos"})
    with pytest.raises(ToolError, match="format"):
        await server.call_tool("export_report", {"run_id": "r1", "format": "pdf"})
    with pytest.raises(ToolError, match="cause"):
        await server.call_tool("set_failure_cause", {"run_id": "r1", "scenario": "s", "cause": "bad luck"})
    with pytest.raises(ToolError, match="severity"):
        await server.call_tool("list_issues", {"run_id": "r1", "severity": "urgent"})

    assert core.db.query("SELECT id FROM runs") == before == []
    assert not (settings.artifacts_dir / "r1").exists()
    assert core.active_runs() == []


# --- every report reads one way; `leanqa wait` tells waiting apart from a problem --------------------------------

async def test_a_finished_report_has_a_state_and_always_a_next_step(core, demo_url):
    from leanqa.scenarios.model import Scenario

    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Home\nsteps:\n  - goto: /\n  - expect_visible: body\n")])
    await core.wait_run(started["id"], timeout=120)
    report = server_module.run_report(core, started["id"], "http://panel")
    lines = report.splitlines()
    for prefix in ("STATE:", "NEXT:"):  # PROGRESS belongs to a run that is still going
        assert sum(line.startswith(prefix) for line in lines) == 1, (prefix, report)
    assert "STATE: done" in lines
    assert not any(line.startswith("PROGRESS:") for line in lines), report


@pytest.mark.parametrize("status, failed, says", [
    ("interrupted", False, "resume_run('r1')"),
    ("error", False, "resume_run('r1')"),
    ("cancelled", False, "cancelled"),
    ("failed", True, "failed scenarios above"),
    ("failed", False, "list_issues('r1', min_severity='high')"),
    ("passed", False, "get_coverage('r1')"),
    ("incomplete", False, "get_coverage('r1')"),
])
def test_a_finished_run_always_names_a_next_step(status, failed, says):
    line = server_module._next_when_finished("r1", status, failed)
    assert line.startswith("NEXT: ") and says in line, line


@pytest.mark.parametrize("report, code", [
    ("Run r1: PASSED in 3s\nSTATE: done\nNEXT: nothing to fix.", 0),
    ("Run r1: FAILED (1 scenario failed)\nSTATE: done", 1),
    ("Run r1: CANCELLED\nSTATE: done", 1),
    ("Run r1: WAITING_AGENT\nSTATE: needs_agent", 2),
    ("Run r1: WAITING_PERMISSION\nSTATE: needs_user", 2),
    ("Run r1: PAUSED\nSTATE: paused\nPAUSED BY: a person", 2),  # was 1: a pause read as a problem
    ("Run r1: RUNNING\nSTATE: running", 3),
    ("Run r1: INTERRUPTED\nSTATE: interrupted", 5),
    ("Run r1: INCOMPLETE in 3s\nSTATE: done", 6),  # was 1: no app defect, some scenarios not judged
])
def test_the_wait_command_tells_waiting_and_incomplete_apart_from_problems(report, code):
    from leanqa.cli import wait_exit_code

    assert wait_exit_code(report) == code


# --- every failed call ends in CODE and NEXT ------------------------------------------------------------------------

BAD_YAML = "name: Broken\nsteps:\n  - nonsense_step: 1\n"
GOOD_YAML = "name: Home\nsteps:\n  - goto: /\n  - expect_visible: body\n"


async def failing_world(core: LeanQA) -> dict[str, str]:
    """A project with one saved scenario and one finished run (a row, no browser) to call the tools against."""
    project = await core.create_project(base_url="http://127.0.0.1:9")
    scenario = core.save_scenario(project["id"], GOOD_YAML, source="agent")
    run = core.db.insert("runs", {"project_id": project["id"], "status": "passed"})
    remote = await core.create_project(base_url="http://app.example.com")
    return {"project": project["id"], "scenario": scenario["id"], "run": run["id"], "remote": remote["id"]}


def reply_text(result: Any) -> str:
    """The text a tool answered: str(result) would show its line breaks as \\n."""
    return "".join(part.text for part in result.content if getattr(part, "text", None)) or str(result)


def closing_lines(text: str, prefix: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(prefix)]


# tool, arguments (ids as {project}, {scenario}, {run} are filled in), code, a fragment of the existing wording
FAILURES: list[tuple[str, dict[str, Any], str, str]] = [
    ("test_website", {"url": "localhost:3000"}, "invalid_argument", "Give the URL where the app is running"),
    ("test_website", {"url": ""}, "missing_argument", "Give the URL where the app is running"),
    ("test_website", {"url": "http://127.0.0.1:9", "scenarios": BAD_YAML}, "invalid_scenario",
     "The scenarios are not valid"),
    ("test_website", {"url": "http://127.0.0.1:9", "checks": ["nonsense"]}, "invalid_argument",
     "Nothing was started"),
    ("test_website", {"url": "http://127.0.0.1:9", "signin": "maybe"}, "invalid_argument", "Nothing was started"),
    ("test_website", {"url": "http://127.0.0.1:9", "goal": "run only these scenarios"}, "missing_argument",
     "the goal asks to run only scenarios"),
    ("test_website", {"url": "http://127.0.0.1:9", "project_path": "/no/such/folder/anywhere"},
     "invalid_argument", "folder not found"),
    ("connect", {}, "missing_argument", "Give project_path (the source folder)"),
    ("connect", {"url": "localhost:3000"}, "invalid_argument", "The url needs http:// or https://"),
    ("set_project_context", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("set_project_context", {"project_id": "{project}", "base_url": "localhost"}, "invalid_argument",
     "base_url needs http:// or https://."),
    ("set_project_context", {"project_id": "{project}"}, "missing_argument", "Nothing to save"),
    ("set_project_context", {"project_id": "{project}", "start_command": "rm -rf / ; echo hi"},
     "needs_user_consent", "start_command was not saved"),
    ("wait_run", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("get_run", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("list_issues", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("list_issues", {"run_id": "nope", "format": "json"}, "not_found", "run nope does not exist"),
    ("get_issue", {"issue_id": "#zzz"}, "not_found", "Issue not found."),
    ("get_issue", {"issue_id": "#zzz", "run_id": "{run}"}, "not_found", "Issue not found in run"),
    ("get_issue", {}, "missing_argument", "Give issue_id, as the run report shows it"),
    ("answer_request", {"request_id": "nope", "answer": "x"}, "not_found", "request not found"),
    ("answer_question", {"question_id": "nope", "answer": "x"}, "not_found", "request not found"),
    ("answer_requests", {"answers": []}, "missing_argument", "Give at least one answer."),
    ("answer_requests", {"answers": [{"request_id": "nope", "answer": "x"}, {"request_id": "also", "answer": "y"}]},
     "not_found", "#nope: request not found"),
    ("answer_permission", {}, "missing_argument", "Nothing recorded: answer_permission needs permission_id"),
    ("answer_permission", {"permission_id": "nope", "allow": True}, "not_found",
     "Nothing recorded for PERMISSION #nope"),
    ("answer_signin", {"request_id": "nope", "skip": True}, "wrong_state", "no longer waiting"),
    ("cancel_run", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("pause_run", {"run_id": "{run}"}, "wrong_state", "is not running"),
    ("resume_run", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("resume_run", {"run_id": "{run}"}, "wrong_state", "Nothing to resume"),
    ("answer_run_setup", {"run_id": "{run}", "start_app": False}, "wrong_state", "is not waiting for setup answers"),
    ("accept_baseline", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("accept_baseline", {"run_id": "{run}", "issue_ids": ["#zzz"]}, "not_found", "Accepted 0 issue(s)"),
    ("list_untested", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("analyze_project", {"path": "/no/such/folder/anywhere"}, "invalid_argument", "folder not found"),
    ("analyze_project", {"path": ""}, "missing_argument", "give a project folder, a URL, or both"),
    ("find_app_url", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("find_app_url", {"project_id": "{project}"}, "not_available", "this project has no folder to read"),
    ("list_scenarios", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("add_scenario", {"project_id": "{project}", "scenario_yaml": BAD_YAML}, "invalid_scenario", "Not saved:"),
    ("add_scenario", {"project_id": "nope", "scenario_yaml": GOOD_YAML}, "not_found",
     "Not saved: project nope does not exist"),
    ("run_project", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("run_project", {"project_id": "{project}", "checks": ["nonsense"]}, "invalid_argument", "nonsense"),
    ("run_project", {"project_id": "{project}", "settings": {"allow_destructive": True}}, "needs_user_consent",
     "needs the user's consent"),
    ("run_project", {"project_id": "{project}", "settings": {"nonsense_key": 1}}, "invalid_settings",
     "unknown setting"),
    ("start_load_test", {"project_id": "nope"}, "not_found", "Not started: project nope does not exist"),
    ("start_load_test", {"project_id": "{project}", "profile": "heavy"}, "invalid_argument",
     "Not started: no load profile"),
    ("start_load_test", {"project_id": "{project}", "users": -5}, "invalid_settings",
     "Not started: load test settings"),
    ("start_load_test", {"project_id": "{remote}"}, "needs_user_consent",
     "Not started: app.example.com is not on this machine or a private network"),
    ("start_load_test", {"project_id": "{project}", "paths": ["http://other.example/x"]}, "not_allowed",
     "is on another host than the project"),
    ("test_website", {"url": "http://127.0.0.1:9", "goal": "forms", "skip_checks": ["forms"]}, "nothing_to_do",
     "left out every check"),
    ("get_load_stats", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("get_load_stats", {"run_id": "{run}"}, "wrong_state", "is not a load test"),
    ("adjust_load", {"run_id": "{run}", "users": 5}, "wrong_state", "is not a load test that is running now"),
    ("get_run_summary", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("validate_scenarios", {"scenarios": BAD_YAML}, "invalid_scenario", "The scenarios are not valid"),
    ("validate_scenarios", {}, "missing_argument", "No scenarios given."),
    ("get_coverage", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("get_user_actions", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("get_settings", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("update_project_settings", {"project_id": "nope", "changes": {"headless": True}}, "not_found",
     "project nope does not exist"),
    ("update_project_settings", {"project_id": "{project}", "changes": {"nonsense_key": 1}}, "invalid_argument",
     "unknown setting"),
    ("update_project_settings", {"project_id": "{project}", "changes": {"max_clicks": "many"}}, "invalid_settings",
     "max_clicks"),
    ("update_project_settings", {"project_id": "{project}", "changes": {"allow_destructive": True}},
     "needs_user_consent", "Not changed: allow_destructive"),
    ("set_failure_cause", {"run_id": "nope", "scenario": "s", "cause": "app"}, "not_found",
     "Nothing changed: run nope does not exist"),
    ("set_failure_cause", {"run_id": "{run}", "scenario": "No such scenario", "cause": "scenario"}, "not_found",
     "Nothing changed: no failed scenario named"),
    ("export_report", {"run_id": "nope"}, "not_found", "run nope does not exist"),
    ("update_scenario", {"scenario_id": "nope", "enabled": False}, "not_found", "Scenario not found."),
    ("update_scenario", {"scenario_id": "{scenario}"}, "missing_argument", "Nothing to change"),
    ("update_scenario", {"scenario_id": "{scenario}", "scenario_yaml": BAD_YAML}, "invalid_scenario", "Not saved:"),
    ("delete_scenario", {"scenario_id": "nope"}, "not_found", "Scenario not found."),
    ("delete_project", {"project_id": "nope"}, "not_found", "Project not found."),
    ("clear_baseline", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("suggest_scenarios", {"project_id": "nope"}, "not_found", "project nope does not exist"),
    ("suggest_scenarios", {"project_id": "{project}"}, "not_available", "no text model is configured"),
]


async def failure_reply(core: LeanQA, ids: dict[str, str], tool: str, args: dict[str, Any]) -> str:
    filled = {k: (v.format(**ids) if isinstance(v, str) and v.startswith("{") and v.endswith("}") else v)
              for k, v in args.items()}
    return reply_text(await build_mcp(core).call_tool(tool, filled))


@pytest.mark.parametrize("tool, args, code, wording", FAILURES, ids=[f"{t}-{c}-{i}" for i, (t, _, c, _) in
                                                                      enumerate(FAILURES)])
async def test_a_failed_call_says_what_went_wrong_and_what_to_call_next(core, tool, args, code, wording):
    from leanqa.mcp.server import FAILURE_CODES

    ids = await failing_world(core)
    text = await failure_reply(core, ids, tool, args)
    assert wording in text, text
    codes, nexts = closing_lines(text, "CODE: "), closing_lines(text, "NEXT: ")
    assert len(codes) == 1 and len(nexts) == 1, text
    assert codes[0] == f"CODE: {code}" and code in FAILURE_CODES, text


def test_the_failure_codes_are_a_short_fixed_list():
    from leanqa.mcp.server import FAILURE_CODES

    assert 0 < len(FAILURE_CODES) < 14
    assert all(re.fullmatch(r"[a-z]+(_[a-z]+)*", code) and meaning for code, meaning in FAILURE_CODES.items())
    used = {code for _, _, code, _ in FAILURES}
    assert used <= set(FAILURE_CODES) and set(FAILURE_CODES) == used, sorted(set(FAILURE_CODES) ^ used)


async def test_the_next_line_of_a_failure_names_real_tools_and_arguments(core):
    tools = {t.name: set((t.input_schema or {}).get("properties", {})) for t in await build_mcp(core).list_tools()}
    ids = await failing_world(core)
    seen = 0
    for tool, args, _, _ in FAILURES:
        text = await failure_reply(core, ids, tool, args)
        for line in closing_lines(text, "NEXT: "):
            for name, call_args in re.findall(r"(?<![.\w])([a-z_]+)\(([^()]*)\)", line):
                assert name in tools, (tool, line)
                seen += 1
                for arg in re.findall(r"(?:^|,\s*)([a-z_]+)=", call_args):
                    assert arg in tools[name], (tool, line, arg)
    assert seen > 40


async def test_a_success_and_a_run_report_have_no_code_line(core, demo_url):
    ids = await failing_world(core)
    server = build_mcp(core)
    for tool, args in (("list_projects", {}), ("list_scenarios", {"project_id": ids["project"]}),
                       ("get_settings", {"project_id": ids["project"]}), ("get_scenario_format", {}),
                       ("validate_scenarios", {"scenarios": GOOD_YAML}), ("get_run", {"run_id": ids["run"]}),
                       ("list_issues", {"run_id": ids["run"]}), ("get_capabilities", {}),
                       ("add_scenario", {"project_id": ids["project"], "scenario_yaml": GOOD_YAML})):
        text = reply_text(await server.call_tool(tool, args))
        assert not closing_lines(text, "CODE: "), (tool, text)
    # a real run that finishes, and one that fails a scenario: the report is not a failure reply
    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    from leanqa.scenarios.model import Scenario

    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Missing\nsteps:\n  - goto: /\n  - expect_text: this text is nowhere\n")])
    await core.wait_run(started["id"], timeout=120)
    for tool in ("get_run", "wait_run"):
        text = reply_text(await server.call_tool(tool, {"run_id": started["id"]}))
        assert "FAILED" in text and not closing_lines(text, "CODE: "), text


def test_the_helper_adds_the_two_lines_and_never_a_second_next():
    from leanqa.mcp.server import failed

    plain = failed("Nothing here.", "not_found", "list_projects() shows the project ids.")
    assert plain == "Nothing here.\nCODE: not_found\nNEXT: list_projects() shows the project ids."
    with_next = failed("Not done.\nNEXT: wait_run('r1').", "wrong_state", "get_run(run_id='r1') shows it.")
    assert with_next == "Not done.\nNEXT: wait_run('r1').\nCODE: wrong_state"
    assert failed(plain, "not_found", "something else.") == plain  # never wrapped twice
    assert failed("Bad.\n", "invalid_argument", "fix it.") == "Bad.\nCODE: invalid_argument\nNEXT: fix it."


def test_the_helper_logs_the_code(caplog):
    import logging

    from leanqa.mcp.server import failed

    with caplog.at_level(logging.INFO, logger="leanqa.mcp"):
        failed("Bad.", "missing_argument", "fix it.")
    assert any("missing_argument" in record.getMessage() for record in caplog.records)


# --- only_changed narrows a run whose scenarios LeanQA planned itself ---------------------------------------------

async def _planned_names(core, monkeypatch, demo_url, **given) -> list[str]:
    import re

    from leanqa.analyzer import impact

    monkeypatch.setattr(impact, "routes_for_files", lambda path, analysis, changed: (["/about"], []))
    text = await server_module.delegate_test(core, url=demo_url, wait_seconds=0, changed_files=["about.html"],
                                             only_changed=True, **given)
    run_id = re.search(r"^Run (\w+):", text, re.M).group(1)
    names = core.run_detail(run_id)["options"]["scenarios"]
    core.cancel_run(run_id)
    await core.wait_run(run_id, timeout=60)
    return names


async def test_only_changed_replaces_the_plan_leanqa_wrote_itself(core, demo_url, monkeypatch):
    # was: the whole planned run (every page), because a generated plan counted as the caller's own scenarios
    names = await _planned_names(core, monkeypatch, demo_url, goal="everything")
    assert names and all(name.startswith("Changed pages") for name in names), names


async def test_only_changed_keeps_the_scenarios_the_caller_wrote(core, demo_url, monkeypatch):
    names = await _planned_names(core, monkeypatch, demo_url,
                                 scenarios="name: Mine\nsteps:\n  - goto: /\n  - expect_visible: body\n")
    assert "Mine" in names and not any(name.startswith("Changed pages") for name in names), names


async def test_a_load_test_says_when_the_visitor_count_was_cut(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    limit = core.settings.load_max_users
    reply = str(await build_mcp(core).call_tool("start_load_test", {
        "project_id": project["id"], "kind": "smoke", "users": limit + 50, "duration_s": 1, "wait_seconds": 30}))
    assert f"LIMIT: {limit + 50} visitors asked, {limit} is the most" in reply, reply[:400]


# --- the docs and the size of the descriptions --------------------------------------------------------------------

async def test_the_tool_table_in_the_docs_matches_the_schema(core):
    """docs/agents.md lists every tool with its real arguments, optional ones marked with `?`."""
    import re

    tools = {t.name: t.input_schema or {} for t in await build_mcp(core).list_tools()}
    text = (Path(__file__).parent.parent / "docs" / "agents.md").read_text()
    table = text[text.index("## Tools"):text.index("\n## ", text.index("## Tools") + 5)]
    rows = [line.split(" | ")[0] for line in table.splitlines() if line.startswith("| `")]
    documented: dict[str, list[str]] = {}
    for row in rows:
        for name, args in re.findall(r"`([a-z_]+)\(([^`]*)\)`", row):
            documented[name] = [a.strip() for a in args.split(",") if a.strip()]
    wrong = [f"{name}: no row" for name in tools if name not in documented]
    wrong += [f"{name}: not a tool" for name in documented if name not in tools]
    for name, args in documented.items():
        if name not in tools:
            continue
        required = set(tools[name].get("required", []))
        expected = {a + ("" if a in required else "?") for a in tools[name].get("properties", {})}
        if set(args) != expected:
            wrong.append(f"{name}: docs {sorted(set(args) - expected)} / schema {sorted(expected - set(args))}")
    assert not wrong, "\n".join(wrong)


DESCRIPTION_BUDGET = 18400  # characters over all tools; they are sent on every connection


async def test_the_tool_descriptions_stay_within_their_budget(core):
    """How-to text belongs in the guide (get_guide), not in descriptions every client pays for on every connection."""
    tools = await build_mcp(core).list_tools()
    total = sum(len(t.description or "") for t in tools)
    longest = max(tools, key=lambda t: len(t.description or ""))
    assert total <= DESCRIPTION_BUDGET, (total, longest.name, len(longest.description or ""))
