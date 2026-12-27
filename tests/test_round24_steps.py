"""Round 24: a form fuzz leaves the run on the page it started on (and a link click that lands elsewhere is
opened by its address), and expect_text does not pass on words that are only inside a form field."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

FIXTURES = Path(__file__).parent / "fixtures" / "round24"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


def serve(name: str):
    """Start a fixture server of this round; returns (module, base url, server)."""
    spec = importlib.util.spec_from_file_location(f"round24_{name}", FIXTURES / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return module, f"http://127.0.0.1:{httpd.server_address[1]}", httpd


@pytest.fixture(scope="module")
def admin():
    module, base, httpd = serve("forms_server")
    yield module, base
    httpd.shutdown()


@pytest.fixture(scope="module")
def texts():
    _, base, httpd = serve("text_server")
    yield base
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def scenario(name: str, *steps: str, tags: str = "") -> str:
    """A scenario as YAML text; each step is one YAML line (without its dash)."""
    head = f"name: {name}\n" + (f"tags: [{tags}]\n" if tags else "") + "steps:\n"
    return head + "".join(f"  - {step}\n" for step in steps)


async def run(core: LeanQA, base: str, text: str, **options) -> tuple[dict, list[str]]:
    """Run one scenario; returns its result and the run's log lines."""
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], options=options or None)
    await core.wait_run(started["id"], timeout=180)
    logs = [e.get("message", "") for e in core.db.run_events(started["id"]) if e.get("type") == "log"]
    return core.run_detail(started["id"])["results"][0], logs


def failed_message(result: dict) -> str:
    assert result["status"] == "failed", (result["name"], result["status"], result["steps"])
    return next(s for s in result["steps"] if s["status"] == "failed")["error"]


def assert_passed(result: dict) -> None:
    assert result["status"] == "passed", (result["name"], result["error"], [
        (s["label"], s["status"], s["error"]) for s in result["steps"]])


# --- fix 6: fuzz_forms leaves the run where it started -----------------------------------------------------------------
FUZZ = scenario("Fuzz from page A", "goto: /page-a", "fuzz_forms: {max_forms: 4}", "expect_url: /page-a",
                "expect_text: Only page A shows this sentence")


async def test_fuzz_forms_leaves_the_run_on_the_page_it_started_on(core, admin):
    module, base = admin
    module.reset()
    result, logs = await run(core, base, FUZZ, auto_approve=True)
    assert module.SAVED, "no form was sent, so the step did not run"  # the step really went through forms
    assert_passed(result)
    back = [line for line in logs if line.startswith("fuzz_forms: back on ")]
    assert back and f"back on {base}/page-a (the step ended on " in back[0], logs


async def test_fuzz_forms_still_tests_the_forms_on_the_other_pages(core, admin):
    module, base = admin
    module.reset()
    _, logs = await run(core, base, FUZZ, auto_approve=True)
    tested = " ".join(line for line in logs if line.startswith("testing form"))
    for label, path in (("Save settings A", "/page-a"), ("Run tool", "/tools"), ("Save appearance", "/appearance")):
        assert f"“{label}” on {base}{path}" in tested, tested


async def test_a_link_click_that_lands_elsewhere_is_opened_by_its_address(core, admin):
    module, base = admin
    module.reset()
    _, logs = await run(core, base, FUZZ, auto_approve=True)
    said = [line for line in logs if line.startswith("clicked «Appearance» to open ")]
    assert said and said[0] == (f"clicked «Appearance» to open {base}/appearance but landed on {base}/themes: "
                                f"opening {base}/appearance directly"), logs
    # the form tested under /appearance is the one /appearance has, not the one of the page the click led to
    tested = " ".join(line for line in logs if line.startswith("testing form"))
    assert f"“Save themes” on {base}/appearance" not in tested, tested


async def test_a_link_click_that_lands_on_the_target_is_still_a_click(core, admin):
    module, base = admin
    module.reset()
    _, logs = await run(core, base, FUZZ, auto_approve=True)
    assert not [line for line in logs if line.startswith("clicked «Tools»")], logs
    assert not [line for line in logs if line.startswith("clicked «Page A»")], logs


