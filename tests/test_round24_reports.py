"""Round 24, reports: status codes per load stage, and a ready command when LeanQA is not registered.

10. get_load_stats shows the status codes of each stage (finished) and of the stage in progress (live).
12. doctor and connect print the complete command to paste when the CLI agent has no LeanQA entry.
"""

from __future__ import annotations

import json
import logging
import shlex
from pathlib import Path
from typing import Any

import pytest

from leanqa import agents, doctor
from leanqa.core import LeanQA
from leanqa.doctor import agent_checks, render
from leanqa.load.engine import LoadTest
from leanqa.load.model import LoadSpec, Target
from leanqa.mcp.server import agent_connect, live_load_lines, load_lines

HOST, PORT = "127.0.0.1", 7878
CLI_LABEL = agents.BY_ID[agents.CLI_AGENT_ID].label


def ready_command(port: int = PORT) -> str:
    """The line a person pastes, built from the same constants the product uses."""
    return shlex.join(agents.cli_agent_add_command(agents.mcp_url(HOST, port), "user"))


# --- 10. status codes per stage -------------------------------------------------------------------------------------
def stage(index: int, statuses: dict[str, int]) -> dict[str, Any]:
    return {"index": index, "users": 10 * index, "rps": 12.5, "p95_ms": 40.0, "error_rate": 0.01, "limited": 0,
            "statuses": statuses}


def finished(*stages: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "stress", "total": {"requests": 100, "users": 20, "rps": 5, "p50_ms": 1, "p95_ms": 2, "p99_ms": 3,
                                        "error_rate": 0.0}, "stages": list(stages)}


def test_a_finished_stage_lists_its_status_codes_sorted_by_code():
    lines = load_lines(finished(stage(1, {"503": 2, "200": 1840, "409": 35})), "r1", full=True)
    line = next(item for item in lines if item.startswith("- stage 1"))
    assert line.endswith("answers: 200×1840, 409×35, 503×2"), line
    assert "10 visitors, 12.5 req/s, p95 40.0ms, 1.0% failed, 0 limited" in line  # the old text is kept


def test_codes_are_sorted_as_numbers_not_as_text():
    lines = load_lines(finished(stage(1, {"1000": 1, "200": 3, "99": 2})), "r1", full=True)
    assert next(item for item in lines if item.startswith("- stage 1")).endswith("answers: 99×2, 200×3, 1000×1")


def test_a_stage_without_answers_prints_no_empty_answers_text():
    for statuses in ({}, None):
        item = stage(2, {})
        item["statuses"] = statuses
        if statuses is None:
            del item["statuses"]
        lines = load_lines(finished(stage(1, {"200": 4}), item), "r1", full=True)
        first, second = (next(x for x in lines if x.startswith(f"- stage {n}")) for n in (1, 2))
        assert "answers: 200×4" in first
        assert "answers" not in second and second.endswith("0 limited"), second


def test_the_short_load_report_still_has_no_per_stage_lines():
    lines = load_lines(finished(stage(1, {"200": 4})), "r1")
    assert not any("answers" in item for item in lines)
    assert lines[-1] == "Per stage and over time: get_load_stats('r1')."


def started_test() -> LoadTest:
    spec = LoadSpec(kind="stress", users=4, duration_s=30, think_ms=0, targets=[Target(path="/x")])
    test = LoadTest(spec, "http://127.0.0.1:9", spec.plan(200, 1800), targets=spec.targets)
    test._enter_stage(0)
    return test


def test_the_live_numbers_carry_the_status_codes_of_the_stage_in_progress():
    test = started_test()
    for status in (200, 200, 409, 503):
        test.metrics.record(5.0, status)
    live = test.live()
    assert live["this_stage"]["statuses"] == {"200": 2, "409": 1, "503": 1}
    assert live["this_stage"]["requests"] == 4 and live["this_stage"]["index"] == 1
    assert live["total"]["statuses"] == {"200": 2, "409": 1, "503": 1}  # what was there stays
    assert {"last_10s", "point", "stage", "stages"} <= live.keys()
    json.dumps(live)  # it is sent to the panel and stored as JSON


