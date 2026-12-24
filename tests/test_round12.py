"""Round-12 fixes, from a run on a Laravel + Vue chat page and one on a second checkout of the same app: the note for
a folder that is a new project says the match is by folder; the SCOPE line names the scenarios; a "gone" check can
require the state to hold (stable_ms) and warns when it passed during a request; an opt-in flicker check; screenshot
paths in the summary and report; the build of the checkout that serves the address; a check asked for that ran
nowhere is named; an unknown check name is left out with a suggestion; console is a check; better hints for step
names LeanQA has under another form."""

from __future__ import annotations

import importlib.util
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from leanqa.cli import _project_at
from leanqa.core import LeanQA
from leanqa.engine import build as builds
from leanqa.engine.build import git_build, served_folder
from leanqa.mcp.server import _scope, agent_connect, coverage_text, delegate_test, run_json, run_report
from leanqa.scenarios import scope as scoping
from leanqa.scenarios.model import Scenario, Step

FIXTURE = Path(__file__).parent / "fixtures" / "round12" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round12_server", FIXTURE)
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


async def run(core: LeanQA, base: str, text: str | None, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)] if text else None,
                                   **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def steps(detail: dict) -> list[dict]:
    return [s for r in detail["results"] for s in r["steps"]]


def git_repo(folder: Path, branch: str) -> Path:
    folder.mkdir()
    for args in (["init", "-q", "-b", branch], ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit",
                                                 "-q", "--allow-empty", "-m", f"start {folder.name}"]):
        subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)
    return folder


# --- 1. a folder is matched by its folder; the note says so ---------------------------------------------------------
async def test_two_folders_on_one_port_each_keep_their_project(core, tmp_path):
    url = "http://127.0.0.1:8031"
    first = git_repo(tmp_path / "catering_import_vision", "fix/import")
    second = git_repo(tmp_path / "catering_chat_needs", "feature/chat-needs")
    one = await agent_connect(core, project_path=str(first), url=url)
    two = await agent_connect(core, project_path=str(second), url=url)
    again = await agent_connect(core, project_path=str(first), url=url)
    id_one = one.split("Project ", 1)[1].split(":", 1)[0]
    id_two = two.split("Project ", 1)[1].split(":", 1)[0]
    assert id_one != id_two
    assert "catering_chat_needs is a new project, matched by its folder" in two
    assert "normal when checkouts share a port" in two
    assert f"Project {id_one}:" in again and "was registered for" not in again
    assert core.project(id_one)["path"] == str(first.resolve())


async def test_the_cli_finds_a_project_by_the_origin_of_a_url_with_a_path(core):
    project = await core.create_project(base_url="http://127.0.0.1:8032", with_outline=False)
    assert _project_at(core, "http://127.0.0.1:8032/chat/catermi")["id"] == project["id"]
    assert _project_at(core, "http://127.0.0.1:8033/chat") is None


# --- 2. the SCOPE line names the scenarios that ran -----------------------------------------------------------------
async def test_the_scope_line_names_the_scenarios_next_to_the_checks(core, site):
    detail = await run(core, site, "name: Quiz opens\nsteps:\n  - goto: /quiz\n  - expect_text: Question 1\n",
                       options={"scope": {"paths": ["/quiz"], "checks": ["scenarios", "a11y"]}})
    scope = next(line for line in run_report(core, detail["id"], "http://panel").splitlines()
                 if line.startswith("SCOPE:"))
    assert "checks: scenarios (1), a11y" in scope, scope
    assert scoping.describe({"checks": [scoping.NONE], "scenarios": 2}).endswith(
        "checks: none (only the given scenarios ran; console errors and failed requests were watched)")


# --- 3. a "gone" check during a request: a warning, and stable_ms ---------------------------------------------------
QUIZ = """
name: Skip a question
steps:
  - goto: /quiz{query}
  - click: {{role: button, name: Skip}}
  - {check}
"""


async def test_a_gone_check_that_passes_during_a_request_warns(core, site):
    detail = await run(core, site, QUIZ.format(query="", check='wait_until: {no_text: "Question 1 of about"}')
                       + '  - expect_text: "Question 2 of about"\n')
    assert detail["status"] == "passed", detail["results"][0]["error"]
    waited = next(s for s in steps(detail) if s["label"].startswith("wait_until"))
    assert "in flight" in waited["note"] and "stable_ms" in waited["note"], waited
    assert any(n["code"] == "negative-while-busy" for n in detail["summary"]["notices"])


@pytest.mark.parametrize("check", ['wait_until: {no_text: "Question 1 of about", stable_ms: 600, timeout_ms: 2500}',
                                   'expect_no_text: {text: "Question 1 of about", stable_ms: 600}'])
