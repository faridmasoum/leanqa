"""Apps whose pages are behind sign-in: one sign-in per run, and an honest report of what was not tested."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

PROTECTED = ["/app/a", "/app/b", "/app/c", "/app/d"]

# Every protected page bounces to /login unless localStorage holds a token (like a token-based SPA).
GUARD = ("<script>if (!localStorage.getItem('token')) location.replace('/login');"
         "fetch('/api/me', {headers: {Authorization: 'Bearer ' + (localStorage.getItem('token') || '')}});</script>")
LINKS = "".join(f'<a href="{p}">{p}</a> ' for p in PROTECTED)
LOGIN = """<html><head><title>Sign in</title></head><body><main><h1>Sign in</h1>
<form onsubmit="event.preventDefault(); fetch('/api/login', {method: 'POST'}).then(() => {
  localStorage.setItem('token', 'secret'); location.href = '/app/a'; });">
<label for="phone">Phone</label><input id="phone" name="phone" type="tel">
<button id="go" type="submit" disabled>Send</button></form>
<script>document.getElementById('phone').addEventListener('input', (e) => {
  document.getElementById('go').disabled = e.target.value.length < 10; });</script>
</main></body></html>"""


def site() -> Iterator[tuple[str, dict[str, int]]]:
    hits = {"login": 0}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: str, content_type: str = "text/html") -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            if path == "/":
                self._send(200, f"<html><head><title>Home</title></head><body><main><h1>Home</h1>{LINKS}"
                                f"<a href='/login'>Sign in</a></main></body></html>")
            elif path == "/login":
                self._send(200, LOGIN)
            elif path in PROTECTED:
                self._send(200, f"<html><head><title>{path}</title>{GUARD}</head><body><main><h1>Page {path}</h1>"
                                f"{LINKS}</main></body></html>")
            elif path == "/api/me":
                auth = self.headers.get("Authorization", "")
                self._send(200 if auth.endswith("secret") else 401, "{}", "application/json")
            else:
                self._send(404, "<h1>Not found</h1>")

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/api/login":
                hits["login"] += 1
            self._send(200, "{}", "application/json")

        def log_message(self, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", hits
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


EXPLORE = "name: Explore\nsteps:\n  - crawl: {max_pages: 10, audits: []}\n"
SIGNIN = """
- goto: /login
- fill: {target: {label: Phone}, value: "9120000000"}
- click: {role: button, name: Send}
- wait_for: {text: "Page /app/a"}
"""


async def run(core: LeanQA, project_id: str, *scenarios: str) -> dict:
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(s) for s in scenarios],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


async def test_pages_behind_sign_in_are_reported_as_not_tested(core):
    for url, _hits in site():
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"], EXPLORE,
                           "name: Forms\nsteps:\n  - fuzz_forms\n")
    issues = detail["issues"]
    gap = [i for i in issues if i["kind"] == "coverage"]
    assert len(gap) == 1 and "behind sign-in" in gap[0]["title"], [i["title"] for i in issues]
    assert detail["summary"]["pages_behind_signin"] >= 3
    refused = [i for i in issues if "401" in i["title"] or "refused without signing in" in i["title"]]
    assert len(refused) <= 1
    forms = next(r for r in detail["results"] if r["name"] == "Forms")
    assert forms["status"] == "passed", forms["error"]  # a disabled submit button is not a failure


async def test_sign_in_runs_once_and_every_scenario_is_signed_in(core):
    for url, hits in site():
        project = await core.create_project(base_url=url, settings={"signin_steps": SIGNIN})
        detail = await run(core, project["id"], EXPLORE,
                           "name: Page B\nsteps:\n  - goto: /app/b\n  - expect_text: Page /app/b\n",
                           "name: Page C\nsteps:\n  - goto: /app/c\n  - expect_text: Page /app/c\n")
        logins = hits["login"]
    assert detail["status"] != "interrupted", detail["error"]
    assert logins == 1
    assert all(r["status"] == "passed" for r in detail["results"]), [(r["name"], r["error"]) for r in detail["results"]]
    assert detail["summary"]["signed_in"] is True
    assert not any(i["kind"] == "coverage" for i in detail["issues"])


async def test_failed_sign_in_stops_the_run_with_the_step(core):
    bad = "- goto: /login\n- click: {role: button, name: Does not exist}\n"
    for url, _hits in site():
        project = await core.create_project(base_url=url, settings={"signin_steps": bad})
        detail = await run(core, project["id"], EXPLORE)
    assert detail["status"] == "interrupted"
    assert "signing in failed at step 2" in detail["error"]