def test_before_the_first_stage_the_live_numbers_have_no_stage_window():
    spec = LoadSpec(kind="stress", users=4, duration_s=30, think_ms=0, targets=[Target(path="/x")])
    test = LoadTest(spec, "http://127.0.0.1:9", spec.plan(200, 1800), targets=spec.targets)
    assert test.live()["this_stage"] is None


class FakeCore:
    def __init__(self, live: dict[str, Any]):
        self.live = live

    def load_stats(self, run_id: str) -> dict[str, Any]:
        return {"status": "running", "live": self.live}


def live_numbers(this_stage: dict[str, Any] | None) -> dict[str, Any]:
    window = {"rps": 3.0, "p95_ms": 9.0, "error_rate": 0.0, "limited": 0, "requests": 30}
    return {"kind": "stress", "stage": 2, "stages": 4, "users": 20, "manual_users": None, "elapsed_s": 12,
            "planned_s": 60, "paused": False, "last_10s": window, "total": {"requests": 30, "statuses": {"200": 30}},
            "broke": None, "this_stage": this_stage}


def test_the_live_view_prints_one_line_for_the_stage_in_progress_with_its_codes():
    this_stage = {"index": 2, "users": 20, "requests": 1877, "statuses": {"503": 2, "200": 1840, "409": 35}}
    lines = live_load_lines(FakeCore(live_numbers(this_stage)), "r1", full=True)
    stage_lines = [item for item in lines if item.startswith("Stage 2/4")]
    assert stage_lines == ["Stage 2/4 so far: 1877 requests, answers: 200×1840, 409×35, 503×2"]
    assert lines[0].startswith("LOAD: stress, stage 2/4") and lines[1].startswith("So far: ")
    assert lines[2] == stage_lines[0]  # right under the overall line it refines


def test_the_live_view_prints_no_stage_line_without_answers_or_in_the_short_form():
    quiet = {"index": 2, "users": 20, "requests": 0, "statuses": {}}
    for this_stage in (quiet, None):
        lines = live_load_lines(FakeCore(live_numbers(this_stage)), "r1", full=True)
        assert not any(item.startswith("Stage ") for item in lines)
        assert any(item.startswith("So far: 30 requests") for item in lines)  # the overall line is as before
    busy = {"index": 2, "users": 20, "requests": 5, "statuses": {"200": 5}}
    short = live_load_lines(FakeCore(live_numbers(busy)), "r1")
    assert len(short) == 1 and short[0].startswith("LOAD: stress, stage 2/4")


def test_an_older_live_record_without_the_stage_window_still_prints():
    numbers = live_numbers(None)
    del numbers["this_stage"]
    assert live_load_lines(FakeCore(numbers), "r1", full=True)[0].startswith("LOAD: stress")


# --- 12. a ready command when LeanQA is not registered --------------------------------------------------------------
def test_doctor_with_no_entry_anywhere_prints_the_complete_command_to_paste(tmp_path):
    text = render(agent_checks(HOST, PORT, tmp_path / "app", tmp_path / "home", in_server=True))
    assert "No agent config on this machine names 'leanqa'" in text and "leanqa install-mcp" in text
    fix = next(line for line in text.splitlines() if line.startswith("    fix: ") and "install-mcp" in line)
    assert ready_command() in fix
    assert fix.index("install-mcp") < fix.index(ready_command())  # the old sentence comes first


def test_the_command_is_the_users_scope_add_line_for_this_servers_address(tmp_path):
    line = doctor.ready_command("0.0.0.0", 7999)
    assert line == shlex.join(agents.cli_agent_add_command("http://127.0.0.1:7999/mcp", "user"))
    assert line.split()[0] == agents.CLI_AGENT_BINARY and "--scope user" in line and "http://127.0.0.1:7999/mcp" in line


def test_doctor_names_the_command_when_the_cli_agent_is_installed_but_has_no_entry(tmp_path, monkeypatch):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    (project / ".cursor").mkdir()
    (project / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"leanqa": {"url": agents.mcp_url(HOST, PORT)}}}))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/bin/tool" if name == agents.CLI_AGENT_BINARY else None)
    text = render(agent_checks(HOST, PORT, project, home, in_server=True))
    note = next(line for line in text.splitlines() if "is installed but has no LeanQA entry" in line)
    assert note.startswith("[note]") and CLI_LABEL in note
    fix = text.splitlines()[text.splitlines().index(note) + 1]
    assert f"leanqa install-mcp --client {agents.CLI_AGENT_ID}" in fix and ready_command() in fix


