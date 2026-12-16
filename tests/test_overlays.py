"""Dialogs on top of the page, a sign-in that does not stick, and an app that rate-limits the test."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from test_ai_router import add_model, make

from leanqa.core import LeanQA
from leanqa.engine import overlays
from leanqa.scenarios.model import Scenario

INSTALL = """<div id="m" style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:1000">
<div style="background:#fff;margin:20vh auto;width:320px;padding:20px" >
<p>For a better experience, add the app to your home screen</p>
<button onclick="fetch('/installed')">Install</button>
<button onclick="document.getElementById('m').remove()">Later</button></div></div>"""
ODD = """<div role="dialog" aria-modal="true" style="position:fixed;top:20%;left:20%;width:60%;background:#fff;z-index:50">
<p>Lorem ipsum dolor sit amet, consectetur adipiscing elit.</p><button>Proceed</button></div>"""


def page(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1>{body}</main></body></html>"


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, project_id: str, *scenarios: str) -> dict:
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(s) for s in scenarios],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def serve(routes) -> Iterator[tuple[str, dict[str, int]]]:
    hits: dict[str, int] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            hits[path] = hits.get(path, 0) + 1
            status, body, headers = routes(path, hits[path])
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            self.do_GET()

        def log_message(self, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", hits
    httpd.shutdown()


EXPLORE = "name: Explore\nsteps:\n  - crawl: {max_pages: 6, audits: [], use_routes: false}\n"


# --- recognising dialogs from their words ----------------------------------------------------------------------
def test_classify_and_pick_a_harmless_button():
    install = {"text": "Add the app to your home screen", "inputs": 0,
               "buttons": [{"text": "Install"}, {"text": "Later"}]}
    assert overlays.classify(install) == "install"
    assert overlays.dismiss_button(install, "install") == 1  # never the install button itself

    cookies = {"text": "We use cookies to improve the site", "inputs": 0,
               "buttons": [{"text": "Settings"}, {"text": "Accept all"}]}
    assert overlays.classify(cookies) == "cookies"
    assert overlays.dismiss_button(cookies, "cookies") == 1

    closer = {"text": "Install our app", "inputs": 0, "buttons": [{"text": "", "aria": "", "cls": "modal-close"}]}
    assert overlays.dismiss_button(closer, "install") == 0

    assert overlays.classify({"text": "Are you sure you want to delete this item?", "inputs": 0, "buttons": []}) == "confirm"
    assert overlays.classify({"text": "Enter the 6 digits", "inputs": 6, "buttons": []}) == "signin"
    assert overlays.classify({"text": "Lorem ipsum", "inputs": 0, "buttons": [{"text": "Proceed"}]}) == "unknown"


async def test_unknown_dialog_is_asked_to_the_cheapest_model(settings, db):
    calls: list[str] = []
    add_model(db, "cheap", 0.1)
    router = make(settings, db, {"cheap": '{"kind": "promo", "purpose": "spring sale", "dismiss": 1}'}, calls)
    ctx = SimpleNamespace(ai=router, settings=router.settings, overlays={}, run_id="r", project={"id": "p"})
    decision = {"kind": "unknown", "purpose": "", "dismiss": None, "seen": 0, "source": "local"}
    odd = {"text": "Lorem ipsum", "inputs": 0, "buttons": [{"text": "Buy now"}, {"text": "Hmm"}]}
    await overlays._ask_model(None, ctx, odd, decision)  # type: ignore[arg-type]
    assert decision == {"kind": "promo", "purpose": "spring sale", "dismiss": 1, "seen": 0, "source": "model"}
    assert calls == ["cheap"]


# --- in a real browser ------------------------------------------------------------------------------------------
async def test_install_prompt_is_named_closed_and_reported_once(core):
    def routes(path: str, _n: int):
        if path == "/":
            return 200, page("Home", '<a href="/b">B</a>' + INSTALL), {}
        if path == "/b":
            return 200, page("B", '<a href="/">Home</a>' + INSTALL), {}
        return 200, "{}", {}

    for url, hits in serve(routes):
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"], EXPLORE)
        installed = hits.get("/installed", 0)
    found = [i for i in detail["issues"] if i["kind"] == "overlay"]
    assert len(found) == 1 and "install" in found[0]["title"], [i["title"] for i in detail["issues"]]
    assert installed == 0  # the install button is never pressed
    logs = [e["message"] for e in _events(core, detail["id"]) if e.get("type") == "log"]
    assert any("closed the dialog" in m and "by clicking «Later»" in m for m in logs), logs
    assert not detail["summary"]["notices"]


async def test_dialog_it_cannot_understand_is_reported_as_needing_a_model(core):
    def routes(path: str, _n: int):
        return 200, page("Odd", ODD), {}

    for url, _hits in serve(routes):
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"], EXPLORE)
    notices = detail["summary"]["notices"]
    assert [n["code"] for n in notices] == ["overlay-unknown"], notices
    assert notices[0]["needs_model"] == "text" and "Lorem ipsum" in notices[0]["detail"]
    assert detail["summary"]["needs_model"] == ["text"]


# --- a sign-in that does not stick --------------------------------------------------------------------------------
LOGIN = page("Sign in", """<form action="/done" method="post"><label for="u">Email</label><input id="u" type="email">
<label for="p">Password</label><input id="p" type="password"><button type="submit">Log in</button></form>""")


async def test_sign_in_that_does_not_stick_is_said_once_and_not_retried(core):
    def routes(path: str, _n: int):
        if path == "/login":
            return 200, LOGIN, {}
        if path == "/done":  # accepts anything, but never sets a session
            return 200, page("Welcome", "<p>ok</p>"), {}
        return 302, "", {"Location": "/login"}  # every other page needs a session

    for url, hits in serve(routes):
        project = await core.create_project(base_url=url + "/app", settings={
            "signin": {"identifier": "a@b.test", "password": "secret"}})
        detail = await run(core, project["id"], EXPLORE, EXPLORE.replace("Explore", "Again"))
        submitted = hits.get("/done", 0)
    codes = [n["code"] for n in detail["summary"]["notices"]]
    assert "signin-not-kept" in codes, codes
    assert submitted == 1  # tried once, then said so instead of looping
    assert detail["summary"]["signed_in"] is False
    logs = [e.get("message", "") for e in _events(core, detail["id"])]
    assert not any(m.startswith("signed in (") for m in logs)


# --- rate limiting -------------------------------------------------------------------------------------------------
async def test_too_many_requests_slows_down_instead_of_reporting_issues(core):
    def routes(path: str, n: int):
        links = '<a href="/a">a</a> <a href="/b">b</a>'
        if path == "/a" and n == 1:
            return 429, "slow down", {"Retry-After": "1"}
        return 200, page(path, links), {}

    for url, hits in serve(routes):
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"], EXPLORE)
        opened = hits.get("/a", 0)
    assert not [i for i in detail["issues"] if "429" in i["title"]], [i["title"] for i in detail["issues"]]
    assert [n["code"] for n in detail["summary"]["notices"]] == ["throttled"]
    assert opened >= 2  # opened again after waiting


def _events(core: LeanQA, run_id: str) -> list[dict]:
    import json

    return [json.loads(row["data"]) for row in core.db.query("SELECT data FROM events WHERE run_id = ?", [run_id])]


def test_dismiss_prefers_the_x_over_a_sentence_with_a_dismiss_word():
    from leanqa.engine.overlays import dismiss_button

    overlay = {"buttons": [
        {"text": "I am too stressed right now, I will quit later when things calm down", "aria": "", "cls": "w-full p-4"},
        {"text": "", "aria": "", "cls": "p-2 rounded-full", "icon": True},
        {"text": "Later", "aria": "", "cls": "px-3"},
    ]}
    assert dismiss_button(overlay, "info") == 1
    overlay["buttons"].pop(1)
    assert dismiss_button(overlay, "info") == 1  # the short «Later», never the sentence
