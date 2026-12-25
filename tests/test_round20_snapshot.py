"""Round 20: the page's markup kept where something went wrong, and the console record of a run."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from leanqa.core import LeanQA
from leanqa.engine import context as context_module
from leanqa.engine.context import (
    CONSOLE_MAX_LINES,
    ISSUE_HTML_KEY,
    SNAPSHOT_BULK,
    SNAPSHOT_MAX_BYTES,
    RunContext,
    clean_html,
)
from leanqa.mcp.server import issue_text
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round20" / "snap_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round20_snap_server", FIXTURE)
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


def artifact(core: LeanQA, relative: str) -> Path:
    return core.settings.artifacts_dir / relative


def failed_step(detail: dict) -> dict:
    return next(s for r in detail["results"] for s in r["steps"] if s["status"] == "failed")


def snapshots(core: LeanQA, detail: dict) -> list[Path]:
    return sorted((core.settings.artifacts_dir / detail["id"]).glob("*.html"))


def words(*parts: str) -> str:
    """A secret value built at run time (a plain word list, never a literal that looks like a key)."""
    return "-".join(parts)


BROKEN = """name: Broken
steps:
  - goto: /snap/broken
  - fill: {target: {label: Note}, value: "${QA_NOTE}"}
  - expect_text: "text that this page does not hold"
