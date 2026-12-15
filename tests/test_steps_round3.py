"""Scenario steps from the round-3 report: a tour opened by the address stays open, expect_status, request with
saved values, fields in cross-origin frames, stripe_test_pay, imported templates, and YAML errors with a line."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa.analyzer.tests_import import find_tests
from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario, ScenarioError

FIXTURE = Path(__file__).parent / "fixtures" / "round3" / "server.py"


def _load():
    spec = importlib.util.spec_from_file_location("round3_server", FIXTURE)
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


async def run(core: LeanQA, base: str, *texts: str) -> dict:
    project = await core.create_project(base_url=base)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts])
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


def by_name(detail: dict) -> dict[str, dict]:
    return {r["name"]: r for r in detail["results"]}


async def test_a_tour_opened_by_the_address_stays_open(core, site):
    base, _ = site
    detail = await run(core, base, """
name: Tour
steps:
  - goto: /tour?tour=1
  - wait: 500
  - expect_text: "Step 1 of 3"
  - expect_url: tour=1
""", """
name: Wrong text
steps:
  - goto: /tour?tour=1
  - expect_text: "Step 2 of 3"
""")
    results = by_name(detail)
    tour = results["Tour"]
    assert tour["status"] == "passed", tour["error"]
    note = tour["steps"][0]["note"]
    assert "closed the dialog «We use cookies" in note and "clicking «Accept»" in note  # consent is closed
    assert "left the dialog «Welcome to the builder" in note  # the tour is not
    wrong = results["Wrong text"]
    assert wrong["status"] == "failed"
    assert "Before this check LeanQA" in wrong["error"] and "left the dialog «Welcome" in wrong["error"]


async def test_expect_status(core, site):
    base, _ = site
    detail = await run(core, base, """
name: Subscriber is refused
steps:
  - goto: {path: /settings, expect_status: 403}
  - expect_text: not allowed
""", """
name: Status list
steps:
  - goto: {path: /settings, expect_status: [401, 403]}
  - goto: /open
  - expect_status: 200
""", """
name: Expected 403 but open
steps:
  - goto: {path: /open, expect_status: 403}
""", """
name: Plain 403 still fails
steps:
  - goto: /settings
""")
    results = by_name(detail)
    assert results["Subscriber is refused"]["status"] == "passed", results["Subscriber is refused"]["error"]
    assert "answered HTTP 403, as expected" in results["Subscriber is refused"]["steps"][0]["note"]
    assert results["Status list"]["status"] == "passed", results["Status list"]["error"]
    assert results["Expected 403 but open"]["status"] == "failed"
    assert "expected HTTP 403 but the page answered with HTTP 200" in results["Expected 403 but open"]["error"]
    plain = results["Plain 403 still fails"]
    assert plain["status"] == "failed" and "expect_status: 403" in plain["error"]
    # The expected 403 is not reported as a broken page.
    assert not any("/settings" in (i["url"] or "") and i["kind"] in ("network", "link") for i in detail["issues"]
                   if i["scenario"] != "Plain 403 still fails")


async def test_request_step_buys_then_checks_the_balance(core, site):
    base, _ = site
    detail = await run(core, base, """
name: Buy then check the balance
steps:
  - goto: /as?role=admin
  - request: {method: POST, path: /api/buy, json: {plan: pro}, expect_json: {plan: pro}, save: {order: "$.id"}}
  - request: {path: "/api/balance?id=${order}", expect_json: {balance: 500, id: "${order}"}}
  - request: {method: POST, path: /api/buy, json: {plan: pro}, as: anonymous, expect_status: 401}
""", """
name: Wrong expectation
steps:
  - goto: /as?role=admin
  - request: {method: POST, path: /api/buy, json: {plan: pro}, expect_json: {plan: basic}}
""")
    results = by_name(detail)
    buy = results["Buy then check the balance"]
    assert buy["status"] == "passed", buy["error"]
    assert "saved ${order}" in buy["steps"][1]["note"] and "HTTP 401 (signed out)" in buy["steps"][3]["note"]
    wrong = results["Wrong expectation"]
    assert wrong["status"] == "failed" and "$.plan is “pro”, expected “basic”" in wrong["error"]


async def test_fields_in_a_cross_origin_frame_and_stripe_test_pay(core, site):
    base, module = site
    detail = await run(core, base, """
name: Fill in the frame
steps:
  - goto: /pay
  - fill: {target: {placeholder: Card number}, value: "4000000000000002"}
  - fill: {target: {placeholder: CVC, frame: card-frame}, value: "123"}
  - click: {role: button, name: Pay}
  - expect_text: declined
