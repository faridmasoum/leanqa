"""Round 24, scenario checks: a target+value step refuses keys it does not know (expect_count with count: ran into
int(None)), and a scenario that ends on a request that checks its answer is not incomplete."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario, ScenarioError

FIXTURE = Path(__file__).parent / "fixtures" / "round24" / "scenarios_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round24_scenarios_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, text: str) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)])
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def refused(text: str) -> str:
    with pytest.raises(ScenarioError) as caught:
        Scenario.from_yaml(text)
    return str(caught.value)


def steps(*lines: str) -> str:
    return "name: Rows\nsteps:\n" + "".join(f"  - {line}\n" for line in lines)


# --- Fix 7: unknown keys on target + value steps ---------------------------------------------------------------------
def test_expect_count_with_count_instead_of_value_is_refused_and_names_value():
    message = refused(steps("goto: /", "expect_count: {target: {css: .row}, count: 3}"))
    assert "step 2" in message and "count" in message and "value" in message


@pytest.mark.parametrize("action", ["expect_count", "expect_value", "fill", "select", "upload"])
def test_every_target_and_value_step_refuses_a_key_it_does_not_know(action):
    message = refused(steps(f"{action}: {{target: {{css: .row}}, value: 1, extra: 2}}"))
    assert "extra" in message and "target, value" in message


def test_a_misspelt_value_key_gets_a_did_you_mean():
    message = refused(steps("fill: {target: {label: Name}, valu: Ada}"))
    assert "valu" in message and "did you mean value" in message


def test_expect_count_without_a_value_is_refused():
    assert "value" in refused(steps("expect_count: {target: {css: .row}}"))


@pytest.mark.parametrize("bad", ["-1", "2.5", "many", "true"])
def test_expect_count_wants_a_non_negative_whole_number(bad):
    assert "expect_count" in refused(steps(f"expect_count: {{target: {{css: .row}}, value: {bad}}}"))


def test_valid_target_and_value_steps_still_parse():
    scenario = Scenario.from_yaml(steps(
        "fill: {target: {label: Name}, value: Ada}", "select: {target: {label: Day}, value: Monday}",
        "expect_value: {target: {label: Name}, value: Ada}", "upload: {target: {label: File}, value: a.txt}",
        "{action: fill, target: {label: Name}, value: Ada, note: typed}"))
    assert [s.action for s in scenario.steps] == ["fill", "select", "expect_value", "upload", "fill"]
    assert scenario.steps[-1].note == "typed" and scenario.steps[0].value == "Ada"


def test_zero_is_a_valid_count_and_a_count_written_as_text_is_a_number():
    scenario = Scenario.from_yaml(steps("expect_count: {target: {css: .row}, value: 0}",
                                        "expect_count: {target: {css: .row}, value: '3'}"))
    assert [s.value for s in scenario.steps] == [0, 3]
    assert scenario.steps[0].to_raw() == {"expect_count": {"target": {"css": ".row"}, "value": 0}}


async def test_expect_count_with_a_missing_value_fails_the_step_plainly(core, site, monkeypatch):
    """A step built without a value (not through the parser) fails with a message, never TypeError."""
    from leanqa.scenarios.model import Step, Target

    scenario = Scenario.from_yaml(steps("goto: /", "expect_count: {target: {css: .row}, value: 3}"))
    scenario.steps[1] = Step(action="expect_count", target=Target.parse({"css": ".row"}), value=None)
    project = await core.create_project(base_url=site, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=[scenario])
    await core.wait_run(started["id"], timeout=120)
    result = core.run_detail(started["id"])["results"][0]
    failed = next(s for s in result["steps"] if s["status"] == "failed")
    assert "needs a value" in failed["error"] and "TypeError" not in failed["error"]


async def test_expect_count_still_counts(core, site):
    detail = await run(core, site, steps("goto: /", "expect_count: {target: {css: .row}, value: 3}",
                                         "expect_count: {target: {css: .nothing}, value: 0}"))
    assert detail["results"][0]["status"] == "passed", detail["results"][0]


# --- Fix 8: a request that checks its answer is a check --------------------------------------------------------------
async def test_a_scenario_ending_on_a_request_with_expect_json_is_not_incomplete(core, site):
    detail = await run(core, site, steps("goto: /", "click: {css: '#go'}",
                                         "request: {path: /api/ping, expect_json: {ok: true}}"))
    result = detail["results"][0]
    assert result["status"] == "passed", result
    assert any("request" in c for c in result["checks"])


async def test_a_scenario_ending_on_a_request_with_expect_status_is_not_incomplete(core, site):
    detail = await run(core, site, steps("goto: /", "click: {css: '#go'}",
                                         "request: {path: /api/ping, expect_status: 200}"))
    assert detail["results"][0]["status"] == "passed", detail["results"][0]


async def test_a_request_that_checks_nothing_after_a_click_is_still_incomplete(core, site):
    detail = await run(core, site, steps("goto: /", "click: {css: '#go'}", "request: /api/ping"))
    result = detail["results"][0]
    assert result["status"] == "incomplete" and "no check after step 2" in result["error"], result


async def test_a_bare_click_at_the_end_is_still_incomplete(core, site):
    detail = await run(core, site, steps("goto: /", "click: {css: '#go'}"))
    assert detail["results"][0]["status"] == "incomplete"


async def test_a_failed_request_expectation_still_fails_the_scenario(core, site):
    detail = await run(core, site, steps("goto: /", "click: {css: '#go'}",
                                         "request: {path: /api/ping, expect_json: {ok: false}}"))
    assert detail["results"][0]["status"] == "failed"


def test_the_planner_keeps_a_journey_that_ends_on_a_request():
    from leanqa.scenarios.generator import UNCHECKED_ENDINGS

    assert "request" not in UNCHECKED_ENDINGS and "click" in UNCHECKED_ENDINGS


def test_a_count_given_as_a_saved_value_is_left_for_the_run_to_fill_in():
    # look-alike: "${rows}" is not a number yet; the runner fills it in (steps.expand) and then checks it
    step = Scenario.from_yaml(
        "name: Rows\nsteps:\n  - goto: /\n  - expect_count: {target: {css: li}, value: \"${rows}\"}\n").steps[1]
    assert step.value == "${rows}"
