"""Round-8 fixes, from a run against a catering app: a goal that only asks for scenarios never becomes a crawl and
given scenarios never ask for sign-in, one decline ends sign-in, an issue's detail comes from the run asked for,
the JSON issue list carries the detail, text checks can look at the newest message only, and failures say what
the page shows (nearby fields, error bubbles, which page it is). A step indicator is not a loader, and a 429 note
names the limit headers and the route group."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import tool

from leanqa.core import LeanQA
from leanqa.engine.context import limit_headers, route_group
from leanqa.mcp.server import _wait
from leanqa.scenarios.export import to_pytest
from leanqa.scenarios.model import Scenario, Step
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round8" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round8_server", FIXTURE)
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


# --- 1. scenarios only ---------------------------------------------------------------------------------------------
def test_a_scenarios_only_goal_without_scenarios_starts_nothing(client, site):
    _, url = site
    text = tool(client, "test_website", url=url, goal="Run these scenarios", settings=QUIET)
    assert text.startswith("No scenarios arrived"), text
    assert "Explore every page" not in text and "Run " not in text.split("\n")[0][:4]
    assert client.get("/api/runs").json() == [] or all(r["status"] != "running" for r in client.get("/api/runs").json())


def test_given_scenarios_never_ask_for_sign_in(client, site):
    _, url = site
    text = tool(client, "test_website", url=url, goal="run the given scenarios", wait_seconds=90, settings=QUIET,
                scenarios="name: Account\nsteps:\n  - goto: /account\n  - expect_text: Sign in\n")
    assert "PLAN: only your 1 scenario" in text, text
    assert "SIGNIN" not in text and "needs_user" not in text, text
    assert "STATE: done" in text and "only your scenarios run, so LeanQA did not sign in" in text, text


def test_a_goal_about_the_checkout_is_still_a_goal():
    from leanqa.mcp.server import SCENARIOS_ONLY_GOAL

    assert SCENARIOS_ONLY_GOAL.search("Only run the given scenarios.")
    assert SCENARIOS_ONLY_GOAL.search("scenarios only")
    assert not SCENARIOS_ONLY_GOAL.search("check the checkout and the cart")
    assert not SCENARIOS_ONLY_GOAL.search("write scenarios for the checkout flow")


# --- 2. one decline ends sign-in -----------------------------------------------------------------------------------
async def test_declining_the_test_account_does_not_ask_for_sign_in_again(core, site):
    module, base = site
    module.STATE["home_is_login"] = True
    try:
        project = await core.create_project(base_url=base, with_outline=False)
        core.update_project(project["id"], {"settings": QUIET})
        core.set_agent_profile(project["id"], capabilities=["read_code"])
        events = core.hub.subscribe()
        run = await core.start_run(project["id"], options={"agent": True}, scenarios=[
            Scenario.from_yaml("name: Shop\nsteps:\n  - goto: /shop\n  - expect_text: Vegan menu\n")])
        await asyncio.wait_for(_wait(core, run["id"], 60), 60)
        while (event := await asyncio.wait_for(events.get(), 30))["type"] != "question":
            pass
        assert event["question"]["kind"] == "test_account"
        core.answer_question(event["question"]["id"], "", decline=True)
        seen = []
        for _ in range(200):
            status = core.run(run["id"])["status"]
            seen.append(status)
            if status in ("passed", "failed"):
                break
            await asyncio.sleep(0.2)
        assert "waiting_signin" not in seen and core.signin_requests(run["id"]) == [], seen
        detail = core.run_detail(run["id"])
        assert detail["status"] == "passed", detail
        assert any(n["code"] == "signin-declined" for n in detail["summary"]["notices"])
    finally:
        module.STATE["home_is_login"] = False


# --- 3. and 4. an issue from the run asked for, and the JSON list with its detail -------------------------------
def test_get_issue_shows_the_run_asked_for_and_lists_the_others(client, site):
    _, url = site
    first = tool(client, "test_website", url=url, wait_seconds=90, settings=QUIET, include_json=True,
                 scenarios="name: Menu\nsteps:\n  - goto: /shop\n  - expect_text: Gluten free\n")
    second = tool(client, "test_website", url=url, wait_seconds=90, settings=QUIET, include_json=True,
                  scenarios="name: Menu\nsteps:\n  - goto: /shop\n  - expect_text: Vegan menu\n"
                            "  - expect_text: Gluten free\n")
    run_a = json.loads(first.split("\nJSON: ", 1)[1])["run_id"]
    run_b = json.loads(second.split("\nJSON: ", 1)[1])["run_id"]
    issues = json.loads(tool(client, "list_issues", run_id=run_b, format="json"))["issues"]
    failure = next(i for i in issues if i["kind"] == "assertion")
    # 4: the JSON carries what get_issue prints
    assert "Gluten free" in failure["message"] and failure["step"] == 3, failure
    assert failure["screenshot"].startswith("/artifacts/") and Path(failure["screenshot_file"]).is_file(), failure
    assert failure["after_step"] and failure["occurrences"] == 1

    # 3: the same problem keeps its id; the newest run is shown, with the run named and the other run listed
    newest = tool(client, "get_issue", issue_id=failure["id"])
    assert f"Run: {run_b}" in newest and "failed at step 3" in newest, newest
    assert "Also seen in 1 other run(s)" in newest and f"run {run_a}" in newest and ": step 2" in newest, newest
    older = tool(client, "get_issue", issue_id=failure["id"], run_id=run_a)
    assert f"Run: {run_a}" in older and "failed at step 2" in older, older
    assert "not found in run nope" in tool(client, "get_issue", issue_id=failure["id"], run_id="nope")


# --- 5. text checks on the newest messages -------------------------------------------------------------------------
def test_within_and_last_parse_and_export():
    step = Step.parse({"expect_no_text": {"text": "Saturday", "within": {"css": ".message"}, "last": 1}})
    assert step.target.css == ".message" and step.target.last == 1 and step.value == "Saturday"
    assert Step.parse(step.to_raw()) == step
    assert step.label() == "expect_no_text Saturday within css='.message', last=1"
    code = to_pytest([Scenario(name="Chat", steps=[step])], "http://x")
    assert "page.locator('.message').last).not_to_contain_text('Saturday')" in code, code
    for bad, why in (({"expect_text": {"text": "a", "last": 1}}, "last needs within"),
                     ({"click": {"css": ".a", "last": 1}}, "use nth"),
                     ({"expect_text": {"text": "a", "within": ".m", "last": 0}}, "1 or more"),
                     ({"expect_text": {"text": "a", "within": ".m", "near": 1}}, "does not know near")):
        with pytest.raises(ValueError, match=why):
            Step.parse(bad)


CHAT = ("name: Chat\nsteps:\n  - goto: /chat\n  - click: {text: Type a message or ask something}\n"
        "  - fill: {target: {placeholder: Your message}, value: Book lunch for Tuesday}\n  - press: Enter\n"
        "  - expect_text: {text: lunch is booked, within: {css: .message.bot}, last: 1}\n"
        "  - expect_no_text: {text: Saturday, within: {css: .message}, last: 2}\n")


async def test_text_checks_can_look_at_the_newest_messages_only(core, site):
    _, base = site
    detail = await run(core, base, CHAT)
    assert detail["status"] == "passed", detail["results"][0]["steps"]

    detail = await run(core, base, CHAT + "  - expect_no_text: Saturday\n")
    error = failed_step(detail)["error"]
    assert "should not be on the page" in error and "within: TARGET, last: 1" in error, error

    detail = await run(core, base, CHAT.replace("last: 2", "last: 4"))
    error = failed_step(detail)["error"]
    assert "should not be in the last 4 css='.message'" in error and "It shows «Do you deliver" in error, error


# --- 6. not found: what is there -----------------------------------------------------------------------------------
async def test_a_field_that_shows_after_a_toggle_is_explained(core, site):
    _, base = site
    detail = await run(core, base, "name: Chat\nsteps:\n  - goto: /chat\n"
                                   "  - fill: {target: {placeholder: Your message}, value: Hello}\n")
    error = failed_step(detail)["error"]
    assert "could not find element: placeholder='Your message'" in error, error
    assert "button “Type a message or ask something”" in error and "No text field is visible" in error, error


# --- 7. and 8. failures quote errors and name the page -------------------------------------------------------------
async def test_a_failed_wait_quotes_the_error_bubble(core, site):
    _, base = site
    detail = await run(core, base, "name: Order\nsteps:\n  - goto: /order\n  - select: {target: {label: Day}, "
                                   "value: Saturday}\n  - click: {role: button, name: Place order}\n"
                                   "  - wait_for: {text: Order confirmed}\n")
    error = failed_step(detail)["error"]
    assert "could not find element" in error and "The page is now" in error, error
    assert "The page shows an error: «The kitchen does not operate on Saturdays»" in error, error


async def test_a_failed_check_names_the_start_page_and_a_redirect(core, site):
    _, base = site
    detail = await run(core, base, "name: Diet\nsteps:\n  - goto: /?diet=2\n  - expect_text: Vegan menu\n")
    error = failed_step(detail)["error"]
    assert "the start page (/) with the query ?diet=2, not another page" in error and "(Home" in error, error

    detail = await run(core, base, "name: Account\nsteps:\n  - goto: /account\n  - expect_text: Your orders\n")
    error = failed_step(detail)["error"]
    assert "(the scenario opened /account; the app moved to /login)" in error, error


# --- 9. a step indicator is not a loader ---------------------------------------------------------------------------
@pytest.mark.parametrize(("path", "stuck"), [("/chat", False), ("/loader", True)])
async def test_a_step_indicator_is_not_a_loading_screen(core, site, path, stuck):
    _, base = site
    detail = await run(core, base, f"name: Page\nsteps:\n  - goto: {path}\n  - expect_text: Step\n"
                       if path == "/chat" else f"name: Page\nsteps:\n  - goto: {path}\n")
    notes = [n for n in detail["summary"]["notices"] if n["code"].startswith("loading-stuck")]
    assert bool(notes) == stuck, detail["summary"]["notices"]


# --- 10. 429: the limit headers and the route group ----------------------------------------------------------------
def test_limit_headers_and_route_group():
    assert route_group("http://x/api/login/pending-company-selection") == "/api/login/*"
    assert route_group("http://x/api/login") == "/api/login" and route_group("http://x/") == ""
    found = limit_headers({"retry-after": "1", "x-ratelimit-limit": "5", "ratelimit-policy": "5;w=60",
                           "content-type": "application/json"})
    assert found == "ratelimit-policy: 5;w=60, retry-after: 1, x-ratelimit-limit: 5"


async def test_a_rate_limited_api_is_named_with_its_headers(core, site):
    _, base = site
    detail = await run(core, base, "name: Company\nsteps:\n  - goto: /rate\n  - expect_text: answer 429\n")
    note = next(n for n in detail["summary"]["notices"] if n["code"] == "throttled")
    assert "x-ratelimit-limit: 5" in note["detail"].lower() and "x-ratelimit-remaining: 0" in note["detail"].lower()
    assert "routes under /api/login/*" in note["detail"], note