def test_doctor_prints_no_command_when_the_cli_agent_has_its_entry(tmp_path, monkeypatch):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    (home / agents.CLI_AGENT_USER_FILE).write_text(json.dumps({"mcpServers": {"leanqa": {
        "type": "http", "url": agents.mcp_url(HOST, PORT)}}}))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/bin/tool")
    text = render(agent_checks(HOST, PORT, project, home, in_server=True))
    assert agents.CLI_AGENT_BINARY + " mcp add" not in text and "is installed but has no" not in text


def test_doctor_logs_the_hint_it_gives(tmp_path, caplog):
    with caplog.at_level(logging.INFO, logger="leanqa.doctor"):
        agent_checks(HOST, PORT, tmp_path / "app", tmp_path / "home", in_server=True)
    assert any("not registered with" in r.getMessage() and ready_command() in r.getMessage() for r in caplog.records)


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def write_user_file(home: Path, data: dict[str, Any]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / agents.CLI_AGENT_USER_FILE).write_text(json.dumps(data))


async def connect(core: LeanQA, project: Path, home: Path) -> str:
    project.mkdir(exist_ok=True)
    return await agent_connect(core, project_path=str(project), capabilities=["read_code"], home=home)


async def test_connect_without_a_user_entry_adds_one_line_with_the_ready_command(core, tmp_path):
    reply = await connect(core, tmp_path / "app", tmp_path / "home")
    hint = [line for line in reply.splitlines() if "not registered" in line]
    assert len(hint) == 1 and ready_command(core.settings.port) in hint[0], reply
    assert CLI_LABEL in hint[0] and agents.CLI_AGENT_USER_FILE in hint[0]
    assert reply.splitlines()[-1].startswith("NEXT: ")  # the NEXT line stays last


async def test_connect_with_a_user_entry_is_unchanged(core, tmp_path):
    home = tmp_path / "home"
    write_user_file(home, {"mcpServers": {"leanqa": {"type": "http", "url": agents.mcp_url(HOST, PORT)}}})
    reply = await connect(core, tmp_path / "app", home)
    assert "not registered" not in reply and agents.CLI_AGENT_BINARY + " mcp add" not in reply
    assert reply.startswith("Connected to LeanQA")


async def test_connect_with_a_local_entry_for_this_folder_is_unchanged(core, tmp_path):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    write_user_file(home, {"projects": {str(project.resolve()): {"mcpServers": {"leanqa": {"type": "stdio",
                                                                                          "command": "leanqa"}}}}})
    assert "not registered" not in await connect(core, project, home)


async def test_connect_with_an_entry_in_the_folders_own_project_file_is_unchanged(core, tmp_path):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    home.mkdir(exist_ok=True)
    agents.install(agents.CLI_AGENT_ID, "project", project, home, agents.mcp_url(HOST, PORT))
    assert "not registered" not in await connect(core, project, home)


async def test_connect_with_an_entry_for_another_folder_only_still_gets_the_hint(core, tmp_path):
    home = tmp_path / "home"
    write_user_file(home, {"projects": {str(tmp_path / "elsewhere"): {"mcpServers": {"leanqa": {"command": "x"}}}}})
    assert "not registered" in await connect(core, tmp_path / "app", home)


async def test_connect_writes_a_log_line_when_it_gives_the_hint(core, tmp_path):
    await connect(core, tmp_path / "app", tmp_path / "home")
    log = (core.settings.home / "server.log").read_text()
    assert "connect: LeanQA is not registered with " + CLI_LABEL in log and "gave the command to paste" in log


async def test_connect_through_the_tool_reads_the_machines_home(core, tmp_path, monkeypatch):
    from leanqa.mcp.server import build_mcp

    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))
    project = tmp_path / "app"
    project.mkdir()
    answer = await build_mcp(core, "http://panel").call_tool("connect", {"project_path": str(project)})
    assert "not registered" in answer.content[0].text
