"""Round 18: regression tests for the seven items found against a storefront and its admin."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.engine.runner import result_cause
from leanqa.mcp.server import delegate_test
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round18" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round18_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(autouse=True)
def fresh_state(site):
    site[0].reset()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(base: str, path: str, method: str = "GET", follow: bool = True) -> tuple[int, str]:
    request = urllib.request.Request(base + path, method=method)
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=15) as response:
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def test_every_get_route_answers_with_the_expected_status(site):
    _, base = site
    for path in ("/", "/shop/cart", "/pixel.png", "/login", "/forgot-password", "/admin/board", "/api/tasks",
                 "/reports/daily", "/slow-page", "/__log"):
        assert fetch(base, path)[0] == 200, path
    assert fetch(base, "/reports", follow=False)[0] == 302
    assert fetch(base, "/reports")[0] == 200
    assert fetch(base, "/nope")[0] == 404
    _, body = fetch(base, "/api/tasks")
    assert json.loads(body) == {"tasks": [{"id": 1, "title": "Write tests"}]}
    assert fetch(base, "/login", method="POST", follow=False)[0] == 302
    assert fetch(base, "/forgot-password", method="POST")[0] == 200


def test_cart_shifts_on_the_first_load_only(site):
    _, base = site
    assert "createElement" in fetch(base, "/shop/cart")[1]
    assert "createElement" not in fetch(base, "/shop/cart")[1]
    assert "createElement" not in fetch(base, "/shop/cart")[1]


def test_cart_shifts_on_every_load_with_shift_always(site):
    _, base = site
    for _ in range(3):
        assert "createElement" in fetch(base, "/shop/cart?shift=always")[1]


def test_slow_api_is_slow_the_first_time_only(site):
    _, base = site
    started = time.monotonic()
    assert fetch(base, "/api/slow")[0] == 200
    assert time.monotonic() - started >= 3
    started = time.monotonic()
    assert fetch(base, "/api/slow")[0] == 200
    assert time.monotonic() - started < 1


def test_writes_show_up_in_the_module_and_in_the_log(site):
    module, base = site
    assert fetch(base, "/api/tasks")[0] == 200
    assert fetch(base, "/api/tasks/1", method="PATCH")[0] == 200
    assert fetch(base, "/api/nudges/1/dismiss", method="POST")[0] == 200
    assert module.writes() == [
        {"method": "PATCH", "path": "/api/tasks/1"},
        {"method": "POST", "path": "/api/nudges/1/dismiss"},
    ]
    logged = json.loads(fetch(base, "/__log")[1])
    assert logged[0] == {"method": "GET", "path": "/api/tasks"}
    assert {"method": "PATCH", "path": "/api/tasks/1"} in logged
    assert {"method": "POST", "path": "/api/nudges/1/dismiss"} in logged
    assert all(entry["path"] != "/__log" for entry in logged)


# --- R18-1 / R18-2: a public, read-only request is not asked to sign in or to submit forms; the page the url names
# --- is opened, or the run is incomplete ----------------------------------------------------------------------
STOREFRONT = ("Public storefront only: home, menu, a product page, cart, contact, services, offers. Read-only look "
              "at every page. Do NOT submit any form and do not fuzz forms. Skip sign-in.")
CHAT = ("Public ordering chat page only: check the first two steps render and are usable. Do NOT submit any form "
        "or fuzz inputs. Skip sign-in.")
ADMIN = ("Admin panel read-only pass: open list screens only. Do NOT submit, create, edit or delete anything. "
         "Do not fuzz forms.")


def test_the_goals_that_rule_things_out_are_read():
    from leanqa.scenarios.intent import read_goal, without_negated

    for goal in (STOREFRONT, CHAT):
        assert read_goal(goal) == {"signin": "skip", "forms": False, "read_only": True}, goal
    assert read_goal(ADMIN) == {"signin": None, "forms": False, "read_only": True}
    left = without_negated(ADMIN).lower()
    assert "submit" not in left and "delete" not in left and "fuzz" not in left and "list screens" in left, left
    assert "form" not in without_negated(CHAT).lower() and "sign" not in without_negated(CHAT).lower()
    assert read_goal("Test as a visitor. Do not sign in.")["signin"] == "skip"
    assert read_goal("never log-in, don't login, without signing in")["signin"] == "skip"
    assert read_goal("public pages only")["signin"] == "skip"
    assert read_goal("Skip SIGNIN")["signin"] == "skip" and read_goal("skip sign in")["signin"] == "skip"


def test_a_goal_that_asks_for_forms_or_sign_in_is_not_read_as_ruling_them_out():
    from leanqa.scenarios.intent import read_goal, without_negated

    assert read_goal("test the contact form validation") == {"signin": None, "forms": None, "read_only": False}
    assert read_goal("sign in and check the dashboard") == {"signin": None, "forms": None, "read_only": False}
    assert without_negated("test the contact form validation") == "test the contact form validation"
    # a page that is "not found" is something to test, not a negation
    assert "not found" in without_negated("check the page not found handling")
    # what comes before a negation in the same clause still counts
    assert "contact form" in without_negated("test the contact form, never in production")


def test_a_negated_goal_word_plans_nothing_of_it():
    from leanqa.scenarios import generator

    for goal in (STOREFRONT, CHAT, ADMIN):
        planned, needs_flow = generator.scenarios_for_goal(goal)
        assert [s.name for s in planned] == [generator.START_PAGE_ONLY["name"]] and not needs_flow, goal
        assert generator.checks_for_goal(goal) == []
    assert [s.name for s in generator.scenarios_for_goal("test the contact form validation")[0]] == [
        "Forms survive bad input"]
    # "delete anything" in a negation is no journey; the same words asked for are
    assert generator.scenarios_for_goal("Do NOT delete anything")[1] is False
    assert generator.scenarios_for_goal("delete an item and check the list")[1] is True


def test_the_goal_regexes_take_the_hyphenated_spellings():
    from leanqa.engine import auth
    from leanqa.engine.checks.forms import GOAL_WANTS_FORMS
    from leanqa.scenarios import generator

    for text in ("sign-in as the owner", "log-in first", "sign-up flow"):
        assert auth.GOAL_NEEDS_SIGNIN.search(text), text
        assert generator.FLOW_HINT.search(text), text
    assert GOAL_WANTS_FORMS.search("the sign-up page")


def _ctx(goal: str = "", **options):
    from types import SimpleNamespace

    notices: list[str] = []
    return SimpleNamespace(
        options={"goal": goal, **options}, scope={}, spec=None, start_public=True, notices=notices,
        log=lambda *a, **k: None, notice=lambda code, *a, **k: notices.append(code))


def test_a_read_only_goal_wants_no_forms_and_a_skip_sign_in_goal_needs_no_account():
    from leanqa.engine import auth
    from leanqa.engine.checks.forms import read_only_goal

    for goal in (STOREFRONT, CHAT, ADMIN):
        assert read_only_goal(_ctx(goal)), goal
    assert not read_only_goal(_ctx("test the contact form validation"))
    assert read_only_goal(_ctx("", no_forms=True))
    assert auth._public_goal(_ctx(CHAT), "http://x/login")
    assert auth._public_goal(_ctx("Public pages. Skip sign in."), "http://x/login")
    assert not auth._public_goal(_ctx("sign in and check the dashboard"), "http://x/login")


class _Planned:
    """delegate_test with the run itself stubbed: what it planned and the options it passed on."""

    def __init__(self, text: str, started: dict) -> None:
        self.text, self.started = text, started

    @property
    def names(self) -> list[str]:
        return [s.name for s in self.started.get("scenarios") or []]

    @property
    def options(self) -> dict:
        return self.started.get("options") or {}

    def actions(self) -> list[str]:
        from leanqa.scenarios.scope import scenarios_for_scope

        scenarios = self.started.get("scenarios") or []
        scope = self.options.get("scope")
        if not scenarios and scope:  # core builds the scope's own scenarios when none came with it
            scenarios = scenarios_for_scope(scope["paths"], scope["checks"], follow_links=scope["follow_links"],
                                            selector=scope["selector"], start=scope.get("start", ""))
        return [step.action for s in scenarios for step in s.steps]


async def plan(core: LeanQA, monkeypatch, url: str, **kwargs) -> _Planned:
    from leanqa.mcp import server

    started: dict = {}

    async def start_run(project_id, scenarios=None, options=None, **_):
        started.update(scenarios=scenarios, options=options)
        return {"id": "stub"}

    async def no_wait(*args, **kwargs):
        return False

    monkeypatch.setattr(core, "start_run", start_run)
    monkeypatch.setattr(server, "_wait", no_wait)
    monkeypatch.setattr(server, "run_report", lambda *a, **k: "REPORT")
    text = await server.delegate_test(core, url=url, wait_seconds=0, **kwargs)
    return _Planned(text, started)


async def test_the_chat_goal_with_only_a_url_plans_no_forms_pack(core, monkeypatch):
    planned = await plan(core, monkeypatch, "http://127.0.0.1:9/chat/x", goal=CHAT)
    assert planned.names == ["Audit the start page"] and "fuzz_forms" not in planned.actions(), planned.text
    assert planned.options["signin"] == "skip" and planned.options["no_forms"] is True
    assert planned.options["start"] == "/chat/x"
    crawl = planned.started["scenarios"][0].steps[0].value
    assert crawl["start"][0] == "/chat/x", crawl


async def test_skip_checks_removes_the_pack_and_the_audit(core, monkeypatch):
    everything = await plan(core, monkeypatch, "http://127.0.0.1:9", goal="everything", approve_side_effects=True)
    assert "Forms survive bad input" in everything.names
    skipped = await plan(core, monkeypatch, "http://127.0.0.1:9", goal="everything", approve_side_effects=True,
                         skip_checks=["forms", "keyboard", "a11y"])
    assert "Forms survive bad input" not in skipped.names and "Keyboard-only navigation" not in skipped.names
    crawl = next(s for s in skipped.started["scenarios"] if s.name.startswith("Explore every page"))
    assert "a11y" not in crawl.steps[0].value["audits"] and "seo" in crawl.steps[0].value["audits"]
    assert "skip_checks left out" in skipped.text
    comma = await plan(core, monkeypatch, "http://127.0.0.1:9", goal="forms and validation", skip_checks="forms")
    assert comma.started == {} and "nothing was started" in comma.text, comma.text


async def test_skip_checks_is_taken_out_of_the_scope_after_the_defaults(core, monkeypatch):
    planned = await plan(core, monkeypatch, "http://127.0.0.1:9", paths=["/shop/cart"], approve_side_effects=True,
                         skip_checks=["forms", "clicks", "nope_check"])
    checks = planned.options["scope"]["checks"]
    assert "forms" not in checks and "clicks" not in checks and "seo" in checks, checks
    assert "fuzz_forms" not in planned.actions()
    assert "unknown check name" in planned.text and "nope_check" in planned.text
    only = await plan(core, monkeypatch, "http://127.0.0.1:9", paths=["/a"], checks=["forms"],
                      approve_side_effects=True, skip_checks="forms")
    assert only.started == {} and "nothing was started" in only.text
    typo = await plan(core, monkeypatch, "http://127.0.0.1:9", paths=["/a"], skip_checks=["formz"])
    assert typo.started == {} and "formz" in typo.text, typo.text


async def test_forms_are_planned_only_when_approved_or_named(core, monkeypatch):
    base = "http://127.0.0.1:9"
    unapproved = await plan(core, monkeypatch, base, paths=["/shop/cart"])
    assert "fuzz_forms" not in unapproved.actions() and "forms" not in unapproved.options["scope"]["checks"]
    assert ("PLAN: the forms check was left out: approve_side_effects is false. Pass approve_side_effects=true to "
            "run it, or checks=[..., \"forms\"] to be asked first.") in unapproved.text, unapproved.text
    approved = await plan(core, monkeypatch, base, paths=["/shop/cart"], approve_side_effects=True)
    assert "fuzz_forms" in approved.actions()
    named = await plan(core, monkeypatch, base, paths=["/shop/cart"], checks=["forms"])
    assert "fuzz_forms" in named.actions() and "left out" not in named.text, named.text
    by_goal = await plan(core, monkeypatch, base, goal="test the contact form validation")
    assert by_goal.names == ["Forms survive bad input"], by_goal.names
    default = await plan(core, monkeypatch, base)
    assert "Forms survive bad input" not in default.names and "Explore every page and audit it" in default.names
    # a goal that says no form is submitted wins over an approval and over the check's name
    refused = await plan(core, monkeypatch, base, paths=["/a"], checks=["forms", "seo"],
                         approve_side_effects=True, goal="Do NOT submit any form")
    assert "fuzz_forms" not in refused.actions() and refused.options["no_forms"] is True
    assert "the goal says no form is to be submitted" in refused.text, refused.text


async def test_a_project_file_that_allows_forms_counts_as_the_approval(core, monkeypatch, tmp_path):
    (tmp_path / "leanqa.yml").write_text("forms:\n  submit: true\n  hosts: [127.0.0.1]\n")
    planned = await plan(core, monkeypatch, "http://127.0.0.1:9", paths=["/a"], project_path=str(tmp_path))
    assert "fuzz_forms" in planned.actions(), planned.text


async def test_a_signin_value_that_means_nothing_starts_nothing(core, monkeypatch):
    planned = await plan(core, monkeypatch, "http://127.0.0.1:9", signin="bogus")
    assert planned.started == {} and '"skip"' in planned.text and '"ask"' in planned.text, planned.text
    assert (await plan(core, monkeypatch, "http://127.0.0.1:9", signin="skip")).options["signin"] == "skip"
    # "ask" is today's behaviour and wins over a goal that says to skip
    asked = await plan(core, monkeypatch, "http://127.0.0.1:9", goal=CHAT, signin="ask")
    assert "signin" not in asked.options


async def test_the_rest_twin_and_the_cli_take_both_options():
    from leanqa.server.app import AgentTest

    body = AgentTest(url="http://x", signin="skip", skip_checks=["forms"])
    assert body.signin == "skip" and body.skip_checks == ["forms"]
    from typer.testing import CliRunner

    from leanqa.cli import app

    # The help is drawn with colours and wrapped to the terminal on CI: read it plain and wide.
    raw = CliRunner().invoke(app, ["run", "--help"], env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "200"}).output
    helped = re.sub(r"\x1b\[[0-9;]*m", "", raw)
    assert "--signin" in helped and "--skip-check" in helped, helped


async def waited(core: LeanQA, timeout: float = 150) -> dict:
    run_id = core.db.one("SELECT id FROM runs ORDER BY created_at DESC LIMIT 1")["id"]
    await core.wait_run(run_id, timeout=timeout)
    return core.run_detail(run_id)


async def test_a_public_request_on_an_app_whose_front_page_is_private_asks_nothing(core, site):
    module, base = site
    module.STATE["private_root"] = True
    text = await delegate_test(core, url=base, goal=STOREFRONT, paths=["/shop/cart"], wait_seconds=140,
                               settings=QUIET)
    detail = await waited(core)
    # (the fixture's cart shifts on its first load, so the audits may fail the run: what matters is that it ran)
    assert detail["status"] in ("passed", "incomplete", "failed"), detail["status"]
    assert [r["status"] for r in detail["results"]] == ["passed"], [(r["name"], r["error"]) for r in detail["results"]]
    assert detail["summary"]["signed_in"] is False
    assert core.db.query("SELECT id FROM permissions WHERE run_id = ?", [detail["id"]]) == []
    assert "/shop/cart" in detail["summary"]["visited"], detail["summary"]["visited"]
    assert "signin-declined" not in [n["code"] for n in detail["summary"]["notices"]]
    assert module.writes() == [], module.writes()
    assert "WAITING" not in text.upper().split("\n")[0], text


async def test_the_page_the_url_names_is_opened_after_sign_in_was_skipped(core, site):
    module, base = site
    module.STATE["private_root"] = True
    await delegate_test(core, url=base + "/shop/cart", signin="skip", checks=["seo"], wait_seconds=140,
                        settings=QUIET)
    detail = await waited(core)
    assert "/shop/cart" in detail["summary"]["visited"], detail["summary"]["visited"]
    assert detail["status"] == "passed" and "requested_not_opened" not in detail["summary"], detail["summary"]
    codes = [n["code"] for n in detail["summary"]["notices"]]
    assert "signin-skip-asked" in codes and "signin-declined" not in codes, codes
    assert core.db.query("SELECT id FROM permissions WHERE run_id = ?", [detail["id"]]) == []


async def test_a_run_that_never_opened_the_page_it_was_given_is_incomplete(core, site):
    from leanqa.mcp.server import run_report

    _, base = site
    text = await delegate_test(core, url=base + "/nope-page", checks=["seo"], wait_seconds=140, settings=QUIET)
    detail = await waited(core)
    assert detail["status"] == "incomplete", (detail["status"], text)
    missing = detail["summary"]["requested_not_opened"]
    assert missing["path"] == "/nope-page" and "404" in missing["why"], missing
    report = run_report(core, detail["id"], "http://panel")
    assert "NOT OPENED: /nope-page was never opened (it answered 404), so this run says nothing about it." in report


async def test_sign_in_is_still_asked_when_nothing_says_to_skip_it(core, site):
    module, base = site
    module.STATE["private_root"] = True
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    events = core.hub.subscribe()
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Cart\nsteps:\n  - goto: /\n  - goto: /shop/cart\n  - expect_text: Your cart\n")],
        options={"goal": "sign in and check the cart"})
    asked = 0
    for _ in range(600):
        while not events.empty():
            event = events.get_nowait()
            if event["type"] == "signin.request":
                asked += 1
                core.answer_credentials(event["request"]["id"], None)
        if core.run(started["id"])["status"] in ("passed", "failed", "incomplete"):
            break
        await asyncio.sleep(0.1)
    assert asked == 1, asked
    detail = core.run_detail(started["id"])
    assert any(n["code"] == "signin-declined" for n in detail["summary"]["notices"]), detail["summary"]["notices"]


def test_given_scenarios_are_the_selection_and_may_open_other_pages():
    """A url with a path and the caller's own scenarios: those scenarios decide the pages, so the run is not
    called incomplete for leaving the url's page alone."""
    from types import SimpleNamespace

    from leanqa.engine.runner import _requested_not_opened

    ctx = SimpleNamespace(options={"start": "/shop/cart", "given_only": True}, sitemap={}, opened=set(), moved={},
                          redirects={}, untested={})
    assert _requested_not_opened(ctx) is None
    ctx.options = {"start": "/shop/cart"}
    assert _requested_not_opened(ctx) == {"path": "/shop/cart", "why": "no scenario opened it"}