async def test_stable_ms_fails_when_the_text_comes_back(core, site, check):
    # The skip does nothing: the header goes blank during a 300 ms request, then shows question 1 again, so it
    # never stays gone for 600 ms.
    detail = await run(core, site, QUIZ.format(query="?same=1", check=check))
    assert detail["status"] == "failed"
    failed = next(s for s in steps(detail) if s["status"] == "failed")
    assert "0.6s" in failed["error"], failed["error"]
    # without stable_ms the same check passes at once, during the request: the warning names it
    passed = await run(core, site, QUIZ.format(query="?same=1&delay=1", check=check.replace(
        ", stable_ms: 600", "")))
    assert passed["status"] == "passed"
    assert any(n["code"] == "negative-while-busy" for n in passed["summary"]["notices"])


async def test_stable_ms_passes_once_the_next_screen_holds(core, site):
    detail = await run(core, site, QUIZ.format(
        query="", check='wait_until: {no_text: "Question 1 of about", stable_ms: 400}')
        + '  - expect_text: "Question 2 of about"\n')
    assert detail["status"] == "passed", detail["results"][0]["error"]
    waited = next(s for s in steps(detail) if s["label"].startswith("wait_until"))
    assert "held 0.4s" in waited["note"] and "in flight" not in waited["note"]
    assert not any(n["code"] == "negative-while-busy" for n in detail["summary"]["notices"])


def test_stable_ms_is_checked_and_round_trips():
    with pytest.raises(ValueError, match="stable_ms"):
        Step.parse({"wait_until": {"no_text": "a", "stable_ms": 20000}})
    for raw in ({"expect_no_text": {"text": "a", "stable_ms": 500}}, {"expect_hidden": {"target": {"css": ".x"},
                                                                                       "stable_ms": 300}}):
        step = Step.parse(raw)
        assert step.stable_ms and Step.parse(step.to_raw()) == step


async def test_a_waited_text_with_to_in_it_keeps_its_whole_note(core, site):
    detail = await run(core, site, 'name: Note\nsteps:\n  - goto: /\n  - wait_until: {text: "Quiz"}\n'
                                   '  - goto: /quiz\n  - wait_until: {text: "Question 1 of about 5"}\n')
    notes = [s["note"] for s in steps(detail) if s["label"].startswith("wait_until")]
    assert notes[1].startswith("the text “Question 1 of about 5” after"), notes


# --- 4. flicker: a heading that goes blank during a click's requests ------------------------------------------------
FLICKER = "name: Skip\nsteps:\n  - goto: {page}\n  - click: {{role: button, name: Skip}}\n" \
          '  - expect_text: "{text}"\n'


async def test_flicker_reports_a_heading_that_goes_blank_once(core, site):
    detail = await run(core, site, FLICKER.format(page="/quiz", text="Question 2 of about"),
                       options={"scope": {"paths": ["/quiz"], "checks": ["scenarios", "flicker"]}})
    flickers = [i for i in detail["issues"] if (i.get("details") or {}).get("check") == "flicker"]
    assert len(flickers) == 1, [i["title"] for i in detail["issues"]]
    assert flickers[0]["details"]["before"] == "Question 1 of about 5"
    assert flickers[0]["details"]["after"] == "Question 2 of about 5"
    assert flickers[0]["details"]["blank_ms"] >= 100


async def test_flicker_is_quiet_on_a_steady_page_and_when_not_asked_for(core, site):
    steady = await run(core, site, FLICKER.format(page="/steady", text="Question 2 of about"),
                       options={"scope": {"paths": ["/steady"], "checks": ["scenarios", "flicker"]}})
    assert not [i for i in steady["issues"] if (i.get("details") or {}).get("check") == "flicker"]
    unasked = await run(core, site, FLICKER.format(page="/quiz", text="Question 2 of about"))
    assert not [i for i in unasked["issues"] if (i.get("details") or {}).get("check") == "flicker"]


# --- 5. screenshot paths in get_run_summary and the report ---------------------------------------------------------
async def test_the_summary_and_report_list_screenshot_paths(core, site):
    detail = await run(core, site, "name: Shots\nsteps:\n  - goto: /quiz\n  - screenshot: quiz-start\n"
                                   '  - expect_text: "Not on this page"\n')
    summary = run_json(core, detail["id"])
    shots = summary["screenshots"]
    assert {s["source"] for s in shots} >= {"step", "failure"}, shots
    assert all(Path(s["path"]).is_file() for s in shots)
    named = next(s for s in shots if s["source"] == "step")
    assert "Shots, step 2: screenshot quiz-start" == named["name"]
    assert summary["artifacts_dir"].endswith(detail["id"])
    report = run_report(core, detail["id"], "http://panel")
    assert "SCREENSHOTS of steps" in report and named["path"] in report


# --- 6. the build of the checkout that serves the address ----------------------------------------------------------
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def served_from_b(tmp_path):
    first = git_repo(tmp_path / "catering", "feature/chat-needs")
    second = git_repo(tmp_path / "catering_shop", "feature/mcp-shop-ordering")
    (second / "index.html").write_text("<!doctype html><title>Shop</title><h1>Shop</h1>")
    port = free_port()
    server = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"], cwd=second,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield first, second, url
    server.terminate()
    server.wait(timeout=5)