""", """
name: Pay
steps:
  - goto: /pay
  - stripe_test_pay: {card: "4242 4242 4242 4242"}
  - expect_text: Payment received
""", """
name: Declined as expected
steps:
  - goto: /pay
  - stripe_test_pay: {card: "4000000000000002", expect: declined}
""", """
name: Declined but success expected
steps:
  - goto: /pay
  - stripe_test_pay: {card: "4000000000000002"}
""", """
name: Not test mode
steps:
  - goto: /pay-live
  - stripe_test_pay: {card: "4242424242424242"}
""")
    results = by_name(detail)
    framed = results["Fill in the frame"]
    assert framed["steps"][1]["note"].startswith("found in the frame http://localhost:"), framed["steps"][1]
    # expect_text looks at the page itself; the decline is in the frame, so this one fails - and says so plainly.
    assert results["Pay"]["status"] == "passed", results["Pay"]["error"]
    assert "paid with the test card 4242" in results["Pay"]["steps"][1]["note"]
    declined = results["Declined as expected"]
    assert declined["status"] == "passed", declined["error"]
    assert "declined as expected: «Your card was declined" in declined["steps"][1]["note"]
    wrong = results["Declined but success expected"]
    assert wrong["status"] == "failed" and "the payment was declined: «Your card was declined" in wrong["error"]
    live = results["Not test mode"]
    assert live["status"] == "failed" and "refused: this page does not show Stripe test mode" in live["error"]


def test_imported_template_base_becomes_a_path(tmp_path):
    test_dir = tmp_path / "tests" / "e2e"
    test_dir.mkdir(parents=True)
    (test_dir / "widget.test.mjs").write_text(
        "import { test, expect } from '@playwright/test';\n"
        "const base = process.env.BASE_URL;\n"
        "test('widget opens', async ({ page }) => {\n"
        "  await page.goto(`${ base }/`);\n"
        "  await page.getByRole('button', { name: 'Chat' }).click();\n"
        "  await page.getByLabel('Password').fill(`${process.env.QA_PASSWORD}`);\n"
        "});\n"
        "test('order page', async ({ page }) => {\n"
        "  await page.goto(`${base}/orders/${order.id}`);\n"
        "  await page.getByRole('button', { name: 'Pay' }).click();\n"
        "});\n")
    files = list((tmp_path / "tests").rglob("*"))
    found = find_tests(tmp_path, [f for f in files if f.is_file()])
    [imported] = found["scenarios"]
    steps = imported["scenario"]["steps"]
    assert steps[0] == {"goto": "/"}
    assert steps[2]["fill"]["value"] == "${QA_PASSWORD}"
    [rejected] = found["rejected"]
    assert rejected["name"] == "order page" and "${order.id}" in rejected["reason"]


async def test_never_opens_an_address_with_a_placeholder(core, site):
    base, module = site
    detail = await run(core, base, "name: Template\nsteps:\n  - goto: \"/${ base }/\"\n")
    [result] = detail["results"]
    assert result["status"] == "failed" and "still holds a placeholder" in result["error"]
    assert not any("%7B" in r or "${" in r for r in module.STATE["requests"])


def test_yaml_errors_say_where_and_names_with_colons_are_quoted():
    assert Scenario.from_yaml("name: Q4: tour start\nsteps:\n  - goto: /\n").name == "Q4: tour start"
    with pytest.raises(ScenarioError) as error:
        Scenario.from_yaml("name: ok\nsteps:\n  - goto: /\n  - expect_text: a: b\n")
    text = str(error.value)
    assert "line 4, column" in text and "- expect_text: a: b" in text and "^" in text


async def test_the_agent_texts_teach_the_new_steps_and_settings(core):
    from leanqa.mcp.server import INSTRUCTIONS, build_mcp

    mcp = build_mcp(core, "http://panel")

    async def text(tool: str, args: dict | None = None) -> str:
        return (await mcp.call_tool(tool, args or {})).content[0].text

    scenario_format = await text("get_scenario_format")
    for word in ("expect_status", "request:", "save:", "expect_json", "frame:", "stripe_test_pay", "X-WP-Nonce",
                 "${base}"):
        assert word in scenario_format, word
    project_format = await text("get_project_file_format")
    for word in ("selectors:", "api_access:", "methods: read", "public:", "origin"):
        assert word in project_format, word
    capabilities = await text("get_capabilities")
    for word in ("api_access", "stripe_test_pay", "interrupted", "third_party"):
        assert word in capabilities, word
    for word in ("interrupted", "resume_run", "origin='third_party'", "api_access", "captcha", "stripe_test_pay"):
        assert word in INSTRUCTIONS, word
