"""Round 22: the steps expect_cookie, expect_storage, expect_no_console_errors, expect_download and mailbox.
Each passes once and fails once against a fixture site, with look-alike pages that must stay clean."""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from leanqa.core import LeanQA
from leanqa.engine import runner
from leanqa.engine.progress import STEP_WEIGHT
from leanqa.scenarios import reference
from leanqa.scenarios.export import to_pytest
from leanqa.scenarios.model import ACTIONS, Scenario, ScenarioError

FIXTURE = Path(__file__).parent / "fixtures" / "round22" / "steps_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}
ROOT = Path(__file__).parent.parent
NEW_STEPS = ("expect_cookie", "expect_storage", "expect_no_console_errors", "expect_download", "mailbox")


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round22_steps_server", FIXTURE)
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


def scenario(name: str, *steps: str, tags: str = "") -> str:
    """A scenario as YAML text; each step is one YAML line (without its dash)."""
    head = f"name: {name}\n" + (f"tags: [{tags}]\n" if tags else "") + "steps:\n"
    return head + "".join(f"  - {step}\n" for step in steps)


async def run(core: LeanQA, base: str, *texts: str, settings: dict | None = None, **options) -> list[dict]:
    """Run the scenarios in one run; one result each, in order."""
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts],
                                   options=options or None)
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])["results"]


def failed_step(result: dict) -> dict:
    assert result["status"] == "failed", (result["name"], result["status"], result["steps"])
    return next(s for s in result["steps"] if s["status"] == "failed")


def assert_passed(result: dict) -> None:
    assert result["status"] == "passed", (result["name"], result["error"], [
        (s["label"], s["status"], s["error"]) for s in result["steps"]])


def get_json(base: str, path: str):
    with urllib.request.urlopen(base + path, timeout=15) as response:
        return json.loads(response.read())


# --- the fixture itself ----------------------------------------------------------------------------------------------
def test_the_fixture_routes_answer(site):
    module, base = site
    for path in ("/", "/cookies", "/quiet", "/errors", "/button", "/resize", "/late", "/downloads", "/plain",
                 "/files/report-2026.csv", "/files/statement.pdf", "/files/tiny.txt"):
        with urllib.request.urlopen(base + path, timeout=15) as response:
            assert response.status == 200, path
    with urllib.request.urlopen(base + "/files/report-2026.csv", timeout=15) as response:
        assert response.headers["Content-Disposition"] == 'attachment; filename="report-2026.csv"'
        assert response.read() == module.CSV
    module.STATE["mails"] = [module.mail("1", "a@example.test", "Hello", "Your code is 123456")]
    assert get_json(base, "/api/v1/messages")["messages"][0]["Subject"] == "Hello"
    assert get_json(base, "/api/v1/message/1")["Text"] == "Your code is 123456"
    module.STATE["mail_flavor"] = "mailhog"
    assert get_json(base, "/api/v2/messages")["items"][0]["Content"]["Headers"]["Subject"] == ["Hello"]


# --- the steps are known everywhere a step must be known -----------------------------------------------------------
def test_every_new_step_is_in_the_format_the_docs_the_guide_and_the_progress_weights():
    docs = (ROOT / "docs" / "scenarios.md").read_text()
    guide = (ROOT / "src" / "leanqa" / "mcp" / "guide" / "scenarios.md").read_text()
    for name in NEW_STEPS:
        assert name in ACTIONS, name
        assert name in reference.DSL_REFERENCE, name
        assert f"`{name}" in docs, name
        assert name in guide, name
        assert name in runner.ASSERTIONS, name  # a check: counts for "a step confirmed the last action"
    assert STEP_WEIGHT["expect_download"] > 1 and STEP_WEIGHT["mailbox"] > 1
    assert {"expect_storage", "expect_no_console_errors"} <= runner.NEEDS_PAGE


