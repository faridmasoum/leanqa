"""Round-10 fixes, from a run against a Laravel + Vue 3 SPA: a folder binds to its own project even when another
checkout was served at the same address, the coding agent's test account is used whole and kept, a scenario that
opens the sign-in page while signed in is told so (and can start signed out), a fill never lands on a link, text a
person can scroll to is shown, a failure quotes the visible heading and a real status message, the summary keeps app
defects apart from scenario problems, a failure carries the element's box and style, the wait hint counts start-up,
and a TOTP secret signs in through mandatory two-step verification."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import tool

from leanqa.core import LeanQA
from leanqa.engine import totp
from leanqa.engine.build import git_build
from leanqa.engine.progress import Progress
from leanqa.mcp.server import agent_connect, run_json, run_report, signin_line
from leanqa.scenarios.model import Scenario, ScenarioError
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round10" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round10_server", FIXTURE)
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


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def failed_step(detail: dict) -> dict:
    return next(s for s in detail["results"][0]["steps"] if s["status"] == "failed")


def git_repo(folder: Path, branch: str) -> Path:
    folder.mkdir()
    for args in (["init", "-q", "-b", branch], ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit",
                                                 "-q", "--allow-empty", "-m", "start"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)
    return folder


# --- 1. a folder is its own project, whatever was served at the address before ------------------------------------
async def test_a_folder_binds_to_its_own_project_not_to_another_checkout_at_the_same_address(core, tmp_path):
    url = "http://127.0.0.1:8031"
    first = git_repo(tmp_path / "import_vision", "fix/platform-import-vision")
    second = git_repo(tmp_path / "channels", "feature/voice-fast-mode")
    one = await agent_connect(core, project_path=str(first), url=url)
    two = await agent_connect(core, project_path=str(second), url=url)
    id_one = one.split("Project ", 1)[1].split(":", 1)[0]
    id_two = two.split("Project ", 1)[1].split(":", 1)[0]
    assert id_one != id_two
    assert f": channels ({second.resolve()})" in two
    assert "was registered for import_vision" in two and "is a new project" in two
    assert git_build(core.project(id_two)["path"])["branch"] == "feature/voice-fast-mode"
    # connecting again with the folder finds it, and says nothing more
    again = await agent_connect(core, project_path=str(second), url=url)
    assert f"Project {id_two}:" in again and "was registered for" not in again
    # an address alone picks the project that was used last
    core.db.insert("runs", {"project_id": id_one, "status": "passed"})
    assert core.find_project_by_url(url)["id"] == id_one


# --- 2. the agent's test account is used whole, kept, and not asked for again -------------------------------------
async def agent_run(core: LeanQA, project_id: str, text: str, account: dict | None) -> tuple[dict, list[str]]:
    """A run the coding agent started: a test_account REQUEST gets ``account``, a SIGNIN request is skipped."""
    asked: list[str] = []
    queue = core.hub.subscribe()

    async def answer() -> None:
        while True:
            event = await queue.get()
            if event["type"] == "question":
                asked.append(event["question"]["kind"])
                core.answer_question(event["question"]["id"], json.dumps(account or {}), decline=account is None)
            elif event["type"] == "signin.request":
                asked.append("signin")
                core.answer_credentials(event["request"]["id"], None)

    task = asyncio.create_task(answer())
    try:
        started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(text)], options={"agent": True})
        await core.wait_run(started["id"], timeout=120)
    finally:
        task.cancel()
        core.hub.unsubscribe(queue)
    return core.run_detail(started["id"]), asked


async def seeded_project(core: LeanQA, base: str) -> str:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    core.db.update("projects", project["id"], {"analysis": {"data": {"accounts": [
        {"identifier": SEEDED_ACCOUNT, "kind": "email", "role": "admin", "source": "database/seeders/UserSeeder.php"}]}}})
    core.set_agent_profile(project["id"], capabilities=["read_code"])
    return project["id"]


DASHBOARD_CHECK = "name: Dashboard\nsteps:\n  - goto: /dashboard/main\n  - expect_text: Today's orders\n"
SEEDED_ACCOUNT = "admin@example.com"


async def test_the_agents_test_account_is_used_whole_and_kept_for_the_next_run(core, site):
    module, base = site
    project_id = await seeded_project(core, base)
    detail, asked = await agent_run(core, project_id, DASHBOARD_CHECK,
                                    {"identifier": module.USER, "password": module.PASSWORD})
    assert asked == ["test_account"], asked  # one request, no SIGNIN after it
    assert detail["status"] == "passed", [r["error"] for r in detail["results"]]
    logs = [e["message"] for e in core.db.run_events(detail["id"]) if e.get("type") == "log"]
    assert any(f"using the test account {module.USER} the coding agent gave (instead of the" in m for m in logs), logs
    assert core.project(project_id)["settings"]["signin"]["identifier"] == module.USER
    again, asked = await agent_run(core, project_id, DASHBOARD_CHECK, None)
    assert asked == [] and again["status"] == "passed", (asked, [r["error"] for r in again["results"]])


# --- 3. a scenario that signs in itself while LeanQA already did ---------------------------------------------------
OWN_LOGIN = """name: Own login
{extra}steps:
  - goto: /login
  - fill: {{target: {{label: Email}}, value: "{user}"}}
  - fill: {{target: {{label: Password}}, value: "{password}"}}
  - press: Enter
  - expect_text: Today's orders
