"""Problems an agent found while testing a catering app (round 4): checks that passed on a similar element, YAML
and target errors, a fill that submitted a form, a failed step that hid the page crash, network findings that were
expected answers, ids that changed between identical runs, and report lines that disagreed."""

from __future__ import annotations

import importlib.util
import re
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.engine.checks.api import _secret_fields
from leanqa.engine.context import RunContext
from leanqa.mcp.server import run_report
from leanqa.scenarios.model import Scenario, ScenarioError, Step

FIXTURE = Path(__file__).parent / "fixtures" / "round4" / "server.py"


def _load():
    spec = importlib.util.spec_from_file_location("round4_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture(scope="module")
def site():
    module = _load()
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", module
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, *texts: str, settings: dict | None = None, project: dict | None = None,
              **options) -> dict:
    if project is None:
        project = await core.create_project(base_url=base)
        core.update_project(project["id"], {"settings": {"auto_audit": False, "step_timeout_ms": 2000,
                                                         **(settings or {})}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts], options=options)
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


def by_name(detail: dict) -> dict[str, dict]:
    return {r["name"]: r for r in detail["results"]}


# --- checks never pass on a similar element ---------------------------------------------------------------------

async def test_a_check_never_passes_on_a_similar_element(core, site):
    base, _ = site
    detail = await run(core, base, """
name: Wait for
steps:
  - goto: /order
  - wait_for: {text: "Cancel this order?"}
""", """
name: Visible
steps:
  - goto: /order
  - expect_visible: {role: heading, name: "Cancel this order?"}
""", """
name: Click heals
steps:
  - goto: /order
  - click: {role: button, name: "Edit order"}
  - expect_url: /order
""")
    results = by_name(detail)
    for name in ("Wait for", "Visible"):
        failed = results[name]
        assert failed["status"] == "failed", name
        assert "never matched by similarity" in failed["error"] and "Change this order" in failed["error"]
    assert results["Click heals"]["status"] == "passed", results["Click heals"]["error"]
    assert results["Click heals"]["steps"][1]["status"] == "healed"
    assert any(i["kind"] == "locator" and i["severity"] == "low" for i in detail["issues"])


async def test_a_remembered_heal_does_not_make_a_check_pass(core, site):
    base, _ = site
    project = await core.create_project(base_url=base)
    core.update_project(project["id"], {"settings": {"auto_audit": False, "step_timeout_ms": 2000}})
    text = 'name: Heal then check\nsteps:\n  - goto: /order\n  - click: {text: "Change this orders"}\n'
    first = await run(core, base, text, project=project)
    assert by_name(first)["Heal then check"]["steps"][1]["status"] == "healed"
    second = await run(core, base, 'name: Check\nsteps:\n  - goto: /order\n  - wait_for: {text: "Change this orders"}\n',
                       project=project)
    assert by_name(second)["Check"]["status"] == "failed"


# --- scenario text errors ----------------------------------------------------------------------------------------

def test_a_hash_that_cuts_a_line_is_named_on_that_line():
    text = "name: Refund\nsteps:\n  - goto: /a\n  - wait_for: {text: Refund due on #1042}\n  - click: Refund\n"
    with pytest.raises(ScenarioError) as err:
        Scenario.from_yaml(text)
    message = str(err.value)
    assert "line 4" in message and "starts a comment" in message
    assert message.splitlines()[1].strip() == "- wait_for: {text: Refund due on #1042}"


def test_selector_is_css_and_unknown_keys_get_a_suggestion():
    assert Step.parse({"wait_for": {"selector": "[data-test=x]"}}).target.css == "[data-test=x]"
    with pytest.raises(ValueError, match="did you mean label"):
        Step.parse({"click": {"lable": "Name"}})
    with pytest.raises(ValueError, match="same key"):
        Step.parse({"click": {"css": "#a", "selector": "#b"}})
    with pytest.raises(ValueError, match="did you mean expect_text"):
        Step.parse({"assert_text": "Hello"})


# --- fill does not submit a form --------------------------------------------------------------------------------

async def test_fill_does_not_press_enter_in_a_list_that_ignores_the_keyboard(core, site):
    base, module = site
    module.STATE["submitted"] = 0
    detail = await run(core, base, """
name: Search field
steps:
  - goto: /suggest
  - fill: {target: {label: Dish}, value: Pasta}
  - expect_url: /suggest
""")
    result = by_name(detail)["Search field"]
    assert result["status"] == "passed", result["error"]
    assert module.STATE["submitted"] == 0


# --- a failed step names the crash --------------------------------------------------------------------------------