# --- model validation ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("step, message", [
    ("expect_cookie: {secure: true}", "needs the cookie's name"),
    ("expect_cookie: {name: a, colour: red}", "does not know colour"),
    ("expect_cookie: {name: a, same_site: sideways}", "same_site is Strict, Lax or None"),
    ("expect_cookie: {name: a, secure: yes please}", "secure is true or false"),
    ("expect_cookie: {name: a, absent: true, value: x}", "cannot also name value"),
    ("expect_storage: {contains: x}", "needs the storage key"),
    ("expect_storage: {key: a, kind: cookie}", "kind is local"),
    ("expect_storage: {key: a, value: null}", "needs something to compare"),
    ("expect_storage: {key: a, absent: true, contains: x}", "cannot also name a value or contains"),
    ("expect_storage: {key: a, vlaue: x}", "did you mean value"),
    ("expect_no_console_errors: false", "takes true or"),
    ("expect_no_console_errors: {ignore: [3]}", "ignore is a list of texts"),
    ("expect_no_console_errors: {skip: [x]}", "does not know skip"),
    ("expect_download: {name: a.csv}", "needs the control that starts the download"),
    ("expect_download: {click: Export, min_bytes: -1}", "must be at least 0"),
    ("expect_download: {click: Export, min_bytes: 1.5}", "whole number"),
    ("expect_download: {click: Export, min_bytes: 10, max_bytes: 5}", "above max_bytes"),
    ("expect_download: {click: Export, size: 5}", "does not know size"),
    ("mailbox: {save_as: otp}", "pick is code"),
    ("mailbox: {pick: code}", "save_as is a name"),
    ("mailbox: {pick: code, save_as: 'not a name'}", "save_as is a name"),
    ("mailbox: {pick: code, save_as: otp, pattern: '('}", "not a regular expression"),
    ("mailbox: {pick: code, save_as: otp, url: mail.test}", "mailbox url is"),
    ("mailbox: {pick: code, save_as: otp, timeout_ms: 999999999}", "timeout_ms"),
    ("mailbox: otp", "mailbox needs"),
])
def test_a_misspelt_or_incomplete_step_is_refused_before_the_run(step, message):
    with pytest.raises(ScenarioError, match=message):
        Scenario.from_yaml(scenario("Bad", step))


def test_the_short_and_long_forms_are_read_alike():
    ok = Scenario.from_yaml(scenario(
        "Good", "expect_cookie: session", "expect_storage: theme", "expect_no_console_errors: true",
        "expect_no_console_errors", "expect_no_console_errors: {ignore: favicon}",
        "expect_cookie: {name: a, same_site: strict}",
        "expect_download: {click: Export, type: .CSV}",
        "mailbox: {pick: LINK, save_as: link, url: 'http://localhost:8025'}"))
    values = [s.value for s in ok.steps]
    assert values[0] == {"name": "session"}
    assert values[1] == {"key": "theme", "kind": "local"}
    assert values[2] == {} and values[3] == {}
    assert values[4] == {"ignore": ["favicon"]}
    assert values[5]["same_site"] == "Strict"
    assert values[6]["click"] == {"text": "Export"} and values[6]["type"] == ".csv"
    assert values[7]["pick"] == "link"
    assert ok.steps[2].label() == "expect_no_console_errors"
    again = Scenario.from_yaml(scenario("Again", *(json.dumps(s.to_raw()) for s in ok.steps)))
    assert [s.value for s in again.steps] == values  # what is stored and written back reads the same


# --- expect_cookie ---------------------------------------------------------------------------------------------------
async def test_expect_cookie_passes_on_what_the_page_set_and_fails_on_what_it_did_not(core, site):
    _, base = site
    results = await run(
        core, base,
        scenario("Cookies hold", "goto: /cookies",
                 "expect_cookie: {name: theme, value: dark, same_site: Lax, secure: false, http_only: false}",
                 "expect_cookie: {name: session, secure: true, http_only: true, same_site: Strict}",
                 "expect_cookie: {name: theme, contains: ar, domain: 127.0.0.1}",
                 "expect_cookie: plain",
                 "expect_cookie: js_flag",  # set by the page 400 ms after it loaded: the step waits for it
                 "expect_cookie: {name: ghost, absent: true}"),
        scenario("Wrong value", "goto: /cookies", "expect_cookie: {name: theme, value: light}"),
        scenario("Wrong flags", "goto: /cookies", "expect_cookie: {name: theme, secure: true, http_only: true}"),
        scenario("Missing", "goto: /cookies", "expect_cookie: {name: cart}"),
        scenario("Not absent", "goto: /cookies", "expect_cookie: {name: plain, absent: true}"),
        scenario("Another domain", "goto: /cookies", "expect_cookie: {name: theme, domain: other.example.test}"),
        scenario("Session value stays hidden", "goto: /cookies", "expect_cookie: {name: session, value: guessed}"))
    assert_passed(results[0])
    value = failed_step(results[1])["error"]
    assert "theme" in value and "“dark”" in value and "“light”" in value and "expected" in value
    flags = failed_step(results[2])["error"]
    assert "is not Secure, expected Secure" in flags and "is not HttpOnly, expected HttpOnly" in flags
    missing = failed_step(results[3])["error"]
    assert "expected a cookie named “cart”" in missing and "none is set" in missing
    assert "theme" in missing and "session" in missing and "plain" in missing  # the cookie names that are there
    assert "is set" in failed_step(results[4])["error"] and "expected no cookie named “plain”" in failed_step(results[4])["error"]
    assert "other.example.test" in failed_step(results[5])["error"] and "none is set" in failed_step(results[5])["error"]
    hidden = failed_step(results[6])["error"]
    assert "opaque-value" not in hidden and "characters, not shown" in hidden


