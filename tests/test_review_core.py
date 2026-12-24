"""Review fixes in the core: the load-test time limit, the run gate, the exported file, retries, boolean settings."""

from __future__ import annotations

import ast
import asyncio
from types import SimpleNamespace

import pytest

from leanqa.core import LeanQA, _RunGate
from leanqa.engine import browser as browser_module
from leanqa.engine import runner
from leanqa.load.engine import Controls, LoadTest
from leanqa.load.model import LoadSpec, Stage, Target
from leanqa.scenarios.export import to_pytest
from leanqa.scenarios.model import Scenario, Step

# --- B4: the load-test limit covers extensions -------------------------------------------------------------------


def test_an_extension_past_the_limit_is_cut_to_what_is_left():
    controls = Controls()
    change = controls.apply(extend_s=1e9, max_total_s=1800, planned_s=600)
    assert change["extend_s"] == 1200 and change["extend_s_asked"] == 1e9
    assert "1800" in change["extend_note"]
    assert 600 + controls.extended_total_s == 1800
    again = controls.apply(extend_s=30, max_total_s=1800, planned_s=600)  # nothing is left
    assert again["extend_s"] == 0 and controls.extended_total_s == 1200


def test_the_limit_holds_across_stages_and_a_small_extension_is_granted_in_full():
    controls = Controls()
    assert controls.apply(extend_s=60, max_total_s=1800, planned_s=1000)["extend_s"] == 60
    assert "extend_s_asked" not in controls.changes[-1]
    controls.extend_s = 0.0  # what the engine does when a stage ends: the cumulative count must not reset
    change = controls.apply(extend_s=900, max_total_s=1800, planned_s=1000)
    assert change["extend_s"] == 740 and controls.extended_total_s == 800


def test_adjust_load_uses_the_servers_duration_limit(settings, db):
    settings.load_max_duration_s = 100
    core = LeanQA(settings, db)
    stages = [Stage(users=1, duration_s=40), Stage(users=1, duration_s=40)]
    test = LoadTest(LoadSpec(), "http://x", stages, targets=[Target(path="/")])
    logged: list[str] = []
    core.contexts["r1"] = SimpleNamespace(load_test=test, log=lambda message, *a: logged.append(message))
    change = core.adjust_load("r1", extend_s=1e9)
    assert change["extend_s"] == 20 and test.controls.extend_s == 20
    assert any("cut to 20" in line for line in logged)
    assert core.adjust_load("r1", extend_s=5)["extend_s"] == 0


# --- B6: one gate for every run, whatever the settings did -------------------------------------------------------


async def _enter(gate: _RunGate, inside: list[str], name: str, release: asyncio.Event) -> None:
    async with gate:
        inside.append(name)
        await release.wait()


async def test_the_gate_counts_runs_inside_it_and_a_raised_limit_lets_a_waiting_run_in():
    limit = {"n": 2}
    gate = _RunGate(lambda: limit["n"])
    inside: list[str] = []
    releases = {name: asyncio.Event() for name in "abc"}
    tasks = [asyncio.create_task(_enter(gate, inside, name, releases[name])) for name in "abc"]
    await asyncio.sleep(0.05)
    assert inside == ["a", "b"] and gate.active == 2 and gate.waiting == 1
    limit["n"] = 3  # the panel raised the limit: the waiting run does not need a restart
    gate.wake()
    await asyncio.sleep(0.05)
    assert inside == ["a", "b", "c"] and gate.active == 3
    for event in releases.values():
        event.set()
    await asyncio.gather(*tasks)
    assert gate.active == 0


async def test_a_lowered_limit_takes_effect_as_runs_finish_and_cancels_nothing():
    limit = {"n": 2}
    gate = _RunGate(lambda: limit["n"])
    inside: list[str] = []
    releases = {name: asyncio.Event() for name in "abc"}
    first = [asyncio.create_task(_enter(gate, inside, n, releases[n])) for n in "ab"]
    await asyncio.sleep(0.05)
    limit["n"] = 1
    gate.wake()
    waiting = asyncio.create_task(_enter(gate, inside, "c", releases["c"]))
    await asyncio.sleep(0.05)
    assert gate.active == 2 and not any(t.done() for t in first)  # both keep running
    releases["a"].set()
    await asyncio.sleep(0.05)
    assert inside == ["a", "b"] and gate.active == 1  # still at the new limit: c keeps waiting
    releases["b"].set()
    await asyncio.sleep(0.05)
    assert inside == ["a", "b", "c"]
    releases["c"].set()
    await asyncio.gather(*first, waiting)