async def test_a_failed_step_names_the_page_crash(core, site):
    base, _ = site
    detail = await run(core, base, """
name: Dashboard
steps:
  - goto: /crash
  - wait: 300
  - click: {css: "#order-progress"}
""")
    result = by_name(detail)["Dashboard"]
    assert result["status"] == "failed"
    assert "could not find element" in result["error"] or "the page crashed" in result["error"]
    assert "Failed to mount dashboard-app" in result["error"], result["error"]


# --- network findings -----------------------------------------------------------------------------------------

def network_titles(detail: dict) -> list[str]:
    return [f"[{i['severity']}] {i['title']}" for i in detail["issues"] if i["kind"] == "network"]


async def test_a_refusal_confirmed_and_sent_again_is_not_a_failed_request(core, site):
    base, _ = site
    detail = await run(core, base, """
name: Cancel paid order
steps:
  - goto: /status
  - click: {role: button, name: Mark cancelled}
  - click: {role: button, name: "Yes, cancel"}
  - expect_text: Order cancelled
""", """
name: Refused and left
steps:
  - goto: /status
  - click: {role: button, name: Mark cancelled}
  - wait_for: {role: button, name: "Yes, cancel"}
""")
    results = by_name(detail)
    assert results["Cancel paid order"]["status"] == "passed", results["Cancel paid order"]["error"]
    notes = [s["note"] for s in results["Cancel paid order"]["steps"]]
    assert any("succeeded when sent again" in n for n in notes), notes
    refused = [i for i in detail["issues"] if "409" in i["title"]]
    assert len(refused) == 1 and refused[0]["scenario"] == "Refused and left", network_titles(detail)
    assert "Refused and left" in refused[0]["details"]["after_step"]


async def test_a_json_404_is_low_and_a_declared_answer_is_not_reported(core, site):
    base, _ = site
    journey = "name: Sign in page\nsteps:\n  - goto: /login\n  - wait: 400\n"
    plain = await run(core, base, journey)
    found = [t for t in network_titles(plain) if "pending-company-selection" in t]
    assert found and found[0].startswith("[low] API answers 404 with JSON"), network_titles(plain)
    project = await core.create_project(base_url=base)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(journey)], options={
        "settings": {"network": {"expected": [{"path": "/api/login/*", "status": 404}]}}})
    await core.wait_run(started["id"], timeout=120)
    declared = core.run_detail(started["id"])
    assert not [t for t in network_titles(declared) if "pending-company-selection" in t]


async def test_the_audits_setting_narrows_the_checks_named_in_the_scope_line(core, site):
    base, _ = site
    project = await core.create_project(base_url=base)
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Journey\nsteps:\n  - goto: /\n  - goto: /order\n")], options={
        "scope": {"paths": ["/login"]}, "settings": {"audits": ["layout", "a11y"]}})
    await core.wait_run(started["id"], timeout=180)
    detail = core.run_detail(started["id"])
    assert not [i for i in detail["issues"] if i["kind"] in ("seo", "perf", "i18n")]
    scope = next(line for line in run_report(core, started["id"], "http://panel").splitlines()
                 if line.startswith("SCOPE:"))
    # the scenario given with the scope is named first (R12-2), then the checks the audits setting leaves
    assert "checks: scenarios (1), a11y, layout, clicks" in scope and "seo" not in scope, scope
    assert scope.startswith("SCOPE: /login + pages the scenarios visited (") and "/order" in scope, scope


def test_validation_messages_and_rules_are_not_secrets():
    assert not _secret_fields({"errors": {"password": "The password must be at least 8 characters."}})
    assert not _secret_fields({"rules": {"password": "required|min:8"}, "labels": {"password": "Password"}})
    assert _secret_fields({"user": {"password_hash": "$2y$10$abcdefghijkl"}}) == {"password_hash"}
    assert _secret_fields({"password": "hunter22"}) == {"password"}


def test_a_password_that_is_an_ordinary_word_does_not_mask_the_word():
    class Ctx:
        secrets = {"password", "s3cret-pass"}

    redact = lambda text: RunContext.redact(Ctx, text)  # noqa: E731
    assert redact("Password field has no label") == "Password field has no label"
    assert redact("The password field is required") == "The password field is required"
    assert redact("fill label='Password' → password") == "fill label='Password' → ••••"
    assert redact('typed "password"') == 'typed "••••"'
    assert redact("token s3cret-pass in prose") == "token •••• in prose"


async def test_a_server_error_that_later_succeeds_is_flagged_as_possible_load(core, site):
    base, module = site
    module.STATE["flaky"] = 0
    project = await core.create_project(base_url=base)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Menu\nsteps:\n  - goto: /menu\n  - expect_text: Menu loaded\n")])
    await core.wait_run(started["id"], timeout=120)
    report = run_report(core, started["id"], "http://panel")
    assert "Server error 500" in report
    assert "may come from load" in report and "answered successfully at another time" in report, report


