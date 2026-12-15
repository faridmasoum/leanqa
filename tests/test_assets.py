"""Pages whose scripts come from a second local server (Vite next to Laravel), blank pages and issue noise."""

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_runtime import laravel_project

from leanqa.analyzer import analyze_project
from leanqa.analyzer.runtime import asset_refs
from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(pages: dict[str, tuple[str, str]]) -> Iterator[str]:
    """A tiny site: path -> (content type, body)."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            content_type, body = pages.get(self.path.split("?")[0], ("text/html", "<h1>Not found</h1>"))
            data = body.encode()
            self.send_response(200 if self.path.split("?")[0] in pages else 404)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, project_id: str, scenario: str) -> dict:
    started = await core.start_run(project_id, scenarios=[Scenario.from_yaml(scenario)],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def test_asset_refs_finds_scripts_on_another_local_server():
    html = """<html><head>
    <script type="module" src="http://127.0.0.1:5173/@vite/client"></script>
    <link rel="stylesheet" href="http://127.0.0.1:5173/resources/css/app.css">
    <script src="https://cdn.example.com/lib.js"></script>
    <script src="/build/app.js"></script>
    <script src="http://localhost:8081/js/own.js"></script>
    </head><body><div id="app"></div></body></html>"""
    assert asset_refs(html, "http://localhost:8081/") == [
        "http://127.0.0.1:5173/@vite/client", "http://127.0.0.1:5173/resources/css/app.css"]


def test_laravel_analysis_keeps_the_command_that_starts_vite(tmp_path):
    runtime = analyze_project(laravel_project(tmp_path), with_outline=False)["runtime"]
    vite = next(s for s in runtime["asset_servers"] if s["port"] == 5173)
    assert vite["command"] == "npm run dev"


async def test_run_stops_when_the_asset_server_is_down(core):
    dead = f"http://127.0.0.1:{free_port()}"
    page = f'<html><head><script type="module" src="{dead}/@vite/client"></script></head><body><div id="app"></div></body></html>'
    for url in serve({"/": ("text/html", page)}):
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"], "name: Explore\nsteps:\n  - crawl: {max_pages: 3}\n")
    assert detail["status"] == "interrupted"
    assert dead in detail["error"] and "npm run dev" in detail["error"]
    assert detail["issues"] == []


async def test_browser_preflight_catches_scripts_added_at_runtime(core):
    dead = f"http://127.0.0.1:{free_port()}"
    page = ("<html><head><script>const s = document.createElement('script'); "
            f"s.src = '{dead}/main.js'; document.head.appendChild(s);</script></head><body></body></html>")
    for url in serve({"/": ("text/html", page)}):
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"], "name: Explore\nsteps:\n  - crawl: {max_pages: 3}\n")
    assert detail["status"] == "interrupted"
    assert "does not render" in detail["error"] and dead in detail["error"]


async def test_template_findings_are_reported_once_and_non_html_is_not_audited(core):
    body = "<html><head><title>{t}</title></head><body><p>{t} text</p>{links}</body></html>"
    links = '<a href="/a">a</a> <a href="/b">b</a> <a href="/manifest.json">m</a>'
    pages = {
        "/": ("text/html", body.format(t="Home", links=links)),
        "/a": ("text/html", body.format(t="A", links=links)),
        "/b": ("text/html", body.format(t="B", links=links)),
        "/manifest.json": ("application/json", '{"name": "x"}'),
    }
    for url in serve(pages):
        project = await core.create_project(base_url=url)
        detail = await run(core, project["id"],
                           "name: Explore\nsteps:\n  - crawl: {max_pages: 6, audits: [a11y, seo]}\n")
    issues = detail["issues"]
    assert not any("manifest.json" in i["url"] for i in issues)
    heading = [i for i in issues if "level-one heading" in i["title"] or "main heading" in i["title"]]
    assert len(heading) == 1, [i["title"] for i in heading]
    assert len(heading[0]["details"]["pages"]) == 3
    assert len([i for i in issues if "No viewport meta tag" in i["title"]]) <= 1


async def test_command_for_the_asset_server_is_found_when_the_stored_analysis_is_old(core, tmp_path):
    dead_port = free_port()
    root = laravel_project(tmp_path)
    page = (f'<html><head><script type="module" src="http://127.0.0.1:{dead_port}/@vite/client"></script></head>'
            '<body><div id="app"></div></body></html>')
    for url in serve({"/": ("text/html", page)}):
        project = await core.create_project(base_url=url, path=str(root))
        analysis = project["analysis"]
        for server in analysis["runtime"]["asset_servers"]:
            server.pop("command", None)  # as written by an older version
        core.db.update("projects", project["id"], {"analysis": analysis})
        started = await core.start_run(project["id"], scenarios=[
            Scenario.from_yaml("name: Explore\nsteps:\n  - crawl: {max_pages: 2}\n")])
        events = core.hub.subscribe()
        asked = ""
        while True:
            event = await events.get()
            if event["type"] == "permission.request" and event["run_id"] == started["id"]:
                asked = event["permission"]["detail"]
                core.answer_permission(event["permission"]["id"], allow=False)
                break
            if event["type"] == "run.status" and event["run_id"] == started["id"] and event["status"] == "interrupted":
                break
        await core.wait_run(started["id"], timeout=60)
        detail = core.run_detail(started["id"])
    assert "npm run dev" in asked
    assert detail["status"] == "interrupted" and "permission to run `npm run dev` was denied" in detail["error"]
    stored = core.project(project["id"])["analysis"]["runtime"]["asset_servers"]
    assert any(s.get("command") == "npm run dev" for s in stored)