# --- expect_storage --------------------------------------------------------------------------------------------------
async def test_expect_storage_compares_text_and_json_and_lists_the_keys_it_found(core, site):
    _, base = site
    stored = '{"cart":{"count":2},"tags":["a","b"],"compact":true}'
    results = await run(
        core, base,
        scenario("Storage holds", "goto: /cookies",
                 "expect_storage: {key: theme, value: dark}",
                 "expect_storage: {key: theme, contains: ar, kind: local}",
                 "expect_storage: {key: prefs, value: {cart: {count: 2}}}",
                 "expect_storage: {key: prefs, value: {tags: [b], compact: true}}",
                 f"expect_storage: {{key: prefs, value: '{stored}'}}",
                 "expect_storage: {key: count, value: 3}",
                 "expect_storage: {key: step, kind: session, value: two}",
                 "expect_storage: {key: late, value: later}",  # written 400 ms after load: the step waits
                 "expect_storage: {key: nothing, absent: true}",
                 "expect_storage: {key: nothing, kind: session, absent: true}"),
        scenario("Wrong text", "goto: /cookies", "expect_storage: {key: theme, value: light}"),
        scenario("Wrong json", "goto: /cookies", "expect_storage: {key: prefs, value: {cart: {count: 5}}}"),
        scenario("Missing key", "goto: /cookies", "expect_storage: {key: basket}"),
        scenario("Wrong store", "goto: /cookies", "expect_storage: {key: step, value: two}"),
        scenario("Present but absent wanted", "goto: /cookies", "expect_storage: {key: theme, absent: true}"),
        scenario("Session key but absent wanted", "goto: /cookies",
                 "expect_storage: {key: step, kind: session, absent: true}"),
        scenario("Not json", "goto: /cookies", "expect_storage: {key: theme, value: {a: 1}}"),
        scenario("Token stays hidden", "goto: /cookies", "expect_storage: {key: auth_token, value: guessed}"))
    assert_passed(results[0])
    assert "“light”" in failed_step(results[1])["error"] and "“dark”" in failed_step(results[1])["error"]
    assert "$.cart.count is 2, expected 5" in failed_step(results[2])["error"]
    missing = failed_step(results[3])["error"]
    assert "expected localStorage to hold the key “basket”" in missing and "theme" in missing and "prefs" in missing
    wrong_store = failed_step(results[4])["error"]  # step is in sessionStorage, the default reads localStorage
    assert "expected localStorage to hold the key “step”" in wrong_store
    assert "expected no key “theme” in localStorage" in failed_step(results[5])["error"]
    assert "expected no key “step” in sessionStorage" in failed_step(results[6])["error"]
    assert "which is not JSON" in failed_step(results[7])["error"]
    token = failed_step(results[8])["error"]
    assert "plainword" not in token and "characters, not shown" in token