# --- 3. an unapproved run changes nothing with its own clicks -------------------------------------------------------
BOARD_CRAWL = ("name: Board\nsteps:\n  - crawl: {start: ['/admin/board'], max_pages: 1, depth: 0, interact: true, "
               "audits: []}\n")


@pytest.mark.parametrize("label", ["Mark done", "Dismiss", "Review", "Approve", "Send", "Save changes",
                                   "mark as read", "Archive", "Publish", "Assign to me"])
def test_a_label_that_says_it_changes_data_is_recognised(label):
    from leanqa.engine import sidefx

    assert sidefx.writes_label(label), label


@pytest.mark.parametrize("label", ["Refresh", "Toggle view", "View details", "Address book", "Newsletter", "Next",
                                   "Close", "Search", "Reload", "Show more", "Filter", "Menu", "Today", "Back", "Sort order", "",
                                   # these open a dialog or a form first; a write they send at once is stopped
                                   # at the network instead (R14-5 needs "Add to cart" clicked)
                                   "Add to cart", "New task", "Book a table", "Order", "Edit", "Cancel",
                                   "Clear filters"])
def test_a_label_that_only_shows_things_is_not(label):
    from leanqa.engine import sidefx

    assert not sidefx.writes_label(label), label


def test_the_browser_and_python_read_one_list_of_write_labels():
    from leanqa.engine import js, sidefx

    assert sidefx.WRITE_LABEL_JS in js.ACTIONS and "__WRITE_LABEL__" not in js.ACTIONS