# --- fix 11: words only inside a form field are not shown text -----------------------------------------------------------
def expect(base: str, path: str, words: str, *, extra: tuple[str, ...] = (), within: str = "", tags: str = "",
           exact: bool = True):
    """A scenario that opens a page of the text fixture and expects words; run it with ``run``."""
    check = f"expect_text: {{text: {words}, within: {{css: {within}}}}}" if within else f"expect_text: {words}"
    return scenario("Words in a field", f"goto: {path}", *extra, check, tags=tags)


FIELD_NOTE = "only inside a form field"


@pytest.mark.parametrize("path,words", [
    ("/textarea-default", "Call me back tomorrow"),
    ("/textarea-script", "Refund the second order"),
    ("/input-script", "Invoice question for March"),
])
async def test_words_only_in_a_textarea_or_text_input_do_not_pass_expect_text(core, texts, path, words):
    result, logs = await run(core, texts, expect(texts, path, words))
    message = failed_message(result)
    assert FIELD_NOTE in message and "expect_value" in message, message
    assert "LeanQA problem" not in message, message
    assert any(FIELD_NOTE in line for line in logs), logs


async def test_words_typed_into_a_textarea_or_input_by_fill_do_not_pass_expect_text(core, texts):
    for target, words in (("Reply", "Thanks for waiting"), ("Subject", "Parcel is on its way")):
        result, _ = await run(core, texts, scenario(
            "Typed", "goto: /compose", f"fill: {{target: {{label: {target}}}, value: {words}}}",
            f"expect_text: {words}"))
        message = failed_message(result)
        assert FIELD_NOTE in message and "expect_value" in message, message


async def test_words_only_in_a_field_do_not_pass_within_a_region(core, texts):
    result, _ = await run(core, texts, expect(texts, "/textarea-default", "Call me back tomorrow", within="form"))
    message = failed_message(result)
    assert FIELD_NOTE in message and "expect_value" in message, message


async def test_a_loose_match_never_reads_a_form_field(core, texts):
    # a check written by a model passes on the same words in another order, but not from inside a text area
    result, _ = await run(core, texts, expect(texts, "/textarea-default", "tomorrow back call me", tags="ai"))
    message = failed_message(result)
    assert "the same words in another order" not in message and "(expectation written by a model)" not in message
    assert "expected to see the text" in message, message


async def test_expect_value_still_reads_what_a_field_holds(core, texts):
    result, _ = await run(core, texts, scenario(
        "Value", "goto: /textarea-script", "expect_value: {target: {label: Reply}, value: Refund the second order}"))
    assert_passed(result)


@pytest.mark.parametrize("path", ["/composer-form", "/composer-role"])
async def test_words_only_in_a_composer_box_do_not_pass_expect_text(core, texts, path):
    words = {"/composer-form": "Draft about the delivery slot", "/composer-role": "Draft about the parking permit"}
    result, logs = await run(core, texts, expect(texts, path, words[path]))
    message = failed_message(result)
    assert FIELD_NOTE in message and "expect_value" in message, message
    assert any(FIELD_NOTE in line for line in logs), logs


@pytest.mark.parametrize("path,words", [
    ("/editable-plain", "Editable note about the garden gate"),  # an editable region that is no composer
    ("/paragraph", "Your order ships on Friday morning"),
    ("/both", "We will call you back tomorrow"),  # in a textarea and in a paragraph
    ("/button", "Send the reply"),
    ("/label", "Name for the badge"),
    ("/option", "Weekly digest"),
    ("/submit-input", "Send reply now"),  # an input of type submit shows its value as its label
    ("/button-input", "Quick reply now"),
])
async def test_words_shown_as_content_or_a_control_label_still_pass(core, texts, path, words):
    result, _ = await run(core, texts, expect(texts, path, words))
    assert_passed(result)


async def test_words_in_a_paragraph_pass_within_a_region_and_a_textarea_beside_it_does_not_matter(core, texts):
    result, _ = await run(core, texts, expect(texts, "/both", "We will call you back tomorrow", within="main"))
    assert_passed(result)


async def test_expect_no_text_and_wait_until_follow_the_same_rule(core, texts):
    gone, _ = await run(core, texts, scenario(
        "Gone", "goto: /textarea-default", "expect_no_text: Call me back tomorrow"))
    assert_passed(gone)
    waited, _ = await run(core, texts, scenario(
        "Wait", "goto: /composer-form", "wait_until: {text: Draft about the delivery slot, timeout_ms: 800}"))
    failed_message(waited)