# --- expect_no_console_errors ----------------------------------------------------------------------------------------
async def test_expect_no_console_errors_names_what_the_page_logged_and_ignores_what_is_asked(core, site):
    _, base = site
    results = await run(
        core, base,
        scenario("Quiet page", "goto: /quiet", "expect_no_console_errors: true"),
        scenario("Benign error ignored", "goto: /resize",
                 "expect_no_console_errors: {ignore: [ResizeObserver loop]}"),
        scenario("A page that logs errors", "goto: /errors", "expect_no_console_errors: true"),
        scenario("The ignore list is not enough", "goto: /errors",
                 "expect_no_console_errors: {ignore: [Payment widget]}"),
        scenario("A new page forgets the old one", "goto: /errors", "goto: /quiet", "expect_no_console_errors: true"),
        scenario("Since the previous such step", "goto: /button",
                 "expect_no_console_errors: {ignore: [Boot warning]}",
                 "click: {role: button, name: Break it}",
                 "expect_no_console_errors: {ignore: [Button broke]}"),
        scenario("A click that logs an error", "goto: /button", "expect_no_console_errors: {ignore: [Boot warning]}",
                 "click: {role: button, name: Break it}", "expect_no_console_errors: {ignore: [Boot warning]}"),
        scenario("An error just after the load", "goto: /late", "expect_no_console_errors: true"),
        scenario("As the first step", "expect_no_console_errors: true"))
    assert_passed(results[0])
    assert_passed(results[1])
    both = failed_step(results[2])["error"]
    assert "the page logged 2" in both and "Payment widget failed to load" in both and "Cart total is not a number" in both
    assert "plain log" not in both  # a log line is not an error
    assert "ignore" in both  # says how to accept one
    one = failed_step(results[3])["error"]
    assert "the page logged 1" in one and "Cart total is not a number" in one and "Payment widget" not in one
    assert_passed(results[4])
    assert_passed(results[5])
    later = failed_step(results[6])["error"]
    assert "Button broke later" in later and "Boot warning" not in later
    assert "Late widget error" in failed_step(results[7])["error"]
    assert_passed(results[8])  # nothing opened yet: the step opens the start page and finds it clean


async def test_the_console_watch_reads_uncaught_exceptions_and_skips_what_is_not_the_apps():
    class FakePage:
        main_frame = object()

        def __init__(self):
            self.handlers: dict[str, list] = {}

        def on(self, event, handler):
            self.handlers.setdefault(event, []).append(handler)

        def remove_listener(self, event, handler):
            self.handlers[event].remove(handler)

        def fire(self, event, *args):
            for handler in list(self.handlers.get(event, [])):
                handler(*args)

    def message(kind, text, url="", line=0):
        return SimpleNamespace(type=kind, text=text, location={"url": url, "lineNumber": line} if url else {})

    page, monitor = FakePage(), SimpleNamespace(muted=False)
    watch = runner.ConsoleWatch(page, monitor)
    page.fire("console", message("error", "Boom", "http://x.test/app.js", 41))
    page.fire("console", message("warning", "careful"))
    page.fire("console", message("log", "fine"))
    page.fire("console", message("error", "Failed to load resource: net::ERR_BLOCKED_BY_CLIENT"))
    page.fire("console", message("error", "Failed to load resource: the server responded with a status of 404"))
    page.fire("console", message("error", "   "))
    page.fire("pageerror", Exception("TypeError: x is undefined\n    at app.js:1"))
    monitor.muted = True
    page.fire("console", message("error", "LeanQA's own probe"))
    page.fire("pageerror", Exception("a probe threw"))
    monitor.muted = False
    kept = watch.take()
    assert [(e["kind"], e["text"], e["where"]) for e in kept] == [
        ("console error", "Boom", "http://x.test/app.js:42"),
        ("console error", "Failed to load resource: the server responded with a status of 404", ""),
        ("uncaught exception", "TypeError: x is undefined", "")]
    assert watch.take() == []  # reading empties it: the next read is since this one
    page.fire("console", message("error", "old page"))
    page.fire("request", SimpleNamespace(is_navigation_request=lambda: True, frame=FakePage.main_frame))
    page.fire("request", SimpleNamespace(is_navigation_request=lambda: True, frame=object()))  # an iframe
    page.fire("request", SimpleNamespace(is_navigation_request=lambda: False, frame=FakePage.main_frame))
    assert watch.take() == []  # a new document forgets what the old one logged
    page.fire("console", message("error", "kept across an iframe load"))
    page.fire("request", SimpleNamespace(is_navigation_request=lambda: True, frame=object()))
    assert [e["text"] for e in watch.take()] == ["kept across an iframe load"]
    watch.detach()
    assert not any(page.handlers.values())