def test_approval_is_read_never_asked():
    from types import SimpleNamespace

    from leanqa.engine import sidefx

    def ctx(**kw):
        base = {"options": {}, "forms_allowed": None, "spec": None, "decisions": {}, "base_url": "http://x"}
        return SimpleNamespace(**{**base, **kw})

    assert not sidefx.approved(ctx())
    assert not sidefx.approved(ctx(forms_allowed=False))
    assert sidefx.approved(ctx(options={"auto_approve": True}))
    assert sidefx.approved(ctx(forms_allowed=True))
    assert sidefx.approved(ctx(decisions={"submit_forms": True}))
    assert not sidefx.approved(ctx(decisions={"submit_forms": False}))


async def test_an_unapproved_run_clicks_no_write_and_lets_none_through(core, site):
    module, base = site
    detail = await run(core, base, BOARD_CRAWL)
    summary = detail["summary"]
    # only the page's own call (it is sent again each time LeanQA reopens the page)
    assert {(w["method"], w["path"]) for w in module.writes()} == {("POST", "/api/query")}, module.writes()
    assert any(e["method"] == "GET" and e["path"] == "/api/tasks" for e in module.STATE["log"]), "Refresh not clicked"
    writes = summary["writes"]
    assert writes["left_alone"] >= 3, writes
    assert [(b["method"], b["path"], b["control"]) for b in writes["blocked"]] == [
        ("POST", "/api/prefs", "«Toggle view» (button)")], writes["blocked"]
    assert [i for i in detail["issues"] if "prefs" in json.dumps(i)] == [], detail["issues"]
    assert not any(w["path"] == "/api/prefs" for w in writes["grouped"]), writes["grouped"]
    notice = next(n for n in summary["notices"] if n["code"] == "writes-not-approved")
    assert notice["level"] == "info" and "Mark done" in notice["detail"] and "approve_side_effects=true" in notice["detail"]