# --- tool hints name real arguments ------------------------------------------------------------------------------

async def test_every_tool_call_in_the_texts_names_real_arguments(core):
    import re

    from leanqa.load import reference as load_reference
    from leanqa.mcp import protocol
    from leanqa.mcp import server as server_module
    from leanqa.scenarios import reference

    tools = {t.name: set((t.input_schema or {}).get("properties", {}))
             for t in await server_module.build_mcp(core).list_tools()}
    texts = "\n".join(Path(m.__file__).read_text() for m in (server_module, protocol, reference, load_reference))
    wrong = []
    for name, args in re.findall(r"(?<![.\w])(?<!def )([a-z_]+)\(([^()]*)\)", texts):  # not core.x() or def x()
        if name not in tools:
            continue
        for arg in re.findall(r"(?:^|,\s*)([a-z_]+)=", args):
            if arg not in tools[name]:
                wrong.append(f"{name}({arg}=...)")
    assert not wrong, wrong
    assert {"issue_id", "id"} <= tools["get_issue"]


async def test_get_issue_takes_id_or_issue_id_and_the_ref_the_report_shows(core, site):
    base, _ = site
    detail = await run(core, base, "name: Menu\nsteps:\n  - goto: /login\n  - wait: 300\n")
    issue = next(i for i in detail["issues"] if "pending-company-selection" in i["title"])
    from leanqa.mcp.server import build_mcp

    mcp = build_mcp(core)
    for args in ({"issue_id": f"#{issue['ref']}"}, {"id": issue["ref"]}, {"issue_id": issue["id"]}):
        result = await mcp.call_tool("get_issue", args)
        text = str(result)
        assert "API answers 404" in text, (args, text[:300])


# --- issue ids, comparison and page counts -----------------------------------------------------------------------

async def test_identical_runs_keep_issue_refs_and_count_what_was_fixed(core, site):
    base, module = site
    project = await core.create_project(base_url=base)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    journey = "name: Sign in\nsteps:\n  - goto: /login\n  - wait: 300\n"
    first = await run(core, base, journey, project=project)
    second = await run(core, base, journey, project=project)
    refs = lambda d: sorted(i["ref"] for i in d["issues"])  # noqa: E731
    assert refs(first) and refs(first) == refs(second)
    compare = core.compare(second["id"])
    assert compare["previous"] == first["id"] and not compare["new"]
    report = run_report(core, second["id"], "http://panel")
    assert "New: 0" in report and "compared with the previous run" in report, report

    # the app fixed: the same page no longer answers 404, so that finding counts as fixed
    module.STATE["pending_404"] = False
    try:
        third = await run(core, base, journey, project=project)
    finally:
        module.STATE["pending_404"] = True
    fixed = core.compare(third["id"])["fixed"]
    assert any("pending-company-selection" in f["title"] for f in fixed), [f["title"] for f in fixed]
    assert "fixed: 1" in run_report(core, third["id"], "http://panel")


async def test_one_page_count_in_the_report(core, site):
    base, _ = site
    detail = await run(core, base, "name: Pages\nsteps:\n  - goto: /\n  - goto: /order\n  - goto: /missing\n",
                       settings={"auto_audit": True, "audits": ["layout"]})
    report = run_report(core, detail["id"], "http://panel")
    pages = re.search(r"Pages: (\d+)", report)
    coverage = re.search(r"COVERAGE: (\d+) pages", report)
    assert pages and coverage and pages.group(1) == coverage.group(1), report


def test_text_checks_take_one_text_and_say_which_forms_work():
    assert Step.parse({"expect_text": {"text": "Order received"}}).value == "Order received"
    with pytest.raises(ValueError, match=r'expect_text: "words" \(or \{text: "words", within: TARGET, last: N\}\)'):
        Step.parse({"expect_text": ["Order", "received"]})


def test_the_format_help_names_every_check_and_says_they_never_heal():
    from leanqa.scenarios.reference import DSL_REFERENCE

    for name in ("expect_text", "expect_no_text", "expect_url", "expect_title", "expect_visible", "expect_hidden",
                 "expect_value", "expect_count", "expect_status", "expect_request", "expect_response",
                 "wait_for"):
        assert name in DSL_REFERENCE, name
    assert "never matched by similarity" in DSL_REFERENCE and "no regex" in DSL_REFERENCE
    assert "selector is accepted as another name for css" in DSL_REFERENCE
