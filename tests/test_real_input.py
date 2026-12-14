"""Real input, opening pages by their link, scoped runs, API checks, project settings, user actions, startup."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from leanqa import project_settings
from leanqa.core import LeanQA
from leanqa.mcp.server import build_mcp, run_report
from leanqa.scenarios.model import Scenario

HITS: list[str] = []

SPA = """<!doctype html><html lang="en"><head><title>Shop</title><meta name="description" content="d">
<meta name="viewport" content="width=device-width"></head><body><main><h1>Shop</h1>
<nav><a href="/" data-spa>Home</a> <a href="/deals" data-spa>Deals</a> <a href="/about">About</a></nav>
<div id="view">Welcome</div>
<div style="height:2600px">tall</div>
<script>
let moved = false;
addEventListener('mousemove', (e) => { if (!moved && e.isTrusted) { moved = true; fetch('/beacon?move'); } });
let wheeled = false;
addEventListener('wheel', (e) => { if (!wheeled && e.isTrusted) { wheeled = true; fetch('/beacon?wheel'); } });
function render() {
  document.getElementById('view').textContent = location.pathname === '/deals' ? 'Deals of the day' : 'Welcome';
  if (location.pathname === '/deals') fetch('/api/me').then((r) => r.json());
}
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[data-spa]');
  if (!a) return;
  e.preventDefault();
  history.pushState({}, '', a.getAttribute('href'));
  render();
});
render();
</script></main></body></html>"""

ABOUT = """<!doctype html><html lang="en"><head><title>About</title><meta name="description" content="d">
<meta name="viewport" content="width=device-width"></head><body><main><h1>About</h1>
<a href="/team">Team</a></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        pass

    def send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        HITS.append(self.path)
        if self.headers.get("Sec-Fetch-Mode") == "navigate":
            HITS.append(f"NAV {path}")  # a page load in the browser, not a link probe or an API call
        if path == "/":
            self.send(200, SPA)
        elif path in ("/about", "/team"):
            self.send(200, ABOUT.replace("<h1>About</h1>", f"<h1>{path[1:].title()}</h1>"))
        elif path == "/beacon":
            self.send(204, "")
        elif path == "/api/me":
            self.send(200, json.dumps({"email": "demo@example.com", "password_hash": "$2y$10$abcdefghijkl"}),
                      "application/json")
        else:  # a client-side route opened by its address: the server does not know it
            self.send(404, "<!doctype html><title>Not found</title><h1>Not found</h1>")


@pytest.fixture(scope="module")
def spa_url() -> str:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, project_id: str, **kwargs):
    started = await core.start_run(project_id, **kwargs)
    await core.wait_run(started["id"], timeout=240)
    return core.run_detail(started["id"])


CRAWL = [Scenario.from_yaml("name: Explore\nsteps:\n  - crawl: {max_pages: 6, depth: 2, interact: false}\n")]


async def test_pages_are_opened_by_clicking_their_link(core, spa_url):
    HITS.clear()
    project = await core.create_project(base_url=spa_url)
    detail = await run(core, project["id"], scenarios=CRAWL)
    pages = {p["url"].replace(spa_url, ""): p for p in detail["summary"]["coverage"]["pages"]}
    assert "/deals" in pages, pages.keys()
    assert pages["/deals"]["opened"] == "click (client-side)"
    assert "NAV /deals" not in HITS  # never loaded from the server: the app's router handled the click
    # the server's 404 for the address itself is reported as what it is: a reload or shared link fails
    deep = [i for i in detail["issues"] if i["kind"] == "link" and "/deals" in i["title"]]
    assert deep and deep[0]["title"].startswith("Page only works inside the app"), [i["title"] for i in deep]
    assert any(h.startswith("/beacon?move") for h in HITS)  # the mouse really moved
    assert any(h.startswith("/beacon?wheel") for h in HITS)  # and the page was scrolled with the wheel
    # load timings cannot be measured on a client-side route change: said, not silently skipped
    assert "perf" in pages["/deals"]["skipped"]


async def test_real_input_and_link_clicks_can_be_turned_off(core, spa_url):
    HITS.clear()
    project = await core.create_project(base_url=spa_url)
    core.update_project(project["id"], {"settings": {"real_input": False, "click_links": False}})
    detail = await run(core, project["id"], scenarios=CRAWL)
    opened = {p["url"].replace(spa_url, ""): p["opened"] for p in detail["summary"]["coverage"]["pages"]}
    assert all(how in ("address", "") for how in opened.values()), opened
    assert "NAV /deals" in HITS  # opened by its address, as before
    assert not any(h.startswith("/beacon?wheel") for h in HITS)


async def test_start_page_is_loaded_twice_not_three_times(core, spa_url):
    HITS.clear()
    project = await core.create_project(base_url=spa_url)
    scenario = Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n  - expect_text: Welcome\n")
    await run(core, project["id"], scenarios=[scenario])
    assert HITS.count("NAV /") == 2, HITS  # pre-flight (the sign-in check reuses it), then the scenario