async def test_the_report_says_what_an_unapproved_run_held_back(core, site):
    from leanqa.mcp.server import run_report

    _, base = site
    detail = await run(core, base, BOARD_CRAWL)
    report = run_report(core, detail["id"], "http://panel")
    assert "WRITES HELD BACK:" in report and "1 request(s) blocked" in report, report


async def test_an_approved_run_clicks_everything_as_before(core, site):
    module, base = site
    detail = await run(core, base, BOARD_CRAWL, options={"auto_approve": True})
    seen = {(w["method"], w["path"]) for w in module.writes()}
    assert {("PATCH", "/api/tasks/1"), ("POST", "/api/nudges/1/dismiss"), ("POST", "/api/notices/1/review"),
            ("POST", "/api/prefs")} <= seen, seen
    writes = detail["summary"]["writes"]
    assert writes["blocked"] == [] and writes["left_alone"] == 0, writes
    assert "writes-not-approved" not in [n["code"] for n in detail["summary"]["notices"]]


MARK_DONE = "name: Done\n{tags}steps:\n  - goto: /admin/board\n  - click: Mark done\n"


async def test_a_step_a_model_wrote_does_not_press_a_button_that_changes_data(core, site):
    module, base = site
    detail = await run(core, base, MARK_DONE.format(tags="tags: [ai]\n"))
    steps = detail["results"][0]["steps"]
    assert steps[1]["status"] == "skipped" and "its label says it changes data" in steps[1]["note"], steps
    assert [w["method"] for w in module.writes() if w["path"].startswith("/api/tasks")] == []


async def test_a_step_the_caller_wrote_is_never_held_back(core, site):
    module, base = site
    await run(core, base, MARK_DONE.format(tags=""))
    assert ("PATCH", "/api/tasks/1") in {(w["method"], w["path"]) for w in module.writes()}
    detail = await run(core, base, MARK_DONE.format(tags="tags: [ai]\n"), options={"auto_approve": True})
    assert detail["results"][0]["steps"][1]["status"] == "passed"