"""


async def signed_in_project(core: LeanQA, module, base: str) -> str:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": {**QUIET, "signin": {"identifier": module.USER,
                                                                         "password": module.PASSWORD}}})
    return project["id"]


async def test_a_scenario_that_opens_the_sign_in_page_while_signed_in_is_told_so(core, site):
    module, base = site
    project_id = await signed_in_project(core, module, base)
    text = OWN_LOGIN.format(extra="", user=module.USER, password=module.PASSWORD)
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(text)])
    await core.wait_run(started["id"], timeout=120)
    detail = core.run_detail(started["id"])
    steps = detail["results"][0]["steps"]
    assert steps[0]["note"] == "already signed in: /login redirected to /dashboard/main", steps[0]
    error = failed_step(detail)["error"]
    assert error.startswith("The browser was already signed in when this step ran, so /login redirected to "
                            "/dashboard/main"), error
    assert "set signed_in: false" in error


async def test_signed_in_false_starts_signed_out_and_gives_the_session_back_after(core, site):
    module, base = site
    project_id = await signed_in_project(core, module, base)
    own = OWN_LOGIN.format(extra="signed_in: false\n", user=module.USER, password=module.PASSWORD)
    after = "name: After\nsteps:\n  - goto: /dashboard/main\n  - expect_text: Today's orders\n"
    logins = module.STATE["logins"]
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(own), Scenario.from_yaml(after)])
    await core.wait_run(started["id"], timeout=120)
    detail = core.run_detail(started["id"])
    assert [r["status"] for r in detail["results"]] == ["passed", "passed"], [r["error"] for r in detail["results"]]
    assert module.STATE["logins"] - logins == 2  # LeanQA once, the scenario once: the session came back after it
    assert Scenario.from_yaml(own).to_dict()["signed_in"] is False
    with pytest.raises(ScenarioError, match="signed_in: false cannot go with it"):
        Scenario.from_yaml("name: x\nrole: admin\nsigned_in: false\nsteps:\n  - goto: /\n")


# --- 4. a fill never lands on a link ------------------------------------------------------------------------------
async def test_a_fill_by_label_never_lands_on_a_link_that_mentions_the_label(core, site):
    module, base = site
    project_id = await signed_in_project(core, module, base)
    text = ("name: Profile email\nsteps:\n  - goto: /profile\n"
            "  - fill: {target: {label: Email}, value: someone@example.com}\n")
    for _ in range(2):  # the second run must not reuse a heal from the first
        started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(text)])
        await core.wait_run(started["id"], timeout=120)
        detail = core.run_detail(started["id"])
        error = failed_step(detail)["error"]
        assert error.startswith("could not find element: label='Email' (no field labelled “Email”: a field is "
                                "matched by its own label, never by a link"), error
        assert ". On the page: textbox “Full name”" in error, error
        assert not any(i["kind"] == "locator" for i in detail["issues"])
    # an aria-label on a link is not a field label either; the real field is still found by its own label
    text = ("name: Profile name\nsteps:\n  - goto: /profile\n"
            "  - fill: {target: {label: Email preferences}, value: x}\n")
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(text)])
    await core.wait_run(started["id"], timeout=120)
    assert "(no field labelled “Email preferences”" in failed_step(core.run_detail(started["id"]))["error"]
    # Changed in round 14: ends with a check, as a run with an unchecked last action is now incomplete (R14-10).
    text = ("name: Name\nsteps:\n  - goto: /profile\n  - fill: {target: {label: Full name}, value: Ada}\n"
            "  - expect_value: {target: {label: Full name}, value: Ada}\n")
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(text)])
    await core.wait_run(started["id"], timeout=120)
    assert core.run_detail(started["id"])["status"] == "passed"


# --- 5. and 8. text a person can scroll to is shown; a hidden one says what hides it, with its box --------------
async def test_text_below_the_fold_in_a_scrolling_app_shell_is_shown(core, site):
    _, base = site
    detail = await run(core, base, "name: Voice\nsteps:\n  - goto: /voice\n  - expect_text: credits per minute\n")
    assert detail["status"] == "passed", [s["error"] for s in detail["results"][0]["steps"]]


async def test_text_cut_off_for_real_says_what_cuts_it_and_carries_its_box(core, site):
    _, base = site
    detail = await run(core, base, "name: Clipped\nsteps:\n  - goto: /clipped\n  - expect_text: credits per minute\n")
    step = failed_step(detail)
    assert "the text is in the page, but hidden: cut off by div.shell (overflow hidden" in step["error"], step["error"]
    element = step["element"]
    assert element["element"] == "p" and element["display"] == "block" and element["opacity"] == "1"
    assert element["box"]["y"] > element["viewport"]["height"] and element["hidden_by"].startswith("cut off by")
    issue = next(i for i in detail["issues"] if i["kind"] == "assertion")
    assert issue["details"]["element"]["hidden_by"] == element["hidden_by"]


# --- 6. a failure quotes the visible heading and a real status message ------------------------------------------
async def test_a_failure_quotes_the_visible_heading_and_not_a_promo_banner(core, site):
    module, base = site
    detail = await run(core, base, "name: Voice\nsteps:\n  - goto: /voice\n  - expect_text: Gone for good\n")
    error = failed_step(detail)["error"]
    assert "/voice (AI Assistant - Voice / Voice settings)" in error and "Loading Dashboard" not in error, error
    project_id = await signed_in_project(core, module, base)
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(
        "name: Dash\nsteps:\n  - goto: /dashboard/main\n  - expect_text: Gone for good\n")])
    await core.wait_run(started["id"], timeout=120)
    error = failed_step(core.run_detail(started["id"]))["error"]
    assert "/dashboard/main (Dashboard" in error and "status message" not in error, error


# --- 7. app defects and scenario problems are listed apart ---------------------------------------------------------
async def test_the_summary_lists_app_defects_apart_from_scenario_problems(core, site):
    module, base = site
    project_id = await signed_in_project(core, module, base)
    started = await core.start_run(project_id, scenarios=[
        Scenario.from_yaml("name: Wrong field\nsteps:\n  - goto: /profile\n"
                           "  - fill: {target: {label: Email}, value: x@example.com}\n"),
        Scenario.from_yaml("name: Missing text\nsteps:\n  - goto: /dashboard/main\n  - expect_text: Gone for good\n")])
    await core.wait_run(started["id"], timeout=120)
    summary = run_json(core, started["id"])
    assert summary["app_defects"] == ["Missing text"] and summary["scenario_problems"] == ["Wrong field"]
    causes = {f["name"]: f["cause"] for f in summary["scenarios"]["failures"]}
    assert causes == {"Wrong field": "scenario", "Missing text": "app"}
    severities = {i["title"]: i["severity"] for i in core.run_detail(started["id"])["issues"] if i["kind"] == "assertion"}
    assert severities == {"Scenario “Wrong field” failed at step 2": "medium",
                          "Scenario “Missing text” failed at step 2": "high"}
    text = run_report(core, started["id"], "http://127.0.0.1:7878")
    assert "Failed scenarios, app defects" in text and "Failed scenarios, scenario problems" in text


# --- 9. the wait hint counts starting and finishing ----------------------------------------------------------------
class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_time_left_counts_starting_and_finishing_as_earlier_runs_did():
    clock = Clock()
    progress = Progress([("Voice", ["goto", "expect_text"])], history={"Voice": 10.0}, clock=clock,
                        overhead={"before_s": 12.0, "after_s": 6.0})
    progress.set_phase("starting")
    assert progress.eta() == 10.0 + 12.0 + 6.0
    clock.now = 5.0
    assert progress.eta() == 10.0 + 7.0 + 6.0
    progress.scenario_started(1)
    assert progress.eta() == 10.0 + 6.0  # started: only the scenario and the finish are left
    clock.now = 20.0
    progress.scenario_ended(1)
    clock.now = 23.0
    assert progress.timing() == {"before_s": 5.0, "after_s": 3.0}


async def test_a_run_keeps_its_start_and_finish_times_for_the_next_estimate(core, site):
    _, base = site
    detail = await run(core, base, "name: Voice\nsteps:\n  - goto: /voice\n  - expect_text: Voice settings\n")
    timing = detail["summary"]["timing"]
    assert timing["before_s"] > 0 and timing["after_s"] >= 0
    assert set(core._overhead(detail["project_id"])) == {"before_s", "after_s"}


# --- 10. an authenticator secret signs in through mandatory two-step verification ---------------------------------
RFC_KEY = b"1234567890" * 2  # the key of RFC 6238's test vectors, built here so no secret-shaped text is in the file


def test_totp_codes_match_the_rfc_test_vectors():
    seed = base64.b32encode(RFC_KEY).decode()
    for at, expected in ((59, "94287082"), (1111111109, "07081804"), (2000000000, "69279037")):
        assert totp.code(f"otpauth://totp/x?secret={seed}&digits=8", at) == expected
    assert totp.code(seed, 59) == "287082"
    with pytest.raises(totp.BadSecret):
        totp.code("not base32!")


async def test_a_totp_secret_signs_in_through_two_step_verification(core, site):
    module, base = site
    seed = base64.b32encode(RFC_KEY).decode()
    module.STATE["totp_secret"] = seed
    try:
        project_id = await signed_in_project(core, module, base)
        started = await core.start_run(project_id, secrets={"LEANQA_SIGNIN_TOTP_SECRET": seed, "ADMIN_TOTP": seed},
                                       scenarios=[Scenario.from_yaml(DASHBOARD_CHECK)])
        await core.wait_run(started["id"], timeout=120)
        detail = core.run_detail(started["id"])
        assert detail["status"] == "passed", [r["error"] for r in detail["results"]]
        logs = [e["message"] for e in core.db.run_events(detail["id"]) if e.get("type") == "log"]
        assert "using a verification code made from the authenticator secret (TOTP)" in logs
        assert core.signin_requests(started["id"]) == [] and "otp" not in core.project(project_id)["settings"]["signin"]
        # a scenario that signs in itself takes the code as ${totp:NAME}
        own = (OWN_LOGIN.format(extra="signed_in: false\n", user=module.USER, password=module.PASSWORD)
               .replace("  - expect_text: Today's orders\n", "  - fill: {target: {label: Authentication code}, "
                        "value: '${totp:ADMIN_TOTP}'}\n  - press: Enter\n  - expect_text: Today's orders\n"))
        started = await core.start_run(project_id, secrets={"LEANQA_SIGNIN_TOTP_SECRET": seed, "ADMIN_TOTP": seed},
                                       scenarios=[Scenario.from_yaml(own)])
        await core.wait_run(started["id"], timeout=120)
        detail = core.run_detail(started["id"])
        assert detail["status"] == "passed", [s.get("error") for s in detail["results"][0]["steps"]]
    finally:
        module.STATE["totp_secret"] = ""


# --- 2. a SIGNIN request says why it is asked, and both answer tools take both kinds of request ------------------
def test_answer_request_and_answer_signin_take_each_others_requests(settings, db):
    app = LeanQA(settings, db)
    with TestClient(create_app(core=app), base_url="http://localhost") as client:
        request = {"id": "s1", "run_id": "r1", "url": "http://127.0.0.1:8031/login", "fields": [{"label": "Email"},
                   {"label": "Password"}], "note": "the test account a@example.com from the coding agent was refused: "
                   "The credentials you entered are incorrect."}
        line = signin_line(request)
        assert "(the test account a@example.com from the coding agent was refused" in line
        assert "if you know a working account; else ask the user" in line
        app._signin_requests["s1"] = request
        text = tool(client, "answer_request", request_id="s1", answer='{"email": "b@example.com", "password": "x"}')
        assert text.startswith("#s1 recorded.") and app.signin_requests() == []

        run_row = db.insert("runs", {"project_id": "p1", "status": "waiting_agent"})
        row = db.insert("questions", {"run_id": run_row["id"], "project_id": "p1", "purpose": "test_account", "question": "?",
                                      "status": "pending", "kind": "test_account", "payload": {}, "expects": "json"})
        text = tool(client, "answer_signin", request_id=row["id"], identifier="b@example.com", password="x")
        assert text.startswith(f"#{row['id']} recorded"), text
        assert json.loads(db.get("questions", row["id"])["answer"]) == {"identifier": "b@example.com", "password": "x"}