# --- expect_download -------------------------------------------------------------------------------------------------
async def test_expect_download_checks_name_size_and_type_and_keeps_the_file(core, site):
    module, base = site
    results = await run(
        core, base,
        scenario("Download holds", "goto: /downloads",
                 "expect_download: {click: {text: Export CSV}, name: 'REPORT-*.csv', min_bytes: 10, max_bytes: 100, type: csv}",
                 "expect_download: {click: {text: Export CSV}, type: text/csv}",
                 "expect_download: {click: {text: Statement}, name: statement.pdf, min_bytes: 1000, type: application/pdf}",
                 "expect_download: {click: {text: Tiny note}, type: 'text/*', max_bytes: 2}"),
        scenario("Wrong name", "goto: /downloads", "expect_download: {click: {text: Export CSV}, name: 'ledger-*.csv'}"),
        scenario("Too small", "goto: /downloads", "expect_download: {click: {text: Tiny note}, min_bytes: 100}"),
        scenario("Too big", "goto: /downloads", "expect_download: {click: {text: Statement}, max_bytes: 100}"),
        scenario("Wrong content type", "goto: /downloads", "expect_download: {click: {text: Tiny note}, type: text/csv}"),
        scenario("Wrong extension", "goto: /downloads", "expect_download: {click: {text: Statement}, type: csv}"),
        scenario("No download starts", "goto: /downloads", "expect_download: {click: {text: Open help page}}"),
        scenario("Nothing to click", "goto: /downloads", "expect_download: {click: {text: Export XLSX}}"))
    assert_passed(results[0])
    kept = [s["download"] for s in results[0]["steps"] if s.get("download")]
    assert len(kept) == 4
    first = core.settings.artifacts_dir / kept[0]
    assert first.name.endswith("-report-2026.csv") and first.read_bytes() == module.CSV
    assert "downloaded “report-2026.csv” (" in results[0]["steps"][1]["note"]
    assert "text/csv" in results[0]["steps"][1]["note"]
    name = failed_step(results[1])["error"]
    assert "“report-2026.csv”" in name and "ledger-*.csv" in name and "the name does not match" in name
    assert "has 2 bytes, expected at least 100" in failed_step(results[2])["error"]
    assert "expected at most 100" in failed_step(results[3])["error"]
    kind = failed_step(results[4])["error"]
    assert "content type is text/plain, expected text/csv" in kind and "“tiny.txt”" in kind
    assert "extension is .pdf, expected .csv" in failed_step(results[5])["error"]
    none = failed_step(results[6])["error"]
    assert "started no download" in none and "/downloads" in none
    assert "Export XLSX" in failed_step(results[7])["error"]


async def test_a_download_click_follows_the_write_guard_of_a_click(core, site):
    module, base = site
    approved_off = ("goto: /downloads", "expect_download: {click: {text: Send report}, min_bytes: 1}")
    results = await run(
        core, base,
        scenario("Model written", *approved_off, tags="ai"),
        scenario("Caller written", *approved_off))
    held, own = results
    assert [s["status"] for s in held["steps"]] == ["passed", "skipped"], held["steps"]
    assert "its label says it changes data" in held["steps"][1]["note"]
    assert not any(s.get("download") for s in held["steps"])
    assert_passed(own)  # a scenario the caller wrote is never held back
    assert [e["path"] for e in get_json(base, "/__log") if e["path"].startswith("/files/")] == [
        "/files/report-2026.csv"]  # one download in all: the caller's
    reset = await run(core, base, scenario("Approved", *approved_off, tags="ai"), auto_approve=True)
    assert_passed(reset[0])
    del module


# --- mailbox ---------------------------------------------------------------------------------------------------------
def mails(module, base):
    module.STATE["mails"] = [
        module.mail("m4", "other@example.test", "Your code", "Your code is 999999. Link: " + base + "/plain?wrong=1"),
        module.mail("m3", "qa-user@example.test", "Welcome aboard", "Welcome! Nothing to enter here."),
        module.mail("m2", "qa-user@example.test", "Your code", "Use 482913 to sign in. It expires in 10 minutes. "
                    f"Or open {base}/plain?verified=1 (reference 20260101)."),
        module.mail("m1", "qa-user@example.test", "Your code", "Use 111111 to sign in.")]