# --- 6. a declined permission is asked once and said once ---------------------------------------------------------
async def test_a_question_answered_in_a_run_is_not_asked_again(core, settings, db):
    from leanqa.engine.context import RunContext

    project = await core.create_project(base_url="http://127.0.0.1:9")
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: X\nsteps:\n  - wait: 1\n")])
    await core.wait_run(started["id"], timeout=60)
    run_id = started["id"]
    ctx = RunContext(run_id=run_id, project=project, settings=settings, db=db, emit=lambda _e: None,
                     ask_permission=None)  # type: ignore[arg-type]
    core.contexts[run_id] = ctx
    events = core.hub.subscribe()
    asking = asyncio.ensure_future(core.ask_permission(project["id"], run_id, "run_command", "start the app"))
    while True:
        event = await asyncio.wait_for(events.get(), 5)
        if event["type"] == "permission.request":
            break
    core.answer_permission(event["permission"]["id"], False)
    assert await asking is False
    status = core.run(run_id)["status"]
    assert await asyncio.wait_for(core.ask_permission(project["id"], run_id, "run_command", "start the app"), 2) is False
    assert await asyncio.wait_for(core.ask_permission(project["id"], run_id, "run_command", "start the app"), 2) is False
    assert core.run(run_id)["status"] == status
    assert len(db.query("SELECT id FROM permissions WHERE run_id = ?", [run_id])) == 1
    assert events.empty() or all(e["type"] != "permission.request" for e in _drain(events))
    again = [e for e in _events(db, run_id) if "already answered in this run" in e.get("message", "")]
    assert len(again) == 1 and "start the app" in again[0]["message"], again
    other = asyncio.ensure_future(core.ask_permission(project["id"], run_id, "run_command", "another command"))
    await asyncio.sleep(0.3)
    assert not other.done()  # a different question is still asked
    request = db.one("SELECT id FROM permissions WHERE run_id = ? AND detail = ?", [run_id, "another command"])
    core.answer_permission(request["id"], True)
    assert await other is True


def _drain(queue: asyncio.Queue) -> list[dict]:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def _events(db, run_id: str) -> list[dict]:
    return db.run_events(run_id)


async def test_a_declined_forms_permission_is_one_row_and_one_refusal_line(core, site):
    module, base = site
    scenario = ("name: Forms twice\nsteps:\n  - fuzz_forms: {max_forms: 1}\n  - goto: /\n"
                "  - fuzz_forms: {max_forms: 1}\n")
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    events = core.hub.subscribe()
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(scenario)])
    asked = 0
    for _ in range(900):
        while not events.empty():
            event = events.get_nowait()
            if event["type"] == "permission.request":
                asked += 1
                core.answer_permission(event["permission"]["id"], False)
        if core.run(started["id"])["status"] in ("passed", "failed", "incomplete"):
            break
        await asyncio.sleep(0.1)
    detail = core.run_detail(started["id"])
    run_id = started["id"]
    assert asked == 1 and len(core.db.query("SELECT id FROM permissions WHERE run_id = ?", [run_id])) == 1
    notes = [s["note"] for s in detail["results"][0]["steps"] if s["status"] == "skipped"]
    assert notes == ["permission to submit forms was denied",
                     "skipped: submitting forms was declined earlier in this run"], detail["results"][0]["steps"]
    refusals = [e for e in _events(core.db, run_id) if "permission to submit forms was denied" in e.get("message", "")]
    assert len(refusals) == 1, refusals


# --- 7. a model's check is the app's defect only when it held before; expect_url understands a redirect ------------
HIDDEN_HEADING = "name: Archive\n{tags}steps:\n  - goto: /admin/board\n  - expect_text: Archived tasks\n"


def _assertion_issues(detail: dict) -> list[dict]:
    return [i for i in detail["issues"] if i["kind"] == "assertion"]


async def run_in(core: LeanQA, project_id: str, text: str, **options) -> dict:
    """Another run of the same project (``run`` makes a new project each time)."""
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


async def test_a_model_check_on_text_in_a_collapsed_section_is_unverified_not_a_defect(core, site):
    from leanqa.mcp.server import run_report

    _, base = site
    detail = await run(core, base, HIDDEN_HEADING.format(tags="tags: [ai]\n"))
    result = detail["results"][0]
    assert result["status"] == "failed"
    # a closed <details> has no innerText, so LeanQA's lookup finds the heading absent rather than hidden
    assert "expected to see the text “Archived tasks”" in result["error"], result["error"]
    assert result["error"].split(": ", 1)[1].startswith("unverified expectation (written by a model"), result["error"]
    assert result_cause(result) == "scenario"
    (issue,) = _assertion_issues(detail)
    assert issue["title"] == "Unverified expectation in scenario “Archive” (step 2)", issue["title"]
    assert issue["severity"] == "medium"  # as every model-written failure: the label and the cause say more
    assert issue["details"]["unverified"] is True and issue["details"]["cause"] == "scenario"
    assert issue["description"].startswith("This check was written by a model and has never been seen to hold"), issue
    assert detail["summary"]["unverified_expectations"] == 1
    assert detail["status"] != "failed", detail["status"]
    report = run_report(core, detail["id"], "http://panel")
    assert "UNVERIFIED: 1 expectation(s) written by a model failed without ever having held" in report, report


async def test_the_callers_own_check_on_hidden_text_still_fails_as_the_apps(core, site):
    _, base = site
    detail = await run(core, base, HIDDEN_HEADING.format(tags=""))
    result = detail["results"][0]
    assert result["status"] == "failed" and "expected to see the text “Archived tasks”" in result["error"]
    assert "unverified" not in result["error"]
    assert result_cause(result) == "app"
    (issue,) = _assertion_issues(detail)
    assert issue["title"] == "Scenario “Archive” failed at step 2" and issue["severity"] == "high", issue
    assert "unverified" not in issue["details"] and "unverified_expectations" not in detail["summary"]
    assert detail["status"] == "failed"