async def build_of(core: LeanQA, folder: Path, url: str, bound_by: str) -> dict:
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: Opens\nsteps:\n  - goto: /\n  - expect_text: Shop\n")], options={"bound_by": bound_by})
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


async def test_the_build_is_the_served_checkout_not_the_registered_one(core, served_from_b):
    first, second, url = served_from_b
    assert served_folder(url) == str(second.resolve())
    detail = await build_of(core, first, url, "address")
    build = detail["summary"]["build"]
    assert build["git_commit"] == git_build(str(second))["commit"] != git_build(str(first))["commit"]
    assert "feature/mcp-shop-ordering" in build["label"] and "served from" in build["label"]
    assert any(n["code"] == "served-elsewhere" for n in detail["summary"]["notices"])


async def test_an_address_bound_run_without_a_traced_server_shows_no_commit(core, served_from_b, monkeypatch):
    first, _second, url = served_from_b
    monkeypatch.setattr(builds, "served_folder", lambda _url: "")
    by_address = (await build_of(core, first, url, "address"))["summary"]["build"]
    assert "git_commit" not in by_address and "commit not shown" in by_address["label"]
    by_folder = (await build_of(core, first, url, "folder"))["summary"]["build"]
    assert by_folder["git_commit"] == git_build(str(first))["commit"]


# --- 7. a check asked for that ran on no page is named --------------------------------------------------------------
async def test_keyboard_runs_beside_given_scenarios_and_records_coverage(core, site):
    detail = await run(core, site, "name: Order\nsteps:\n  - goto: /two-controls\n  - expect_text: Order\n",
                       options={"scope": {"paths": ["/two-controls"], "checks": ["a11y", "keyboard"]}})
    assert any(r["name"].startswith("Requested checks (keyboard)") for r in detail["results"])
    coverage = detail["summary"]["coverage"]
    page = next(p for p in coverage["pages"] if p["url"].endswith("/two-controls"))
    assert "keyboard" in page["done"]
    # a11y was asked for, but these runs turn page audits off: named, not silently missing
    assert list(coverage["never_ran"]) == ["a11y"] and "auto_audit" in coverage["never_ran"]["a11y"]


async def test_a_keyboard_check_that_could_not_run_is_named_with_its_reason(core, site):
    detail = await run(core, site, None, options={"scope": {"paths": ["/one-control"], "checks": ["keyboard"]}})
    coverage = detail["summary"]["coverage"]
    assert "1 focusable element" in coverage["never_ran"]["keyboard"]
    verdict = scoping.coverage_verdict(detail["summary"])
    assert verdict["state"] == "incomplete" and "keyboard did not run on any page" in verdict["text"]
    assert coverage_text(detail["summary"]).startswith("Never ran (asked for, ran on no page):\n    keyboard:")


# --- 8. unknown check names; console ---------------------------------------------------------------------------------
def test_an_unknown_check_is_left_out_with_a_suggestion():
    scope = _scope(None, ["a11y", "keybord", "errors"], "", False)
    assert scope["checks"] == ["a11y"] and scope["ignored"] == ["keybord", "errors"]
    line = scoping.describe(scope)
    assert "(did you mean keyboard?)" in line and "“errors” (did you mean console?)" in line
    with pytest.raises(scoping.ScopeError, match="scenarios"):
        scoping.clean_checks(["bogus"])


async def test_only_unknown_checks_start_nothing_and_list_each_check_once(core, site):
    text = await delegate_test(core, url=site, checks=["bogus"])
    assert text.startswith("unknown checks: “bogus”") and "Nothing was started" in text
    assert text.count("a11y") == 1
    assert not core.db.query("SELECT id FROM runs")


async def test_console_is_a_check_that_covers_each_page_opened(core, site):
    detail = await run(core, site, None, options={"scope": {"paths": ["/quiz"], "checks": ["console"]}})
    page = next(p for p in detail["summary"]["coverage"]["pages"] if p["url"].endswith("/quiz"))
    assert "console" in page["done"]
    assert scoping.coverage_verdict(detail["summary"])["state"] == "complete"


# --- 9. step names LeanQA has under another form ---------------------------------------------------------------------
@pytest.mark.parametrize(("name", "hint"), [("wait_for_url", "wait_until: {url: /part}"),
                                            ("wait_for_navigation", "wait_until: {url: /part}"),
                                            ("assert_url", "expect_url"),
                                            ("wait_for_text", "wait_until: {text: ...}"),
                                            ("assert_text", "did you mean expect_text?")])
def test_an_unknown_step_name_points_to_the_step_that_does_it(name, hint):
    with pytest.raises(ValueError, match="unknown action") as caught:
        Step.parse({name: "x"})
    assert hint in str(caught.value)