async def test_scoped_run_opens_only_the_requested_pages(core, spa_url):
    HITS.clear()
    project = await core.create_project(base_url=spa_url)
    detail = await run(core, project["id"], options={"scope": {"paths": ["/about"], "checks": ["a11y", "seo"]}})
    visited = detail["summary"]["visited"]
    assert visited == ["/about"], visited
    assert "NAV /team" not in HITS
    page = detail["summary"]["coverage"]["pages"][0]
    assert set(page["done"]) >= {"a11y@desktop", "seo"} and "layout@desktop" not in page["done"]
    report = run_report(core, detail["id"], "http://panel")
    assert "SCOPE: only /about; checks: a11y, seo." in report
    assert "SCOPE COMPLETE" in report


async def test_api_answers_are_checked_for_secrets(core, spa_url):
    project = await core.create_project(base_url=spa_url)
    detail = await run(core, project["id"], scenarios=CRAWL)
    titles = [f"{i['severity']}|{i['title']}" for i in detail["issues"]]
    assert any(t.startswith("high|API answer contains secrets") for t in titles), titles
    called = [c["endpoint"] for c in detail["summary"]["api"]["called"]]
    assert any(c.startswith("GET ") and c.endswith("/api/me") for c in called)


def test_project_settings_are_validated():
    assert project_settings.clean({"real_input": "off", "ai_mode": "full", "max_clicks": "12"}) == \
        {"real_input": False, "ai_mode": "full", "max_clicks": 12}
    with pytest.raises(ValueError, match="unknown project setting"):
        project_settings.clean({"no_such_key": 1})
    with pytest.raises(ValueError, match="one of"):
        project_settings.clean({"ai_mode": "always"})
    with pytest.raises(ValueError, match="unknown audits"):
        project_settings.clean({"audits": ["a11y", "speed"]})


async def test_settings_are_per_project_and_agents_need_consent_for_risky_ones(core, spa_url, settings):
    first = await core.create_project(base_url=spa_url)
    second = await core.create_project(base_url="http://127.0.0.1:9")
    mcp = build_mcp(core)

    async def call(name: str, **args) -> str:
        return (await mcp.call_tool(name, args)).content[0].text

    assert "Saved for this project: click_links=false" in await call(
        "update_project_settings", project_id=first["id"], changes={"click_links": False})
    refused = await call("update_project_settings", project_id=first["id"], changes={"allow_destructive": True})
    assert "Not changed" in refused and "user_confirmed=true" in refused
    assert "Saved" in await call("update_project_settings", project_id=first["id"],
                                 changes={"allow_destructive": True}, user_confirmed=True)
    shown = await call("get_settings", project_id=first["id"])
    assert "click_links = false [project]" in shown and "allow_destructive = true [project]" in shown
    other = await call("get_settings", project_id=second["id"])
    assert "click_links = true [global]" in other  # the other project keeps the global value
    applied = project_settings.apply_overrides(settings, core.project(first["id"])["settings"])
    assert applied.click_links is False and settings.click_links is True


async def test_what_a_person_does_is_told_to_the_agent(core, spa_url):
    project = await core.create_project(base_url=spa_url)
    slow = Scenario.from_yaml("name: Slow\nsteps:\n  - goto: /\n  - wait: 4000\n  - wait: 4000\n")
    started = await core.start_run(project["id"], scenarios=[slow], options={"agent": True})
    run_id = started["id"]
    for _ in range(100):
        if run_id in core.contexts and core.run(run_id)["status"] == "running":
            break
        await __import__("asyncio").sleep(0.1)
    core.pause_run(run_id, by="user:bar")
    assert [a["kind"] for a in core.untold_user_actions(run_id)] == ["paused"]
    report = run_report(core, run_id, "http://panel")
    assert "USER ACTIONS" in report and "NEW a person, with the test bar in the page paused the run" in report
    assert core.untold_user_actions(run_id) == []  # told once
    core.resume_run(run_id, by="user:panel")
    core.cancel_run(run_id, by="user:panel")
    await core.wait_run(run_id, timeout=60)
    kinds = [a["kind"] for a in core.user_actions(run_id)]
    assert kinds == ["paused", "resumed", "cancelled"], kinds
    final = run_report(core, run_id, "http://panel")
    assert "NEW a person, in the LeanQA panel stopped (cancelled) the run" in final
    assert "results cover only what ran before" in final


async def test_without_a_model_the_agent_decides_instead_of_nobody(settings, db):
    from leanqa.ai.router import AiRouter
    from leanqa.engine import auth
    from leanqa.engine.context import RunContext

    settings = settings.model_copy(update={"ai_mode": "minimal"})
    router = AiRouter(settings, db)
    asked: list[str] = []

    async def agent(purpose: str, question: str) -> str:
        asked.append(purpose)
        return '{"login": true}'

    router.agent_askers["r1"] = agent
    ctx = RunContext(run_id="r1", project={"id": "p1", "settings": {}}, settings=settings, db=db,
                     emit=lambda _e: None, ask_permission=None, ai=router)  # type: ignore[arg-type]
    screen = await auth._ask_model(ctx, {"fields": [{"kind": "identifier", "type": "tel", "label": "Phone"}]},
                                   "http://x/start", False)
    assert asked == ["detect_signin"] and screen is not None