@pytest.fixture(scope="module")
def hidden_site():
    """The round 9 site: its /hidden-text page holds text that is in the page but hidden (display: none, faded...)."""
    spec = importlib.util.spec_from_file_location("round9_server_for_18",
                                                  Path(__file__).parent / "fixtures" / "round9" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


async def test_a_model_check_on_hidden_text_is_unverified_and_keeps_the_hidden_explanation(core, hidden_site):
    text = "name: Offers\n{tags}steps:\n  - goto: /hidden-text\n  - expect_text: Secret offer\n"
    detail = await run(core, hidden_site, text.format(tags="tags: [ai]\n"))
    result = detail["results"][0]
    assert result["status"] == "failed"
    assert "the text is in the page, but hidden" in result["error"], result["error"]
    assert result["error"].split(": ", 1)[1].startswith("unverified expectation"), result["error"]
    assert result_cause(result) == "scenario"
    (issue,) = _assertion_issues(detail)
    assert issue["severity"] == "medium" and issue["details"]["unverified"] is True
    assert detail["summary"]["unverified_expectations"] == 1 and detail["status"] != "failed"
    # the caller's own check on the same hidden text is unchanged: it fails as the app's
    detail = await run(core, hidden_site, text.format(tags=""))
    result = detail["results"][0]
    assert "the text is in the page, but hidden" in result["error"] and "unverified" not in result["error"]
    assert result_cause(result) == "app" and detail["status"] == "failed"


REDIRECT_PLAIN = "name: {name}\n{tags}steps:\n  - goto: {goto}\n  - expect_url: \"{expect}\"\n"


async def test_a_model_address_that_a_redirect_replaces_is_a_scenario_problem_naming_it(core, site):
    _, base = site
    # "/reports?x=1" is the address the scenario opened; the app sends it to /reports/daily, query dropped
    for expect in ("re:/reports$", "/reports?x=1"):
        detail = await run(core, base, REDIRECT_PLAIN.format(name="Reports", tags="tags: [ai]\n",
                                                             goto="/reports?x=1", expect=expect))
        result = detail["results"][0]
        assert result["status"] == "failed"
        assert "the app redirects /reports to /reports/daily (it is " in result["error"], result["error"]
        assert "unverified" not in result["error"]
        assert result_cause(result) == "scenario", expect
        assert detail["status"] != "failed"
        (issue,) = _assertion_issues(detail)
        assert issue["details"]["cause"] == "scenario" and not issue["details"].get("unverified")
    # an address the redirect does not explain is a guess nobody saw hold, not an app defect either
    detail = await run(core, base, REDIRECT_PLAIN.format(name="Weekly", tags="tags: [ai]\n", goto="/reports",
                                                         expect="/reports/weekly"))
    result = detail["results"][0]
    assert "redirects" not in result["error"], result["error"]
    assert result["error"].split(": ", 1)[1].startswith("unverified expectation"), result["error"]
    assert result_cause(result) == "scenario"
    assert detail["summary"]["unverified_expectations"] == 1


async def test_the_callers_address_that_a_redirect_replaces_is_a_scenario_problem_naming_it(core, site):
    _, base = site
    detail = await run(core, base, REDIRECT_PLAIN.format(name="Reports", tags="", goto="/reports",
                                                         expect="re:/reports$"))
    result = detail["results"][0]
    assert result["status"] == "failed"
    assert "the app redirects /reports to /reports/daily" in result["error"], result["error"]
    assert result_cause(result) == "scenario"
    (issue,) = _assertion_issues(detail)
    assert issue["details"]["cause"] == "scenario" and issue["severity"] == "medium", issue
    assert "unverified_expectations" not in detail["summary"]
    # a caller's address no redirect explains stays the app's, as before
    detail = await run(core, base, REDIRECT_PLAIN.format(name="Weekly", tags="", goto="/reports",
                                                         expect="/reports/weekly"))
    assert result_cause(detail["results"][0]) == "app" and detail["status"] == "failed"


BOARD_TITLE = "name: Board\ntags: [ai]\nsteps:\n  - goto: /admin/board\n  - expect_text: Board\n"


async def test_a_model_check_that_held_in_an_earlier_run_is_a_regression_when_it_fails(core, site):
    module, base = site
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    first = await run_in(core, project["id"], BOARD_TITLE)
    assert first["results"][0]["status"] == "passed", first["results"][0]["error"]
    stored = core.project(project["id"])["analysis"]["held_expectations"]
    assert stored and all(isinstance(t, float) for t in stored.values()), stored
    module.STATE["board_title"] = "Tasks"
    second = await run_in(core, project["id"], BOARD_TITLE)
    result = second["results"][0]
    assert result["status"] == "failed"
    assert "(this expectation held before: in an earlier run)" in result["error"], result["error"]
    assert "unverified" not in result["error"]
    assert result_cause(result) == "app"
    (issue,) = _assertion_issues(second)
    assert issue["title"] == "Scenario “Board” failed at step 2" and not issue["details"].get("unverified"), issue
    assert "unverified_expectations" not in second["summary"]
    assert set(stored) <= set(core.project(project["id"])["analysis"]["held_expectations"])
    # a project that never saw it hold treats the same failure as a guess
    other = await run(core, base, BOARD_TITLE)
    assert other["results"][0]["error"].split(": ", 1)[1].startswith("unverified expectation")


async def test_a_check_that_held_earlier_in_the_run_is_a_regression_when_it_fails_later(core, site):
    _, base = site
    scenarios = [  # the caller's passing check proves "Ready" on the board; the model's later one then fails
        Scenario.from_yaml("name: Looks\nsteps:\n  - goto: /admin/board\n  - expect_text: Ready\n"),
        Scenario.from_yaml("name: Stale\ntags: [ai]\nsteps:\n  - goto: /admin/board\n  - click: Refresh\n"
                           "  - expect_text: Ready\n"),
    ]
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=scenarios)
    await core.wait_run(started["id"], timeout=120)
    detail = core.run_detail(started["id"])
    stale = next(r for r in detail["results"] if r["name"] == "Stale")
    assert stale["status"] == "failed" and stale["steps"][1]["status"] == "passed", stale["steps"]
    assert "(this expectation held before: earlier in this run)" in stale["error"], stale["error"]
    assert "unverified" not in stale["error"] and result_cause(stale) == "app"
    assert "unverified_expectations" not in detail["summary"]


