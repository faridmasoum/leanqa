"""Round-16 fixes, from three runs on a catering app:

1. A keyboard pass LeanQA adds beside the given scenarios opens their pages expecting the status they expect.
2. The build's assets fingerprint follows the bundler's manifest, so a rebuild is never "the same build".
3. A field on a wizard step that is not shown yet is named as such, with the click that shows it.
4. A text check a model wrote matches the same words in another order or format, else is "unverified".
"""

from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.engine import build as builds
from leanqa.engine.runner import result_cause
from leanqa.mcp.server import run_report
from leanqa.scenarios import scope as scoping
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round16" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2000}


@pytest.fixture(scope="module")
def served():
    spec = importlib.util.spec_from_file_location("round16_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module")
def site(served):
    return served[1]


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, *texts: str, project: dict | None = None, **options) -> dict:
    project = project or await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def result(detail: dict, prefix: str) -> dict:
    return next(r for r in detail["results"] if r["name"].startswith(prefix))


# --- 1. a generated visit expects what the caller expects ----------------------------------------------------------
GONE = "name: Retired page\nsteps:\n  - goto: {path: /gone, expect_status: 410}\n  - expect_text: This page is gone\n"


def test_generated_visits_carry_the_expected_status():
    given = [Scenario.from_yaml(GONE)]
    added = scoping.checks_beside_scenarios(["/gone/", "/order"], ["keyboard", "slow_network"], scenarios=given)
    gotos = [s.value for s in added[0].steps if s.action == "goto"]
    assert {"path": "/gone/", "expect_status": 410} in gotos
    assert "/order" in gotos  # a page the caller opened with no status stays a plain visit
    plain = scoping.checks_beside_scenarios(["/gone"], ["keyboard"])
    assert [s.value for s in plain[0].steps if s.action == "goto"] == ["/gone"]


def test_a_page_also_opened_plainly_may_answer_200_too():
    given = [Scenario.from_yaml(GONE), Scenario.from_yaml("name: Plain\nsteps:\n  - goto: /gone\n  - expect_text: x\n")]
    assert scoping.expected_statuses(given) == {"/gone": [200, 410]}


async def test_the_keyboard_pass_on_an_expected_410_passes(core, site):
    detail = await run(core, site, GONE, options={"scope": {"paths": ["/gone"], "checks": ["keyboard"]}})
    keyboard = result(detail, "Requested checks (keyboard)")
    assert keyboard["status"] == "passed", keyboard["error"]
    assert detail["status"] == "passed", [r["error"] for r in detail["results"]]


# --- 2. the build follows the manifest -----------------------------------------------------------------------------
async def test_a_rebuild_is_not_the_same_build(core, served):
    module, site = served
    project = await core.create_project(base_url=site, with_outline=False)
    home = "name: Home\nsteps:\n  - goto: /\n  - expect_text: Catering\n"
    first = await run(core, site, home, project=project)
    assert first["summary"]["build"]["assets_source"] == "manifest", first["summary"]["build"]
    module.STATE["manifest"]["resources/js/handoffCode.vue"]["file"] = "assets/handoffCode.kxSkSN9Z.js"
    second = await run(core, site, home, project=project)
    assert second["summary"]["build"]["assets"] != first["summary"]["build"]["assets"]
    assert second["build"]["same_as_previous"] is False
    assert "same build as the previous run" not in run_report(core, second["id"], "http://panel")
    third = await run(core, site, home, project=project)
    assert third["build"]["same_as_previous"] is True


def test_same_commit_with_a_new_bundle_is_another_build():
    a = {"git_commit": "abc", "git_dirty": True, "assets": "1111111111", "assets_source": "manifest"}
    assert not builds.same_build(a, {**a, "assets": "2222222222"})
    assert builds.same_build(a, dict(a))
    assert builds.same_build(a, {**a, "assets": "3333333333", "assets_source": "page"})  # an older run's record


def test_the_manifest_is_read_from_the_folder(tmp_path):
    (tmp_path / "public" / "build").mkdir(parents=True)
    (tmp_path / "public" / "build" / "manifest.json").write_text(json.dumps({"a.js": {"file": "a.1.js"}}))
    where, first = builds.manifest_on_disk(str(tmp_path))
    assert where.endswith("manifest.json") and first
    (tmp_path / "public" / "build" / "manifest.json").write_text(json.dumps({"a.js": {"file": "a.2.js"}}))
    assert builds.manifest_on_disk(str(tmp_path))[1] != first


# --- 3. a field on a step that is not shown yet --------------------------------------------------------------------
async def test_a_field_on_a_later_step_names_the_step_and_the_click(core, site):
    detail = await run(core, site, "name: Address\nsteps:\n  - goto: /order\n"
                                   "  - expect_value: {target: {css: '#address'}, value: 12 Main St}\n")
    failed = detail["results"][0]
    assert failed["status"] == "failed"
    assert "on a step that is not shown yet" in failed["error"] and "Delivery" in failed["error"], failed["error"]
    assert 'click: {role: button, name: "Next"}' in failed["error"], failed["error"]
    assert result_cause(failed) == "scenario"


async def test_after_the_click_the_field_is_checked(core, site):
    detail = await run(core, site, "name: Address\nsteps:\n  - goto: /order\n  - click: {role: button, name: Next}\n"
                                   "  - click: {role: button, name: Next}\n"
                                   "  - expect_value: {target: {css: '#address'}, value: 12 Main St}\n")
    assert detail["status"] == "passed", detail["results"][0]["error"]


async def test_a_field_hidden_for_another_reason_keeps_not_drawn(core, site):
    detail = await run(core, site, "name: Coupon\nsteps:\n  - goto: /order\n"
                                   "  - expect_value: {target: {css: '#coupon'}, value: SAVE}\n")
    error = detail["results"][0]["error"]
    assert "not drawn" in error and "step that is not shown" not in error, error


# --- 4. a model's text check ---------------------------------------------------------------------------------------
KEBAB = "name: {name}\ntags: [{tags}]\nsteps:\n  - goto: /summary\n  - expect_text: \"{text}\"\n"


async def test_a_model_check_matches_another_order_and_format(core, site):
    detail = await run(core, site, KEBAB.format(name="Planned", tags="ai", text="Chicken Kebab x40"))
    planned = detail["results"][0]
    assert planned["status"] == "passed", planned["error"]
    note = planned["steps"][-1].get("note") or ""
    assert "another order or format" in note and "40 × Chicken Kebab" in note, note


async def test_the_callers_own_check_is_never_loosened(core, site):
    detail = await run(core, site, KEBAB.format(name="Mine", tags="", text="Chicken Kebab x40"))
    mine = detail["results"][0]
    assert mine["status"] == "failed"
    assert "the same words in another order or format" in mine["error"] and "40 × Chicken Kebab" in mine["error"]


async def test_a_model_check_with_nothing_like_it_is_unverified(core, site):
    detail = await run(core, site, KEBAB.format(name="Guess", tags="ai", text="Lamb Shank x12"))
    guess = detail["results"][0]
    assert guess["status"] == "failed"
    assert guess["error"].split(": ", 1)[1].startswith("unverified expectation"), guess["error"]
    assert result_cause(guess) == "scenario"
