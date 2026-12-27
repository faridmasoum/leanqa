"""Round 23: what reading text in pictures is used for. The step expect_image_text, text that only a failure
screenshot shows, the words that changed in a visual difference, and get_artifact(ocr=true). Each use is found
once and has a look-alike that must stay clean; each also has its path without the OCR extra."""

from __future__ import annotations

import importlib.util
import re
import threading
from pathlib import Path

import pytest
from PIL import Image

from leanqa.ai import ocr
from leanqa.core import LeanQA
from leanqa.engine import runner
from leanqa.engine.progress import STEP_WEIGHT
from leanqa.mcp.server import build_mcp
from leanqa.scenarios import reference
from leanqa.scenarios.export import to_pytest
from leanqa.scenarios.model import ACTIONS, Scenario, ScenarioError

FIXTURE = Path(__file__).parent / "fixtures" / "round23" / "ocr_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}
ROOT = Path(__file__).parent.parent
local = pytest.mark.skipif(not ocr.local_available(), reason="the ocr extra is not installed")


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round23_ocr_server", FIXTURE)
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


@pytest.fixture
def no_extra(monkeypatch):
    """This machine without the OCR extra: nothing local can read a picture."""
    monkeypatch.setattr(ocr, "local_available", lambda: False)


def scenario(name: str, *steps: str) -> str:
    return f"name: {name}\nsteps:\n" + "".join(f"  - {step}\n" for step in steps)


async def run_in(core: LeanQA, project: dict, *texts: str) -> dict:
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts])
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


async def run(core: LeanQA, base: str, *texts: str, settings: dict | None = None) -> list[dict]:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    return (await run_in(core, project, *texts))["results"]


def failed_step(result: dict) -> dict:
    assert result["status"] == "failed", (result["name"], result["status"], result["steps"])
    return next(s for s in result["steps"] if s["status"] == "failed")


def assert_passed(result: dict) -> None:
    assert result["status"] == "passed", (result["name"], result["error"], [
        (s["label"], s["status"], s["error"]) for s in result["steps"]])


async def call(core: LeanQA, tool: str, **args):
    return (await build_mcp(core).call_tool(tool, args)).content


# --- the step expect_image_text ------------------------------------------------------------------------------------

@local
async def test_expect_image_text_reads_words_that_are_only_in_a_picture(core, site):
    results = await run(
        core, site[1],
        scenario("Banner by page", "goto: /banner", 'expect_image_text: "Summer Sale 40%"'),
        scenario("Banner by target", "goto: /banner",
                 "expect_image_text: {text: summer sale, target: {css: '#banner'}}"),
        scenario("Canvas", "goto: /canvas", "expect_image_text: {text: card declined, target: {css: '#status'}}"),
        # look-alikes that must stay clean: other case and spacing, the whole text, and words that are not there
        scenario("Case and spaces", "goto: /banner", 'expect_image_text: "  SUMMER   sale 40% OFF "'),
        scenario("Whole text", "goto: /banner",
                 "expect_image_text: {text: Summer Sale 40% off, target: {css: '#banner'}, contains: false}"),
        scenario("Absent", "goto: /banner", "expect_image_text: {text: Winter Clearance, absent: true}"),
        scenario("Other banner", "goto: /banner-other",
                 "expect_image_text: {text: Summer Sale, target: {css: '#banner'}, absent: true}"),
    )
    for result in results:
        assert_passed(result)
    assert "rapidocr-local" in results[0]["steps"][1]["note"]


@local
async def test_expect_image_text_fails_with_what_was_read_and_by_whom(core, site):
    results = await run(
        core, site[1],
        scenario("Wrong words", "goto: /banner-other", "expect_image_text: {text: Summer Sale, target: {css: '#banner'}}"),
        scenario("Present but absent asked", "goto: /banner", "expect_image_text: {text: Summer Sale, absent: true}"),
        scenario("Not the whole text", "goto: /banner",
                 "expect_image_text: {text: Summer Sale, target: {css: '#banner'}, contains: false}"),
        scenario("No such target", "goto: /banner", "expect_image_text: {text: x, target: {css: '#nothing'}}"),
    )
    wrong = failed_step(results[0])["error"]
    assert "“Winter Clearance”" in wrong and "read by rapidocr-local" in wrong and "“Summer Sale”" in wrong
    assert runner.result_cause(results[0]) == "app"
    assert "to be free of “Summer Sale”" in failed_step(results[1])["error"]
    assert "to read “Summer Sale”" in failed_step(results[2])["error"]
    assert failed_step(results[3])["status"] == "failed"