async def test_a_waiting_run_that_is_cancelled_leaves_the_gate_usable():
    gate = _RunGate(lambda: 1)
    inside: list[str] = []
    release = {"a": asyncio.Event(), "c": asyncio.Event(), "b": asyncio.Event()}
    a = asyncio.create_task(_enter(gate, inside, "a", release["a"]))
    await asyncio.sleep(0.02)
    b = asyncio.create_task(_enter(gate, inside, "b", release["b"]))
    c = asyncio.create_task(_enter(gate, inside, "c", release["c"]))
    await asyncio.sleep(0.02)
    b.cancel()
    release["a"].set()
    await asyncio.sleep(0.05)
    assert inside == ["a", "c"] and gate.active == 1
    release["c"].set()
    await asyncio.gather(a, c)
    assert gate.active == 0


async def test_saving_settings_keeps_the_gate_and_its_count(settings, db):
    settings.max_parallel = 2
    core = LeanQA(settings, db)
    gate = core._gate
    releases = {name: asyncio.Event() for name in "abc"}
    inside: list[str] = []
    tasks = [asyncio.create_task(_enter(gate, inside, n, releases[n])) for n in "ab"]
    await asyncio.sleep(0.05)
    core.update_settings({"headless": True})  # any save from the panel
    assert core._gate is gate and gate.active == 2
    third = asyncio.create_task(_enter(core._gate, inside, "c", releases["c"]))
    await asyncio.sleep(0.05)
    assert inside == ["a", "b"]  # the third run waits
    core.update_settings({"max_parallel": 3})
    await asyncio.sleep(0.05)
    assert inside == ["a", "b", "c"]
    for event in releases.values():
        event.set()
    await asyncio.gather(*tasks, third)


# --- B7: scenario text is never code in the exported file ------------------------------------------------------


def _imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add(node.module or "")
    return found


def test_a_newline_in_a_name_or_a_label_does_not_become_code():
    evil = "Checkout\nimport os\nos.system('x')"
    scenario = Scenario(name=evil, steps=[
        Step(action="crawl", value={"label": evil}), Step(action="ask_agent", value=evil),
        Step(action="expect_no_failures", value={"paths": ["/a\nimport os"]}),
        Step(action="reload_keeps", value={"targets": ["x\r\nimport os"]}),
    ])
    code = to_pytest([scenario], "http://x")
    tree = ast.parse(code)
    compile(code, "exported.py", "exec")
    assert _imports(tree) == {"re", "playwright.sync_api"}
    assert not any(line.strip().startswith(("import os", "os.system")) for line in code.splitlines())


def test_other_line_breaks_and_control_characters_are_flattened_too():
    scenario = Scenario(name="a import os\x0cimport sys\x00b", steps=[Step(action="goto", value="/")])
    code = to_pytest([scenario], "http://x")
    ast.parse(code)
    assert _imports(ast.parse(code)) == {"re", "playwright.sync_api"}
    assert "# a import os import sys b" in code


# --- B8: a deleted result is never counted -----------------------------------------------------------------------


async def test_a_retry_cut_short_by_a_cancel_counts_no_deleted_result(settings, db, demo_url, monkeypatch):
    core = LeanQA(settings, db)
    state = {"gone": False}

    async def fake_run_scenario(ctx, session, scenario_id, source, scenario, index, total):
        row = db.insert("results", {"run_id": ctx.run_id, "name": scenario.name, "status": "passed", "steps": []})
        state["gone"] = True  # the window was closed during the scenario ...
        ctx.cancelled.set()  # ... and the run is cancelled before the second attempt
        return {**row, "source": source, "status": "passed"}

    async def alive(self):
        return not state["gone"]

    monkeypatch.setattr(runner, "_run_scenario", fake_run_scenario)
    monkeypatch.setattr(browser_module.BrowserSession, "alive", alive)
    try:
        project = await core.create_project(base_url=demo_url)
        started = await core.start_run(project["id"], scenarios=[
            Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")])
        await core.wait_run(started["id"], timeout=120)
        detail = core.run_detail(started["id"])
        stored = {row["id"] for row in db.query("SELECT id FROM results WHERE run_id = ?", [started["id"]])}
        assert stored == set()  # the cut-short row was deleted
        assert detail["summary"]["scenarios"]["total"] == 0
    finally:
        await core.shutdown()


# --- B9: boolean settings sent as text ---------------------------------------------------------------------------


@pytest.mark.parametrize("sent,expected", [
    (True, True), (False, False), (1, True), (0, False),
    ("true", True), ("TRUE", True), ("1", True), ("yes", True), ("On", True),
    ("false", False), ("False", False), ("0", False), ("no", False), ("OFF", False), (" off ", False),
])
def test_a_boolean_setting_is_read_for_what_it_says(settings, db, sent, expected):
    core = LeanQA(settings, db)
    assert core.update_settings({"headless": sent})["headless"] is expected
    assert core.settings.headless is expected


@pytest.mark.parametrize("sent", ["maybe", "", 2, -1, None, 1.5, [], "nope"])
def test_a_boolean_setting_with_another_value_is_refused_and_not_stored(settings, db, sent):
    core = LeanQA(settings, db)
    before = core.settings.headless
    with pytest.raises(ValueError, match="headless"):
        core.update_settings({"headless": sent})
    assert core.settings.headless is before