async def test_mailbox_saves_a_code_and_a_link_for_the_steps_after_it(core, site):
    module, base = site
    mails(module, base)
    results = await run(
        core, base,
        scenario("Code from Mailpit", f"mailbox: {{url: '{base}', to: qa-user, subject: your code, pick: code, save_as: otp}}",
                 "goto: '/plain?code=${otp}'", "expect_url: code=482913"),
        scenario("Code with a pattern", "mailbox: {to: qa-user, subject: your code, pick: code, save_as: ref, "
                 "pattern: 'reference (\\d+)', url: '" + base + "'}", "goto: '/plain?ref=${ref}'", "expect_url: ref=20260101"),
        scenario("Link from Mailpit", f"mailbox: {{url: '{base}', to: qa-user, subject: your code, pick: link, save_as: link, "
                 "pattern: verified}", "goto: '${link}'", "expect_url: verified=1", "expect_text: No file here"))
    for result in results:
        assert_passed(result)
    assert "482913" not in json.dumps(results[0]["steps"][0]["note"])  # the value itself is not written down
    assert "a code of 6 characters" in results[0]["steps"][0]["note"]
    assert "${otp}" in results[0]["steps"][0]["note"]
    log = get_json(base, "/__log")
    assert log and all(e["method"] == "GET" for e in log), log  # the mailbox is only read
    assert any(e["path"] == "/api/v1/message/m2" for e in log)
    assert not any(e["path"] == "/api/v1/message/m1" for e in log)  # the newest match only


async def test_mailbox_reads_mailhog_too_and_a_link_in_markup(core, site):
    module, base = site
    module.STATE["mail_flavor"] = "mailhog"
    module.STATE["mails"] = [
        module.mail("h2", "qa-user@example.test", "Confirm your address", "plain words",
                    html=f'<p>Hi</p><a href="{base}/plain?confirmed=1&amp;x=2">Confirm</a><p>Code 7788</p>'),
        module.mail("h1", "qa-user@example.test", "Old", "Use 000000")]
    results = await run(
        core, base,
        scenario("MailHog link", f"mailbox: {{url: '{base}', subject: confirm, pick: link, save_as: link}}",
                 "goto: '${link}'", "expect_url: confirmed=1", "expect_url: x=2"),
        scenario("MailHog code", f"mailbox: {{url: '{base}', subject: confirm, pick: code, save_as: otp}}",
                 "goto: '/plain?c=${otp}'", "expect_url: c=7788"))
    assert_passed(results[0])
    assert_passed(results[1])
    assert any(e["path"] == "/api/v2/messages" for e in get_json(base, "/__log"))


async def test_mailbox_says_which_messages_it_saw_when_none_fits(core, site):
    module, base = site
    mails(module, base)
    short = ", timeout_ms: 600"
    results = await run(
        core, base,
        scenario("No such recipient", f"mailbox: {{url: '{base}', to: nobody@example.test, pick: code, save_as: otp{short}}}"),
        scenario("No such subject", f"mailbox: {{url: '{base}', subject: invoice, pick: code, save_as: otp{short}}}"),
        scenario("A message with no link", f"mailbox: {{url: '{base}', to: qa-user, subject: welcome, pick: link, "
                 f"save_as: link{short}}}"),
        scenario("A code that is not there", f"mailbox: {{url: '{base}', to: qa-user, subject: welcome, pick: code, "
                 f"save_as: otp, pattern: 'PIN (\\d+)'{short}}}"))
    nobody = failed_step(results[0])["error"]
    assert "to nobody@example.test" in nobody and "no message" in nobody and "among the 4" in nobody
    assert "Your code" in nobody and "other@example.test" in nobody  # what was there
    assert "invoice" in failed_step(results[1])["error"] and "Welcome aboard" in failed_step(results[1])["error"]
    nolink = failed_step(results[2])["error"]
    assert "holds no link" in nolink and "Welcome aboard" in nolink and "Nothing to enter here" in nolink
    assert "holds no code matching 'PIN (\\\\d+)'" in failed_step(results[3])["error"] or "holds no code" in failed_step(results[3])["error"]


async def test_mailbox_only_contacts_a_mailbox_on_this_machine(core, site):
    _, base = site
    results = await run(
        core, base,
        scenario("A public mail service", "mailbox: {url: 'https://mail.example.invalid', pick: code, save_as: otp, "
                 "timeout_ms: 500}"),
        scenario("Nothing is listening", "mailbox: {url: 'http://127.0.0.1:1', pick: code, save_as: otp, "
                 "timeout_ms: 500}"))
    public = failed_step(results[0])
    assert "mail.example.invalid was not contacted" in public["error"] and "mailbox_url" in public["error"]
    down = failed_step(results[1])
    assert "did not answer" in down["error"] and "Mailpit or MailHog" in down["error"]
    assert down["cause"] == "environment"


