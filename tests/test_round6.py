"""Round-6 fixes, from testing a Vue SPA admin panel: expect_no_text waits, a refused request carries its body,
role lookups stay inside an open modal dialog, and expect_response asserts on an answer."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.engine.checks.monitor import request_matches
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round6" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 3000}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round6_server", FIXTURE)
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


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def failed_step(detail: dict) -> dict:
    return next(s for s in detail["results"][0]["steps"] if s["status"] == "failed")


# --- 1. expect_no_text waits for the text to go -------------------------------------------------------------------
async def test_expect_no_text_waits_for_the_text_to_go(core, site):
    detail = await run(core, site, "name: Toast\nsteps:\n  - goto: /vanish\n  - expect_no_text: Saving changes\n")
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]


async def test_expect_no_text_fails_after_waiting_when_the_text_stays(core, site):
    detail = await run(core, site, "name: Stays\nsteps:\n  - goto: /vanish\n  - expect_no_text: Always here\n",
                       {"auto_audit": False, "step_timeout_ms": 1500})
    assert detail["results"][0]["status"] == "failed"
    error = failed_step(detail)["error"]
    assert "still there after waiting 1.5s" in error, error


# --- 2. a refused request carries its body and the names of the fields sent ---------------------------------------
SUBMIT = ("  - goto: /save\n  - fill: {target: {label: Name}, value: Chair}\n"
          "  - fill: {target: {label: Price}, value: cheap}\n  - click: {role: button, name: Save}\n")


async def test_a_refused_request_carries_its_body(core, site):
    detail = await run(core, site, "name: Refused\nsteps:\n" + SUBMIT + "  - wait: 800\n")
    refused = [i for i in detail["issues"] if i["kind"] == "network" and "422" in i["title"]]
    assert len(refused) == 1, [i["title"] for i in detail["issues"]]
    details = refused[0]["details"]
    assert "The price must be a number." in details["response_body"], details
    assert len(details["response_body"].encode()) <= 2048 and details.get("response_body_truncated")
    assert details["request_keys"] == ["name", "price"], details
    assert "cheap" not in str(details["request_keys"])  # names only, never the values
    assert "Response body (first 2 KB)" in refused[0]["description"]


# --- 5. expect_response asserts on an answer ----------------------------------------------------------------------
async def test_expect_response_declares_the_refusal(core, site):
    detail = await run(core, site, "name: Invalid\nsteps:\n" + SUBMIT
                       + "  - expect_response: {url: /api/products, method: POST, status: 422}\n"
                         "  - expect_text: Please fix the form\n")
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]
    assert not [i for i in detail["issues"] if i["kind"] == "network"], [i["title"] for i in detail["issues"]]


async def test_expect_response_fails_on_another_status_and_quotes_the_answer(core, site):
    detail = await run(core, site, "name: Wrong\nsteps:\n" + SUBMIT
                       + "  - expect_response: {url: /api/products, status: 201}\n")
    assert detail["results"][0]["status"] == "failed"
    error = failed_step(detail)["error"]
    assert "POST /api/products 422" in error and "The price must be a number." in error, error


def test_expect_response_takes_url_or_path_not_both():
    step = Scenario.from_yaml("name: A\nsteps:\n  - expect_response: {url: /api/x, status: 422}\n").steps[0]
    assert step.action == "expect_response" and step.value == {"path": "/api/x", "status": [422]}
    with pytest.raises(ValueError, match="not both"):
        Scenario.from_yaml("name: A\nsteps:\n  - expect_response: {url: /a, path: /a}\n")


def test_a_wanted_query_parameter_must_be_sent():
    assert request_matches({"path": "/api/products?draft=1"}, "POST", "http://h/api/products?draft=1&x=2", 422)
    assert not request_matches({"path": "/api/products?draft=1"}, "POST", "http://h/api/products?draft=0", 422)
    assert request_matches({"path": "http://h/api/*"}, "GET", "http://h/api/products", 200)


# --- 3. role lookups stay inside an open modal dialog -------------------------------------------------------------
async def test_a_role_click_uses_the_dialogs_button(core, site):
    detail = await run(core, site, "name: Delete\nsteps:\n  - goto: /modal\n"
                                   "  - click: {role: button, name: Delete}\n  - expect_text: Deleted in the dialog\n")
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]


async def test_several_matches_in_the_dialog_fail_with_the_candidates(core, site):
    detail = await run(core, site, "name: Save\nsteps:\n  - goto: /modal\n  - click: {role: button, name: Save}\n")
    error = failed_step(detail)["error"]
    assert "2 elements match" in error and "Save draft" in error and "Save and publish" in error, error
    assert "Edit product" in error, error


async def test_a_button_behind_the_dialog_is_not_clicked(core, site):
    detail = await run(core, site, "name: Export\nsteps:\n  - goto: /modal\n  - click: {role: button, name: Export}\n",
                       {"auto_audit": False, "close_dialogs": False, "step_timeout_ms": 1500})
    error = failed_step(detail)["error"]
    assert "covered by" in error and "“Edit product”" in error, error  # blocked, not a same-named stand-in