async def test_a_run_stores_what_held_and_keeps_the_older_entries(core, site):
    _, base = site
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    await run_in(core, project["id"], BOARD_TITLE)
    first = dict(core.project(project["id"])["analysis"]["held_expectations"])
    await run_in(core, project["id"], "name: Cart\ntags: [ai]\nsteps:\n  - goto: /shop/cart?shift=always\n"
                                      "  - expect_text: Your cart\n")
    merged = core.project(project["id"])["analysis"]["held_expectations"]
    assert set(first) < set(merged), (first, merged)


def test_a_held_key_is_one_assertion_on_one_page():
    from leanqa.engine.runner import held_key
    from leanqa.scenarios.model import Step

    a = Step.parse({"expect_text": "  Board  "})
    assert held_key(a, "http://x/admin/board?y=1") == held_key(Step.parse({"expect_text": "board"}),
                                                               "http://x/admin/board")
    assert held_key(a, "http://x/admin/board") != held_key(a, "http://x/admin/other")
    assert held_key(a, "http://x/") != held_key(Step.parse({"expect_no_text": "board"}), "http://x/")


# --- 8. a timing issue needs two more measurements, and the result carries the host load ----------------------------
PERF_SETTINGS = {"auto_audit": False, "step_timeout_ms": 12000}
CALM = {"load1": 0.4, "cpus": 8, "per_cpu": 0.05, "busy": False}
BUSY = {"load1": 55.0, "cpus": 8, "per_cpu": 6.88, "busy": True}
CART_ONCE = "name: Cart\nsteps:\n  - goto: /shop/cart\n  - audit: [perf]\n"
CART_ALWAYS = "name: Cart\nsteps:\n  - goto: /shop/cart?shift=always\n  - audit: [perf]\n"


def _perf_issues(detail: dict, metric: str) -> list[dict]:
    return [i for i in detail["issues"] if i["kind"] == "perf" and i["details"].get("metric") == metric]


def _log_lines(core: LeanQA, detail: dict) -> list[str]:
    return [e.get("message", "") for e in _events(core.db, detail["id"])]


async def test_a_layout_shift_that_does_not_come_back_on_reload_is_not_filed(core, site):
    _, base = site
    detail = await run(core, base, CART_ONCE, PERF_SETTINGS)
    assert _perf_issues(detail, "cls") == [], _perf_issues(detail, "cls")
    lines = [m for m in _log_lines(core, detail) if m.startswith("perf:") and "cls was" in m]
    assert len(lines) == 1 and "not filed" in lines[0], lines
    assert "and 0, 0 when measured again" in lines[0], lines[0]  # the two later loads, named
    assert not any("cls" in m and "filed at" in m for m in _log_lines(core, detail))


async def test_a_layout_shift_on_every_load_is_filed_from_the_median_with_its_samples(core, site, monkeypatch):
    from leanqa.engine import hostload

    monkeypatch.setattr(hostload, "sample", lambda: CALM)
    _, base = site
    detail = await run(core, base, CART_ALWAYS, PERF_SETTINGS)
    [issue] = _perf_issues(detail, "cls")
    samples = issue["details"]["samples"]
    assert len(samples) == 3 and all(value > 0.1 for value in samples), samples
    assert "Median of 3 loads" in issue["description"], issue["description"]
    assert issue["details"]["value"] == sorted(samples)[1]
    assert issue["details"]["metrics"]["cls"] == samples[0]  # details.metrics stays the first load
    assert issue["severity"] in ("low", "medium") and not issue["details"].get("busy_host")
    assert issue["details"]["host_load"] == CALM


async def test_the_host_load_is_attached_where_the_system_gives_one(core, site):
    from leanqa.engine import hostload

    _, base = site
    detail = await run(core, base, CART_ALWAYS, PERF_SETTINGS)
    [issue] = _perf_issues(detail, "cls")
    if hostload.sample() is None:
        pytest.skip("this system has no load average")
    assert set(issue["details"]["host_load"]) == {"load1", "cpus", "per_cpu", "busy"}
    assert set(detail["summary"]["host"]) == {"load_start", "load_max", "load_end", "cpus", "busy"}


async def test_a_busy_machine_makes_a_timing_issue_info_and_the_report_says_so(core, site, monkeypatch):
    from leanqa.engine import hostload
    from leanqa.mcp.server import run_report

    monkeypatch.setattr(hostload, "sample", lambda: BUSY)
    _, base = site
    detail = await run(core, base, CART_ALWAYS, PERF_SETTINGS)
    [issue] = _perf_issues(detail, "cls")
    assert issue["severity"] == "info" and issue["details"]["busy_host"] is True
    assert "Measured while this machine was busy (load 55 on 8 CPUs)" in issue["description"]
    assert issue["details"]["host_load"] == BUSY
    assert detail["summary"]["host"]["busy"] is True and detail["summary"]["host"]["load_max"] == 55.0
    assert [n["code"] for n in detail["summary"]["notices"]].count("busy-host") == 1
    report = run_report(core, detail["id"], "http://panel")
    assert "HOST: this machine was busy during the run (load up to 55 on 8 CPUs); timings were filed as info only." \
        in report
    assert any("this machine is busy (load 55 on 8 CPUs)" in m and "unreliable" in m for m in _log_lines(core, detail))


async def test_an_idle_machine_is_in_the_summary_and_not_in_the_report(core, site, monkeypatch):
    from leanqa.engine import hostload
    from leanqa.mcp.server import run_report

    loads = iter([0.2, 0.9, 0.5] + [0.5] * 50)
    monkeypatch.setattr(hostload, "sample", lambda: {**CALM, "load1": next(loads)})
    _, base = site
    detail = await run(core, base, CART_ALWAYS, PERF_SETTINGS)
    host = detail["summary"]["host"]
    assert host["load_start"] == 0.2 and host["load_max"] == 0.9 and host["cpus"] == 8 and host["busy"] is False
    assert "load_end" in host
    assert "busy-host" not in [n["code"] for n in detail["summary"]["notices"]]
    assert "HOST:" not in run_report(core, detail["id"], "http://panel")
    [issue] = _perf_issues(detail, "cls")
    assert issue["severity"] != "info"