def test_the_mailbox_address_is_local_or_the_projects_own():
    ctx = SimpleNamespace(project_settings={}, log=lambda *a, **k: None)
    assert runner._mailbox_base(ctx, "") == "http://127.0.0.1:8025"
    assert runner._mailbox_base(ctx, "http://localhost:8025/") == "http://localhost:8025"
    assert runner._mailbox_base(ctx, "http://[::1]:8025") == "http://[::1]:8025"
    for outside in ("http://mail.example.test:8025", "https://mailtrap.io", "http://10.0.0.5:8025", "ftp://127.0.0.1"):
        with pytest.raises(runner.StepFailed):
            runner._mailbox_base(ctx, outside)
    own = SimpleNamespace(project_settings={"mailbox_url": "http://mailpit:8025/"}, log=lambda *a, **k: None)
    assert runner._mailbox_base(own, "") == "http://mailpit:8025"
    assert runner._mailbox_base(own, "http://mailpit:8025") == "http://mailpit:8025"
    with pytest.raises(runner.StepFailed):  # the setting names one address, not every address
        runner._mailbox_base(own, "http://mailpit:9999")


def test_the_picking_of_codes_and_links():
    message = {"text": "Hi 12 and 2026 then 482913. See https://app.test/verify?t=1, or https://app.test/other.",
               "html": '<a href="https://app.test/a?x=1&amp;y=2">go</a>', "subject": "s", "to": [], "snippet": ""}
    assert runner._mail_pick(message, {"pick": "code"}) == "2026"  # the first 4 to 8 digits
    assert runner._mail_pick(message, {"pick": "code", "pattern": r"\b\d{6}\b"}) == "482913"
    assert runner._mail_pick(message, {"pick": "code", "pattern": r"then (\d+)"}) == "482913"
    assert runner._mail_pick(message, {"pick": "code", "pattern": r"PIN"}) == ""
    assert runner._mail_pick(message, {"pick": "link"}) == "https://app.test/verify?t=1"  # no trailing comma
    assert runner._mail_pick(message, {"pick": "link", "pattern": "other"}) == "https://app.test/other"
    assert runner._mail_pick({**message, "text": ""}, {"pick": "link"}) == "https://app.test/a?x=1&y=2"
    assert runner._mail_pick({**message, "text": "", "html": ""}, {"pick": "link"}) == ""


# --- export ----------------------------------------------------------------------------------------------------------
def test_the_new_steps_are_exported_as_playwright_code_or_as_comments():
    exported = to_pytest([Scenario.from_yaml(scenario(
        "Export them", "goto: /",
        "expect_cookie: {name: session, secure: true, http_only: true, same_site: Lax, value: x}",
        "expect_cookie: {name: old, absent: true}",
        "expect_storage: {key: theme, value: dark}",
        "expect_storage: {key: prefs, kind: session, value: {a: 1}, contains: a}",
        "expect_storage: {key: gone, absent: true}",
        "expect_no_console_errors: true",
        "expect_download: {click: {text: Export}, name: 'report-*.csv', min_bytes: 1, max_bytes: 9, type: csv}",
        "expect_download: {click: {text: Export}, type: text/csv}",
        "mailbox: {pick: code, save_as: otp}"))], "http://x.test")
    compile(exported, "exported.py", "exec")  # it is valid Python, the multi-line download included
    assert "page.context.cookies()" in exported and "cookie['httpOnly'] is True" in exported
    assert "cookie['sameSite'] == 'Lax'" in exported and "assert not [c for c in page.context.cookies()" in exported
    assert "window.localStorage.getItem(k)', 'theme'" in exported and "parsed == {'a': 1}" in exported
    assert "window.sessionStorage" in exported and "is None" in exported
    assert "with page.expect_download() as download_info:\n        page.get_by_text('Export').first.click()\n" in exported
    assert "fnmatch" in exported and "size >= 1" in exported and "size <= 9" in exported
    assert "name.lower().endswith('.csv')" in exported
    assert "# expect_no_console_errors:" in exported and "# mailbox:" in exported
    assert "${otp}" in exported


def test_scenario_text_never_becomes_code_in_the_export():
    exported = to_pytest([Scenario.from_yaml(
        'name: Odd\nsteps:\n  - mailbox: {pick: code, save_as: otp}\n  - expect_download: {click: {text: "x\\n\\"; import os"},'
        ' type: "text/csv\\nimport os"}\n')], "http://x.test")
    compile(exported, "exported.py", "exec")
    assert "\nimport os" not in exported