"""


# --- the cleaning function, no browser ---------------------------------------------------------------------
def test_a_password_field_loses_its_value_whatever_the_quotes_or_the_case():
    for tag in ('<input type="password" value="s3cret">', "<input type='password' value='s3cret'>",
                "<input type=password value=s3cret>", '<INPUT TYPE="PASSWORD" VALUE="s3cret">',
                '<input value="s3cret" type="password" name="x">', '<input type = "password"  value = "s3cret" />'):
        cleaned, removed = clean_html(f"<p>a</p>{tag}<p>b</p>")
        assert "s3cret" not in cleaned, (tag, cleaned)
        assert cleaned.startswith("<p>a</p><") and cleaned.endswith("><p>b</p>") or cleaned.endswith("/><p>b</p>")
        assert removed["secret fields"] == 1, tag


def test_only_the_value_is_blanked_and_the_rest_of_the_tag_is_kept():
    cleaned, _ = clean_html('<input class="a b" id="pw" type="password" value="x>y" autocomplete="off" required>')
    assert cleaned == '<input class="a b" id="pw" type="password" value="" autocomplete="off" required>'


def test_an_input_named_like_a_secret_is_blanked():
    for name in ("password", "user_passwd", "api-token", "client_secret", "otp_code", "cvv", "cardnumber", "_csrf"):
        cleaned, _ = clean_html(f'<input type="text" name="{name}" value="hidden-value">')
        assert "hidden-value" not in cleaned, name
        cleaned, _ = clean_html(f'<input type="hidden" id={name} value=hidden-value>')
        assert "hidden-value" not in cleaned, name


def test_a_csrf_or_token_meta_tag_loses_its_content():
    for tag in ('<meta name="csrf-token" content="abc123">', "<meta name='x-csrf' content='abc123'>",
                '<META NAME="api-token" CONTENT="abc123">', '<meta content="abc123" name="csrf-param">'):
        cleaned, removed = clean_html(tag)
        assert "abc123" not in cleaned, tag
        assert removed["secret fields"] == 1
    kept = '<meta name="description" content="A page about tokens of appreciation">'
    assert clean_html(kept)[0] == kept
    assert clean_html('<meta name="viewport" content="width=device-width">')[0].count("width=device-width") == 1


def test_a_long_inline_script_is_replaced_and_says_how_many_characters_went():
    body = "var a = '" + "x" * 4000 + "';"
    cleaned, removed = clean_html(f'<script type="module" id="boot">{body}</script><p>after</p>')
    assert cleaned == f'<script type="module" id="boot">/* {len(body)} characters removed */</script><p>after</p>'
    assert removed["long scripts"] == 1


def test_short_scripts_and_scripts_with_a_source_are_kept():
    markup = ('<script>window.ready = true;</script><script src="/app.js"></script>'
              '<script src="/app.js" defer></script><script type="application/json">{"a": 1}</script>')
    assert clean_html(markup)[0] == markup
    edge = "x" * SNAPSHOT_BULK
    assert clean_html(f"<script>{edge}</script>")[0] == f"<script>{edge}</script>"
    assert "removed" in clean_html(f"<script>{edge}y</script>")[0]


def test_a_long_data_address_is_replaced_and_a_short_one_kept():
    long_uri = "data:image/png;base64," + "A" * 5000
    cleaned, removed = clean_html(f'<img src="{long_uri}"><div style="background: url({long_uri})"></div>')
    assert "AAAA" not in cleaned and cleaned.count("characters-removed") == 2
    assert removed["long data addresses"] == 2
    short = '<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">'
    assert clean_html(short)[0] == short


def test_markup_that_only_looks_similar_is_left_alone():
    kept = ('<input type="text" value="keep me"><input type="text" name="username" value="ann">'
            '<textarea name="notes">type="password" value="x" name="token"</textarea>'
            '<!-- <input type="password" value="in a comment"> -->'
            '<style>.a::after { content: \'<input type="password" value="x">\' }</style>'
            '<p>The password field: <code>&lt;input type="password" value="x"&gt;</code></p>'
            '<input type="checkbox" name="remember" value="1" checked><button name="go" value="ok">Go</button>')
    assert clean_html(kept) == (kept, {"secret fields": 0, "long scripts": 0, "long data addresses": 0})


def test_the_text_between_tags_is_never_changed():
    markup = ('<html lang="en"><body class=a><p>1 &lt; 2 &amp;&amp; 3 > 2</p><input name=q value="a>b">'
              '<script>if (a < b && c > d) { x = "</p>"; }</script></body></html>')
    assert clean_html(markup)[0] == markup


# --- the console file, no browser ---------------------------------------------------------------------------
def make_context(settings, **project_settings) -> RunContext:
    db = SimpleNamespace(add_event=lambda *a, **k: None)
    return RunContext(run_id="runconsole", project={"id": "p", "base_url": "http://x", "settings": project_settings},
                      settings=settings, db=db, emit=lambda _e: None, ask_permission=None)  # type: ignore[arg-type]


def test_the_console_file_stops_at_the_limit_and_ends_with_the_count_dropped(settings, monkeypatch):
    monkeypatch.setattr(context_module, "CONSOLE_MAX_LINES", 5)
    ctx = make_context(settings)
    for n in range(12):
        ctx.console_record("error", f"message {n}", "http://x/", "http://x/app.js:3")
    ctx.console_flush()
    lines = [json.loads(line) for line in (ctx.run_dir / "console.jsonl").read_text().splitlines()]
    assert [line["text"] for line in lines[:5]] == [f"message {n}" for n in range(5)]
    assert len(lines) == 6 and lines[5]["dropped"] == 7 and "7 more messages" in lines[5]["text"], lines[5:]
    assert set(lines[0]) == {"t_ms", "level", "text", "url", "location"}
    assert CONSOLE_MAX_LINES == 5000


def test_console_text_is_cut_and_secrets_are_masked(settings):
    ctx = make_context(settings)
    secret = words("river", "stone", "42")
    ctx.add_secret(secret)
    ctx.console_record("log", f"token {secret} " + "y" * 5000, f"http://x/?k={secret}", "")
    (line,) = [json.loads(x) for x in (ctx.run_dir / "console.jsonl").read_text().splitlines()]
    assert secret not in json.dumps(line) and len(line["text"]) == 2000


# --- a failed step keeps the page's markup -------------------------------------------------------------------
async def test_a_failed_step_keeps_the_markup_without_secrets_or_long_scripts(core, site):
    module, base = site
    secret = words("river", "stone", "42")
    detail = await run(core, base, BROKEN, secrets={"QA_NOTE": secret})
    step = failed_step(detail)
    assert step["html"].startswith(detail["id"] + "/") and step["html"].endswith(".html"), step
    text = artifact(core, step["html"]).read_text(encoding="utf-8")
    assert module.MARKER in text and 'id="marker"' in text
    assert "keep me" in text
    for hidden in (module.PASSWORD_VALUE, module.CSRF_VALUE, secret):
        assert hidden not in text, hidden
    assert "You typed ••••" in text  # the secret the scenario typed was on the page, and is masked
    assert module.SHORT_SCRIPT in text  # a short inline script stays
    assert module.LONG_FILLER not in text and "x" * 200 not in text
    assert re.search(r"/\* \d+ characters removed \*/", text)
    (issue,) = [i for i in detail["issues"] if i["kind"] == "assertion"]
    assert issue["details"][ISSUE_HTML_KEY] == step["html"]


async def test_a_run_that_passes_writes_no_snapshot(core, site):
    _, base = site
    detail = await run(core, base, "name: Fine\nsteps:\n  - goto: /snap/ok\n  - expect_text: Marker element\n")
    assert [r["status"] for r in detail["results"]] == ["passed"], detail["results"]
    assert snapshots(core, detail) == []
    assert all(ISSUE_HTML_KEY not in i["details"] for i in detail["issues"])


async def test_a_page_over_the_size_limit_is_cut_with_a_comment(core, site):
    _, base = site
    detail = await run(core, base, "name: Big\nsteps:\n  - goto: /snap/big\n  - expect_text: nothing like this\n")
    data = artifact(core, failed_step(detail)["html"]).read_bytes()
    comment = re.search(rb"<!-- LeanQA cut this snapshot at 400000 bytes; the page was (\d+) bytes -->$", data)
    assert comment, data[-200:]
    assert int(comment.group(1)) > 800_000
    assert len(data) <= SNAPSHOT_MAX_BYTES + len(comment.group(0))


# --- an issue keeps it too ------------------------------------------------------------------------------------
A11Y = "name: Images\nsteps:\n  - goto: /snap/a11y\n  - audit: [a11y]\n"


async def test_an_accessibility_issue_has_the_snapshot_and_get_issue_names_the_file(core, site):
    _, base = site
    detail = await run(core, base, A11Y)
    found = [i for i in detail["issues"] if i["kind"] == "a11y"]
    assert found, detail["issues"]
    for issue in found:
        saved = issue["details"][ISSUE_HTML_KEY]
        assert artifact(core, saved).is_file() and artifact(core, saved).read_text().lower().startswith("<!doctype html>")
        assert isinstance(issue["details"].get("html"), list)  # the elements' own markup is not replaced
        text = issue_text(core, issue, "http://panel.test")
        assert f"HTML file: {artifact(core, saved)}" in text.splitlines(), text
    assert len({i["details"][ISSUE_HTML_KEY] for i in found}) == 1  # one snapshot per page, shared


async def test_a_security_issue_has_no_snapshot(core, site):
    _, base = site
    detail = await run(core, base, "name: Headers\nsteps:\n  - goto: /snap/ok\n  - audit: [security]\n")
    found = [i for i in detail["issues"] if i["kind"] == "security"]
    assert found, detail["issues"]
    assert all(ISSUE_HTML_KEY not in i["details"] for i in found)
    assert "HTML file:" not in issue_text(core, found[0], "http://panel.test")
    assert snapshots(core, detail) == []


# --- the setting ---------------------------------------------------------------------------------------------------
async def test_capture_html_off_writes_nothing(core, site):
    _, base = site
    detail = await run(core, base, BROKEN, {**QUIET, "capture_html": "off"}, secrets={"QA_NOTE": "a-note"})
    assert "html" not in failed_step(detail)
    assert snapshots(core, detail) == []
    detail = await run(core, base, A11Y, {**QUIET, "capture_html": "off"})
    assert detail["issues"] and snapshots(core, detail) == []
    assert all(ISSUE_HTML_KEY not in i["details"] for i in detail["issues"])


async def test_capture_html_failures_keeps_the_failed_step_and_not_the_issue(core, site):
    _, base = site
    detail = await run(core, base, BROKEN, {**QUIET, "capture_html": "failures"}, secrets={"QA_NOTE": "a-note"})
    assert artifact(core, failed_step(detail)["html"]).is_file()
    detail = await run(core, base, A11Y, {**QUIET, "capture_html": "failures"})
    assert [i for i in detail["issues"] if i["kind"] == "a11y"]
    assert snapshots(core, detail) == []
    assert all(ISSUE_HTML_KEY not in i["details"] for i in detail["issues"])


def test_a_wrong_setting_value_reads_as_the_default(settings):
    ctx = make_context(settings, capture_html="sometimes", capture_console="loud")
    assert ctx.html_mode() == "issues" and ctx.console_mode() == "errors"
    ctx = make_context(settings, capture_html="failures", capture_console="all")
    assert ctx.html_mode() == "failures" and ctx.console_mode() == "all"


async def test_the_snapshot_limit_leaves_the_run_finishing(core, site, monkeypatch):
    _, base = site
    monkeypatch.setattr(context_module, "SNAPSHOT_MAX_FILES", 2)
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    texts = [BROKEN.replace("name: Broken", f"name: Broken {n}") for n in range(3)]
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts],
                                   secrets={"QA_NOTE": "a-note"})
    await core.wait_run(started["id"], timeout=120)
    detail = core.run_detail(started["id"])
    assert detail["status"] not in ("queued", "running", "paused"), detail["status"]
    failed = [s for r in detail["results"] for s in r["steps"] if s["status"] == "failed"]
    assert len(failed) == 3, detail["results"]
    assert [bool(s.get("html")) for s in failed] == [True, True, False]
    assert len(snapshots(core, detail)) == 2


# --- the console record ---------------------------------------------------------------------------------------
CONSOLE = "name: Console\nsteps:\n  - goto: /snap/console\n  - wait: 500\n  - expect_text: Console page\n"


def read_console(core: LeanQA, detail: dict) -> list[dict]:
    path = core.settings.artifacts_dir / detail["id"] / "console.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def filed(detail: dict) -> set[tuple[str, str]]:
    return {(i["kind"], i["title"]) for i in detail["issues"]}


async def test_all_console_output_is_recorded_without_making_issues(core, site):
    _, base = site
    everything = await run(core, base, CONSOLE, {**QUIET, "capture_console": "all"})
    errors_only = await run(core, base, CONSOLE, QUIET)
    lines = read_console(core, everything)
    levels = {line["level"]: line for line in lines if line["text"].endswith("-message-here")
              or "message-here" in line["text"]}
    assert {"warning", "info", "error", "pageerror"} <= set(levels), lines
    assert "warn-message-here" in levels["warning"]["text"] and "info-message-here" in levels["info"]["text"]
    assert levels["error"]["text"] == "error-message-here"
    assert "uncaught-message-here" in levels["pageerror"]["text"]
    for line in lines:
        assert set(line) >= {"t_ms", "level", "text", "url", "location"}
        assert isinstance(line["t_ms"], int) and line["url"].endswith("/snap/console")
    assert levels["error"]["location"].endswith("/snap/console:4"), levels["error"]
    assert filed(everything) == filed(errors_only)
    assert any("error-message-here" in title for _, title in filed(everything))
    assert any("uncaught-message-here" in title for _, title in filed(everything))
    only = read_console(core, errors_only)
    assert {line["level"] for line in only} == {"error", "pageerror"}, only
    assert sum("message-here" in line["text"] for line in only) == 2


async def test_a_run_without_console_output_writes_no_console_file(core, site):
    _, base = site
    detail = await run(core, base, "name: Fine\nsteps:\n  - goto: /snap/ok\n  - expect_text: Marker element\n",
                       {**QUIET, "capture_console": "all"})
    assert not (core.settings.artifacts_dir / detail["id"] / "console.jsonl").exists()
