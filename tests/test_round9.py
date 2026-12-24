"""Round-9 fixes, from a full run against a Laravel + Vue catering app: a goal adds checks to paths/checks, the
phone pass starts at the page asked for, the JSON issue list has no empty fields, a control in an inert region is
said to be out of reach, a click on a text means the button with that name and a click that changes nothing is
named in the next failure, text nobody can see is not "on the page", every failure names the page with its
alert and status message, a step indicator without a value is not a loader, contrast is measured after a fade-in,
a list of columns is not a leaked secret, a user called like a developer tool is not a debug control, pages behind
sign-in get no search-engine advice, and an API that refuses the session cookie is said as that."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
import time
from email.utils import formatdate
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import tool

from leanqa.core import LeanQA
from leanqa.engine.checks.api import _secret_fields
from leanqa.engine.context import retry_seconds
from leanqa.mcp.server import delegate_test
from leanqa.scenarios.generator import checks_for_goal
from leanqa.scenarios.model import Scenario
from leanqa.scenarios.scope import scenarios_for_scope
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round9" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round9_server", FIXTURE)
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


@pytest.fixture
def client(settings, db):
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)])
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def failed_step(detail: dict) -> dict:
    return next(s for s in detail["results"][0]["steps"] if s["status"] == "failed")


def titles(detail: dict) -> list[str]:
    return [i["title"] for i in detail["issues"]]


# --- 1. a goal next to paths/checks --------------------------------------------------------------------------------
def test_a_goal_names_the_checks_it_asks_for():
    assert checks_for_goal("also check the contrast on a phone") == ["a11y", "keyboard", "mobile", "tablet"]
    assert checks_for_goal("test everything") == [] and checks_for_goal("the vegan menu page") == []


def test_a_goal_adds_its_checks_to_the_paths_and_checks_given(client, site):
    _, url = site
    text = tool(client, "test_website", url=url, goal="check the contrast too", paths=["/shop/vegan"],
                checks=["layout"], wait_seconds=90, settings=QUIET)
    assert "PLAN: paths/checks decide what runs; your goal also names a11y, keyboard, added to the checks." in text
    assert "was not used to add anything" not in text and "checks: layout, a11y, keyboard" in text, text

    text = tool(client, "test_website", url=url, goal="the vegan menu page", paths=["/shop/vegan"],
                checks=["layout"], wait_seconds=90, settings=QUIET)
    assert "your goal also names no check beyond them, so it added nothing" in text, text


# --- 11. the phone pass starts at the page asked for ---------------------------------------------------------------
def test_a_scope_starts_every_pass_at_the_page_given():
    desktop, phone = scenarios_for_scope([], ["layout", "mobile"], start="/shop/vegan")
    assert desktop.steps[0].value["start"] == ["/shop/vegan", "/"] == phone.steps[0].value["start"]
    assert phone.viewport == "mobile"


async def test_the_phone_pass_starts_at_the_public_page_not_at_sign_in(core, site):
    module, base = site
    module.STATE["home_redirects"] = True
    try:
        text = await delegate_test(core, url=base + "/shop/vegan", checks=["layout", "mobile"], wait_seconds=90,
                                   settings=QUIET, unattended=True)
        assert "no page could be opened" not in text, text
        run_id = core.db.one("SELECT id FROM runs ORDER BY created_at DESC LIMIT 1")["id"]
        detail = core.run_detail(run_id)
        assert [r["status"] for r in detail["results"]] == ["passed", "passed"], detail["results"]
        phone = detail["results"][1]
        assert "on a mobile" in phone["name"] and "visited" in phone["steps"][0]["note"], phone
        assert "/shop/vegan" in detail["summary"]["visited"], detail["summary"]["visited"]
        # nobody was asked in an unattended run, so nothing is said to have been declined
        assert "signin-declined" not in [n["code"] for n in detail["summary"]["notices"]]
    finally:
        module.STATE["home_redirects"] = False


# --- 2. a declined sign-in is said once ----------------------------------------------------------------------------
async def test_a_declined_sign_in_is_noted_and_not_asked_again(core, site):
    _, base = site
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    events = core.hub.subscribe()
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Account\nsteps:\n  - goto: /account\n  - goto: /orders\n  - expect_text: Sign in\n")])
    asked = 0
    for _ in range(600):
        while not events.empty():
            event = events.get_nowait()
            if event["type"] == "signin.request":
                asked += 1
                core.answer_credentials(event["request"]["id"], None)
        if core.run(started["id"])["status"] in ("passed", "failed"):
            break
        await asyncio.sleep(0.1)
    detail = core.run_detail(started["id"])
    assert asked == 1 and detail["status"] == "passed", (asked, detail["results"])
    assert any(n["code"] == "signin-declined" for n in detail["summary"]["notices"]), detail["summary"]["notices"]


# --- 4. no empty fields in the JSON issue list ---------------------------------------------------------------------
async def test_the_json_issue_list_leaves_out_what_it_cannot_say(core, site):
    _, base = site
    detail = await run(core, base, "name: Menu\nsteps:\n  - goto: /shop/vegan\n  - expect_text: Gluten free\n")
    issues = core.run_issues(detail["id"])["issues"]
    assert issues and issues[0]["message"]
    for issue in issues:
        for holder in (issue, issue["evidence"]):
            assert not [k for k, v in holder.items() if v is None or v in ("", [], {})], holder
    assert "role" not in issues[0] and "selector" not in issues[0], issues[0]


# --- 12. a control in an inert region ------------------------------------------------------------------------------
@pytest.mark.parametrize("target", ["{role: button, name: Close sidebar}", "{text: Close sidebar}"])
async def test_a_button_in_an_inert_sidebar_is_out_of_reach(core, site, target):
    _, base = site
    detail = await run(core, base, f"name: Sidebar\nsteps:\n  - goto: /sidebar\n  - click: {target}\n")
    error = failed_step(detail)["error"]
    assert "outside the window" not in error and "covered by" not in error, error
    assert ("no such enabled control" in error and "inert region (<aside id=sidebar inert>)" in error) or (
        "could not find element" in error and "button “Open sidebar”" in error), error
    assert "“Close sidebar”" not in error.split("On the page:")[-1] or "On the page:" not in error, error


# --- 17. a click on a text is the button; a click that changes nothing is said ------------------------------------
async def test_a_click_on_a_text_means_the_button_with_that_name(core, site):
    _, base = site
    detail = await run(core, base, "name: Welcome\nsteps:\n  - goto: /welcome\n  - click: {text: Sign in}\n"
                                   "  - expect_url: /dashboard\n")
    assert detail["status"] == "passed", detail["results"][0]["steps"]
    assert "nothing happened" not in detail["results"][0]["steps"][1]["note"]


async def test_a_click_that_changes_nothing_is_named_in_the_next_failure(core, site):
    _, base = site
    detail = await run(core, base, "name: Basket\nsteps:\n  - goto: /dead\n  - click: {role: button, name: Continue}\n"
                                   "  - expect_url: /dashboard\n")
    steps = detail["results"][0]["steps"]
    assert steps[1]["status"] == "passed" and "nothing happened after this click" in steps[1]["note"], steps[1]
    error = failed_step(detail)["error"]
    assert "step 2 (click" in error and "changed nothing (no request, no navigation" in error, error


# --- 5. text nobody can see ----------------------------------------------------------------------------------------
async def test_hidden_text_is_not_on_the_page(core, site):
    _, base = site
    gone = "".join(f"  - expect_no_text: {t}\n" for t in ("Secret offer", "Faded note", "Collapsed terms",
                                                         "Screen reader hint", "Old note"))
    detail = await run(core, base, "name: Offers\nsteps:\n  - goto: /hidden-text\n  - expect_text: Lentil curry\n"
                       + gone + "  - expect_no_text: {text: Old note, within: {css: .notes li}}\n"
                                "  - expect_text: {text: New note, within: {css: .notes li}, last: 1}\n")
    assert detail["status"] == "passed", detail["results"][0]["steps"]

    detail = await run(core, base, "name: Offers\nsteps:\n  - goto: /hidden-text\n  - expect_text: Secret offer\n")
    error = failed_step(detail)["error"]
    assert "the text is in the page, but hidden" in error, error

    detail = await run(core, base, "name: Offers\nsteps:\n  - goto: /hidden-text\n"
                                   "  - expect_no_text: {text: Lentil, within: {css: .nope}}\n")
    error = failed_step(detail)["error"]
    assert "the `within` region css='.nope' is not on the page" in error, error


# --- 6., 7. and 8. what a failure says -----------------------------------------------------------------------------
async def test_a_target_without_a_name_lists_the_controls_of_its_kind_first(core, site):
    _, base = site
    detail = await run(core, base, "name: Pay\nsteps:\n  - goto: /controls\n  - click: {css: button.pay}\n")
    error = failed_step(detail)["error"]
    assert "On the page: button “Order now”; button “Cancel”; " in error, error


@pytest.mark.parametrize("check", ["expect_title: Receipt", "expect_value: {target: {label: Coupon}, value: LUNCH}"])
async def test_every_failed_check_names_the_page_and_what_it_says(core, site, check):
    _, base = site
    detail = await run(core, base, f"name: Pay\nsteps:\n  - goto: /controls\n  - {check}\n")
    error = failed_step(detail)["error"]
    assert "The page is now " in error and "/controls (Checkout" in error, error
    assert "The page shows an error: «Card declined»" in error, error
    assert "Its status message says: «Draft saved»" in error, error


# --- 9. a step indicator without a value ---------------------------------------------------------------------------
@pytest.mark.parametrize(("path", "stuck"), [("/steps", False), ("/spinner", True)])
async def test_a_step_bar_without_a_value_is_not_a_loading_screen(core, site, path, stuck):
    _, base = site
    detail = await run(core, base, f"name: Page\nsteps:\n  - goto: {path}\n")
    notes = [n for n in detail["summary"]["notices"] if n["code"].startswith("loading-stuck")]
    assert bool(notes) == stuck, detail["summary"]["notices"]


# --- 13. contrast after the fade-in --------------------------------------------------------------------------------
async def test_contrast_is_measured_after_a_message_has_faded_in(core, site):
    _, base = site
    # the audit runs right after the click that adds a message, which then takes 1.3s to fade in
    detail = await run(core, base, "name: Chat\nsteps:\n  - goto: /fade\n"
                                   "  - click: {role: button, name: Show the next message}\n  - audit: a11y\n")
    assert detail["status"] == "passed", detail["results"][0]["steps"]
    assert not [t for t in titles(detail) if "contrast" in t.lower()], titles(detail)


# --- 14. a list of columns is not a leaked secret ------------------------------------------------------------------
@pytest.mark.parametrize("payload", [
    {"entities": {"clients": {"id": "bigint", "name": "varchar(255)", "client_secret": "varchar(255)"}}},
    {"entities": [{"table": "clients", "columns": {"client_secret": "client_secret", "api_key": "api_key",
                                                   "name": "name"}}]},
    {"entities": [{"entity": "clients", "header": ["id", "name", "client_secret"],
                   "map": {"client_secret": "clients.client_secret"}}]},
    {"client_secret": "client_secret"},
    {"password": "aaaaa1"},
])
def test_a_schema_listing_is_not_a_secret(payload):
    assert _secret_fields(payload) == set()


@pytest.mark.parametrize("payload, fields", [
    ({"user": {"name": "Ada", "password": "$2y$10$abcdefghijklmnopqrstuuJ8x0s1YbE8F0f1nT4xTn0v0d7m8a9bC"}},
     {"password"}),
    # put together here so that no key-shaped text stands in the repository
    ({"client": {"name": "Shop", "client_secret": "_".join(["sk", "live", "Zq7Lm2Xv9Rt4Bn6Wd8Kc"])}},
     {"client_secret"}),
    ({"user": {"email": "a@example.com", "password": "hunter22"}}, {"password"}),
])
def test_a_real_secret_is_still_found(payload, fields):
    assert _secret_fields(payload) == fields


# --- 15. and 16. a panel behind sign-in ----------------------------------------------------------------------------
async def test_a_user_called_like_a_developer_tool_is_not_a_debug_control(core, site):
    _, base = site
    detail = await run(core, base, "name: Panel\nsteps:\n  - goto: /panel\n  - expect_text: Debug Panel\n"
                                   "  - audit: [security, seo]\n")
    assert detail["status"] == "passed", detail["results"][0]["steps"]
    found = titles(detail)
    assert not [t for t in found if "debug control" in t], found
    assert "Page has no meta description" not in found, found  # it offers "Log out": nobody searches for it

    detail = await run(core, base, "name: Staging\nsteps:\n  - goto: /debug\n  - audit: [security, seo]\n")
    found = titles(detail)
    assert any("debug control visible: «Skip login»" in t for t in found), found
    assert "Page has no meta description" in found, found  # a public page still gets the advice


# --- 18. the API refuses the session cookie ------------------------------------------------------------------------
async def test_an_api_that_refuses_the_session_cookie_is_said_as_that(core, site):
    _, base = site
    detail = await run(core, base, "name: Orders\nsteps:\n  - goto: /login\n"
                                   "  - fill: {target: {label: Email}, value: cook@example.com}\n"
                                   "  - fill: {target: {label: Password}, value: lunch-1234}\n"
                                   "  - click: {role: button, name: Sign in}\n  - expect_text: Orders answered\n")
    assert {s["status"] for s in detail["results"][0]["steps"]} == {"passed"}, detail["results"][0]["steps"]
    issue = next(i for i in detail["issues"] if i["title"].startswith("The API does not accept the session cookie"))
    assert issue["severity"] == "high" and "SANCTUM_STATEFUL_DOMAINS" in issue["description"], issue
    assert "/api/orders" in issue["description"] and "Unauthenticated." in issue["description"], issue
    assert not [t for t in titles(detail) if "refused without signing in" in t], titles(detail)


# --- 10. rate limits ------------------------------------------------------------------------------------------------
def test_retry_after_may_be_a_date():
    assert retry_seconds("7") == 7 and retry_seconds("") == 0 and retry_seconds("soon") == 0
    assert 25 < retry_seconds(formatdate(time.time() + 30, usegmt=True)) <= 30
    assert retry_seconds(formatdate(time.time() - 30, usegmt=True)) == 0


async def test_a_page_that_stays_rate_limited_is_reported_as_not_tested(core, site):
    _, base = site
    detail = await run(core, base, "name: Limited\nsteps:\n  - crawl: {start: [/shop/vegan, /limited], "
                                   "max_pages: 3, depth: 0, use_routes: false}\n")
    assert detail["status"] == "passed", detail["results"][0]["steps"]
    untested = {u["path"]: u["reason"] for u in detail["summary"]["untested"]["items"]}
    assert "rate limited" in untested.get("/limited", ""), detail["summary"]["untested"]
    assert not [t for t in titles(detail) if "429" in t], titles(detail)
