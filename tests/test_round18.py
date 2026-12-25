"""Round 18: regression tests for the seven items found against a storefront and its admin."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from leanqa.core import LeanQA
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

    helped = CliRunner().invoke(app, ["run", "--help"]).output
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