def test_the_load_sample_is_none_where_the_system_has_no_load_average(monkeypatch):
    import os

    from leanqa.engine import hostload

    def refuse():
        raise OSError("no load average")

    monkeypatch.setattr(os, "getloadavg", refuse)
    assert hostload.sample() is None
    monkeypatch.delattr(os, "getloadavg")
    assert hostload.sample() is None


def test_the_load_sample_is_per_cpu_and_busy_above_one_and_a_half(monkeypatch):
    import os

    from leanqa.engine import hostload

    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(os, "getloadavg", lambda: (5.0, 1.0, 1.0))
    assert hostload.sample() == {"load1": 5.0, "cpus": 4, "per_cpu": 1.25, "busy": False}
    monkeypatch.setattr(os, "getloadavg", lambda: (6.126, 1.0, 1.0))
    busy = hostload.sample()
    assert busy == {"load1": 6.13, "cpus": 4, "per_cpu": 1.53, "busy": True}


def test_the_run_keeps_the_start_the_highest_and_the_latest_load(monkeypatch):
    from types import SimpleNamespace

    from leanqa.engine import hostload

    ctx = SimpleNamespace(host_load={})
    for load in (1.0, 9.0, 2.0):
        monkeypatch.setattr(hostload, "sample", lambda load=load: {"load1": load, "cpus": 2, "per_cpu": load / 2,
                                                                  "busy": load / 2 > 1.5})
        hostload.note(ctx)
    assert ctx.host_load == {"load_start": 1.0, "load_max": 9.0, "load_end": 2.0, "cpus": 2, "busy": True}


SLOW_PAGE = "name: Slow\nsteps:\n  - goto: {path}\n  - wait: 5000\n"


def _slow_calls(detail: dict) -> list[dict]:
    return [i for i in detail["issues"] if i["kind"] == "perf" and i["title"].startswith("Slow API call")]


async def test_an_api_call_slow_only_once_is_not_filed(core, site):
    module, base = site
    detail = await run(core, base, SLOW_PAGE.format(path="/slow-page"), PERF_SETTINGS)
    assert _slow_calls(detail) == [], _slow_calls(detail)
    lines = [m for m in _log_lines(core, detail) if m.startswith("api: GET") and "not filed" in m]
    assert len(lines) == 1 and "/api/slow" in lines[0] and "when asked again" in lines[0], lines
    assert module.STATE["slow_calls"] == 3  # the page's call and the two it was asked again


async def test_an_api_call_slow_every_time_is_filed_with_every_measurement(core, site):
    module, base = site
    detail = await run(core, base, SLOW_PAGE.format(path="/slow-page-always"), PERF_SETTINGS)
    [issue] = _slow_calls(detail)
    assert "Median of 3 calls" in issue["description"], issue["description"]
    assert len(issue["details"]["samples"]) == 3 and all(ms >= 3000 for ms in issue["details"]["samples"])
    assert module.STATE["slow_calls"] == 3


def _fake_call(method: str, ms: int, replay_ms: list[int] | None = None):
    """What ``ApiChecks._timing`` reads: a finished response with a timing, and a page whose context can ask again."""
    from types import SimpleNamespace

    asked: list[str] = []
    notes: list[str] = []
    answers = iter(replay_ms or [])

    class Answer:
        ok, status = True, 200

        async def body(self):
            return b""

        async def dispose(self):
            return None

    class Client:
        async def get(self, url, headers=None, timeout=None):
            asked.append(url)
            await asyncio.sleep(next(answers) / 1000)
            return Answer()

    async def finished():
        return None

    async def all_headers():
        return {"accept": "*/*", ":authority": "x", "host": "x", "cookie": "a=b"}

    ctx = SimpleNamespace(log=lambda message, level="info": notes.append(message), throttled_until=0, host_load={},
                          notice=lambda *a, **k: None)
    from leanqa.engine.checks.api import ApiChecks

    watch = ApiChecks(ctx)
    watch.endpoints["k"] = {}
    monitor = SimpleNamespace(pending=[], remeasuring=0,
                              page=SimpleNamespace(context=SimpleNamespace(request=Client())))
    request = SimpleNamespace(method=method, timing={"responseEnd": ms}, all_headers=all_headers, headers={})
    response = SimpleNamespace(url="http://x/api/slow", finished=finished, status=200)
    return watch, monitor, request, response, asked, notes


async def test_a_slow_write_is_not_sent_again_and_says_it_was_measured_once(monkeypatch):
    from leanqa.engine import hostload

    monkeypatch.setattr(hostload, "sample", lambda: CALM)
    watch, monitor, request, response, asked, notes = _fake_call("POST", 4000)
    await watch._timing(monitor, request, response, "k", "POST http://x/api/slow", "http://x/")
    assert asked == []
    [finding] = monitor.pending
    assert "(measured once: a write is not sent again)" in finding.description
    assert finding.details["samples"] == [4000] and finding.severity == "low"
    assert any("a write is not sent twice" in m for m in notes)


async def test_a_slow_read_that_fails_when_asked_again_keeps_the_first_measure(monkeypatch):
    from leanqa.engine import hostload

    monkeypatch.setattr(hostload, "sample", lambda: CALM)
    watch, monitor, request, response, asked, notes = _fake_call("GET", 4000)

    class Refusing:
        async def get(self, *args, **kwargs):
            raise RuntimeError("connection reset")

    monitor.page.context.request = Refusing()
    await watch._timing(monitor, request, response, "k", "GET http://x/api/slow", "http://x/")
    [finding] = monitor.pending
    assert "(could not be measured again)" in finding.description and finding.details["samples"] == [4000]


async def test_a_busy_machine_makes_a_slow_write_info(monkeypatch):
    from leanqa.engine import hostload

    monkeypatch.setattr(hostload, "sample", lambda: BUSY)
    watch, monitor, request, response, asked, notes = _fake_call("PUT", 9000)
    await watch._timing(monitor, request, response, "k", "PUT http://x/api/slow", "http://x/")
    [finding] = monitor.pending
    assert finding.severity == "info" and finding.details["busy_host"] is True
    assert "Measured while this machine was busy (load 55 on 8 CPUs)" in finding.description