async def test_expect_image_text_without_the_extra_is_an_environment_problem_with_the_note(core, site, no_extra):
    results = await run(core, site[1], scenario("Banner", "goto: /banner", 'expect_image_text: "Summer Sale"'))
    error = failed_step(results[0])["error"]
    assert "could not read the text in the picture of the page" in error and "leanqa[ocr]" in error
    assert runner.result_cause(results[0]) == "environment"


def test_the_step_validates_its_value_and_its_places_are_all_wired():
    assert ACTIONS["expect_image_text"] == (False, True)
    bare = Scenario.from_yaml(scenario("Bare", 'expect_image_text: "Sale 40%"')).steps[0]
    assert bare.value == {"text": "Sale 40%"}
    full = Scenario.from_yaml(scenario(
        "Full", "expect_image_text: {text: Sale, target: {css: .banner}, contains: false, min_score: 0.8}")).steps[0]
    assert full.value["target"] == {"css": ".banner"} and full.value["min_score"] == 0.8
    for bad in ("expect_image_text: {}", "expect_image_text: {text: x, absent: yes please}",
                "expect_image_text: {text: x, min_score: 3}", "expect_image_text: {text: x, color: red}",
                "expect_image_text: {text: x, absent: true, contains: false}"):
        with pytest.raises(ScenarioError):
            Scenario.from_yaml(scenario("Bad", bad))
    assert "expect_image_text" in runner.ASSERTIONS and "expect_image_text" in runner.NEEDS_PAGE
    assert STEP_WEIGHT["expect_image_text"] > 1
    assert "expect_image_text" in reference.DSL_REFERENCE
    for doc in ("docs/scenarios.md", "src/leanqa/mcp/guide/scenarios.md"):
        assert "expect_image_text" in (ROOT / doc).read_text(), doc
    exported = to_pytest([Scenario.from_yaml(scenario("Banner", 'expect_image_text: "Sale 40%"'))], "http://x")
    assert "# expect_image_text: read “Sale 40%”" in exported and "OCR" in exported


# --- text only the picture of a failure shows ----------------------------------------------------------------------

@local
async def test_a_failure_lists_text_drawn_on_screen_that_the_markup_does_not_hold(core, site):
    results = await run(
        core, site[1],
        scenario("Canvas", "goto: /canvas", 'expect_text: "Payment complete"'),
        scenario("Markup", "goto: /markup-error", 'expect_text: "Payment complete"'),  # the look-alike
    )
    canvas = failed_step(results[0])
    assert any("card declined" in line.lower() for line in canvas["screen_text"]), canvas
    assert "Text on screen that is not in the page's markup:" in canvas["error"]
    assert "card declined" in canvas["error"].lower()
    assert len(canvas["screen_text"]) <= 20
    markup = failed_step(results[1])
    assert "screen_text" not in markup and "not in the page's markup" not in markup["error"], markup


async def test_a_failure_without_the_extra_gets_no_screen_text_and_the_same_message(core, site, no_extra):
    results = await run(core, site[1], scenario("Canvas", "goto: /canvas", 'expect_text: "Payment complete"'))
    step = failed_step(results[0])
    assert "screen_text" not in step and "not in the page's markup" not in step["error"]
    assert "Payment complete" in step["error"]


async def test_a_reader_that_breaks_never_changes_the_failure(core, site, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("the reader fell over")

    monkeypatch.setattr(ocr, "local_available", lambda: True)
    monkeypatch.setattr(ocr, "read_text", broken)
    results = await run(core, site[1], scenario("Canvas", "goto: /canvas", 'expect_text: "Payment complete"'))
    step = failed_step(results[0])
    assert "screen_text" not in step and "Payment complete" in step["error"]


def test_lines_the_markup_already_says_are_not_text_only_on_screen():
    markup = "Checkout\nPayment failed: card declined\nEmail address\nyou@example.com"
    lines = ["Payment failed: card declined", "Payment faled: card declined", "Email address", "Order #42 is lost",
             "ok", "Checkout"]
    assert runner._not_in_markup(lines, markup) == ["Order #42 is lost"]


# --- the words that changed in a visual difference -----------------------------------------------------------------

VISUAL = {**QUIET, "visual_threshold": 0.001}


async def two_looks(core: LeanQA, base: str, path: str, change) -> dict:
    """The first run stores the page's look; ``change`` alters the page; the second run files the difference."""
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": VISUAL})
    text = scenario("Look", f"goto: {path}", "audit: [visual]")
    await run_in(core, project, text)
    change()
    detail = await run_in(core, project, text)
    found = [i for i in detail["issues"] if i["kind"] == "visual"]
    assert found, [i["title"] for i in detail["issues"]]
    return found[0]


@local
async def test_a_visual_difference_names_the_words_that_changed(core, site):
    module, base = site
    issue = await two_looks(core, base, "/headline",
                            lambda: module.STATE.update(headline="Autumn prices announced"))
    assert issue["title"].startswith("Page differs from the previous run") and issue["severity"] == "info"
    assert "Text that changed: removed" in issue["description"] and "Spring" in issue["description"]
    assert "added" in issue["description"] and "Autumn" in issue["description"]
    changed = issue["details"]["text_changed"]
    assert any("Spring" in line for line in changed["removed"]) and any("Autumn" in line for line in changed["added"])


@local
async def test_a_difference_in_colour_only_says_nothing_about_text(core, site):
    module, base = site
    issue = await two_looks(core, base, "/palette", lambda: module.STATE.update(palette="#c53030"))
    assert issue["title"].startswith("Page differs from the previous run") and issue["severity"] == "info"
    assert "Text that changed" not in issue["description"] and "text_changed" not in issue["details"]


async def test_a_visual_difference_without_the_extra_is_filed_the_same_way_without_the_words(core, site, no_extra):
    module, base = site
    issue = await two_looks(core, base, "/headline",
                            lambda: module.STATE.update(headline="Autumn prices announced"))
    assert issue["title"].startswith("Page differs from the previous run") and issue["severity"] == "info"
    assert "Text that changed" not in issue["description"] and "text_changed" not in issue["details"]


# --- get_artifact(ocr=true) ----------------------------------------------------------------------------------------

async def screenshot_of(core: LeanQA, site, path: str) -> tuple[str, str]:
    """(run id, file name) of a screenshot a scenario saved of the page."""
    base = site[1]
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    detail = await run_in(core, project, scenario("Shot", f"goto: {path}", "screenshot: look"))
    step = detail["results"][0]["steps"][1]
    assert step["status"] == "passed", step
    return detail["id"], step["screenshot"].split("/")[-1]


@local
async def test_get_artifact_with_ocr_returns_the_text_read_in_an_image(core, site):
    run_id, name = await screenshot_of(core, site, "/canvas")
    text = (await call(core, "get_artifact", run_id=run_id, name=name, ocr=True))[0].text
    lines = text.splitlines()
    assert re.fullmatch(rf"Text read from {re.escape(name)} by rapidocr-local \((\d+) lines?\):", lines[0])
    assert int(re.search(r"\((\d+) line", lines[0]).group(1)) == len(lines) - 1
    assert "card declined" in text.lower()


@local
async def test_get_artifact_without_ocr_still_returns_the_image(core, site):
    run_id, name = await screenshot_of(core, site, "/canvas")
    content = await call(core, "get_artifact", run_id=run_id, name=name)
    assert content[0].type == "image"


async def test_get_artifact_with_ocr_on_a_file_that_is_not_an_image_is_refused(core, site):
    run_id, _ = await screenshot_of(core, site, "/canvas")
    text = (await call(core, "get_artifact", run_id=run_id, name="network.jsonl", ocr=True))[0].text
    assert "is not one" in text and "CODE: invalid_argument" in text and "NEXT:" in text
    plain = (await call(core, "get_artifact", run_id=run_id, name="network.jsonl", limit=1))[0].text
    assert "CODE:" not in plain  # without ocr the same file is read as before


async def test_get_artifact_with_ocr_without_the_extra_says_so_and_points_to_the_image(core, site, no_extra):
    run_id, name = await screenshot_of(core, site, "/canvas")
    text = (await call(core, "get_artifact", run_id=run_id, name=name, ocr=True))[0].text
    assert f"The text in {name} could not be read" in text and "leanqa[ocr]" in text
    assert f"NEXT: get_artifact(run_id='{run_id}', name='{name}') without ocr" in text


async def test_a_picture_with_no_text_reads_as_none_not_as_a_failure(core, tmp_path):
    folder = core.settings.artifacts_dir / "blankrun"
    folder.mkdir(parents=True)
    Image.new("RGB", (400, 200), "white").save(folder / "blank.png")
    core.db.insert("runs", {"id": "blankrun", "project_id": "p", "status": "passed", "created_at": 0.0})
    text = (await call(core, "get_artifact", run_id="blankrun", name="blank.png", ocr=True))[0].text
    if ocr.local_available():
        assert text.splitlines()[0].startswith("Text read from blank.png by rapidocr-local (0 lines)")
        assert "no text found" in text
    else:
        assert "could not be read" in text
