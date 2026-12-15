"""Round-3 fixes in the checks: the sign-in page is audited once, controls that are fine are not reported, and a
link escaped twice is reported without being requested."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.engine.safety import double_escaped, param_name, unsafe_url
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round3" / "server.py"


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round3_checks", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", module
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None) -> dict:
    project = await core.create_project(base_url=base)
    if settings:
        core.update_project(project["id"], {"settings": settings})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


@pytest.mark.parametrize("url", [
    "http://x/wp-admin/admin-post.php?action=chatomatic_export_leads&amp;_wpnonce=abc",
    "http://x/export?a=1&amp;amp;token=x", "http://x/dl?file=1&download_token=z", "http://x/a?b=1&amp;_nonce=2",
])
def test_amp_prefixed_and_token_parameters_are_never_requested(url):
    assert unsafe_url(url).startswith("it carries a one-time token")


def test_double_escape_helpers():
    assert param_name("amp;amp;_wpnonce") == "_wpnonce"
    assert double_escaped("/export?a=1&amp;token=x") and not double_escaped("/export?a=1&token=x")


async def test_the_signin_page_is_audited_once(core, site):
    base, _ = site
    detail = await run(core, base, "name: Admin pages signed out\nsteps:\n  - crawl: {start: [/admin/a, /admin/b, "
                                    "/admin/c], max_pages: 10, depth: 0, use_routes: false, interact: false}\n")
    signin_issues = [i for i in detail["issues"] if "wp-login.php" in (i["url"] or "")]
    per_kind: dict[str, set[str]] = {}
    for issue in signin_issues:
        per_kind.setdefault(issue["details"].get("rule") or issue["title"], set()).add(issue["url"])
    assert signin_issues and all(len(urls) == 1 for urls in per_kind.values()), per_kind
    untested = {item["path"]: item["reason"] for item in detail["summary"]["untested"]["items"]}
    assert all(untested.get(p, "").startswith("needs_signin") for p in ("/admin/a", "/admin/b", "/admin/c")), untested


async def test_fine_controls_are_not_reported(core, site):
    base, _ = site
    detail = await run(core, base, "name: Appearance\nsteps:\n  - goto: /appearance\n  - crawl: {max_pages: 1, "
                                    "depth: 0, use_routes: false, interact: true}\n", {"auto_audit": False})
    titles = [i["title"] for i in detail["issues"] if i["kind"] == "interaction"]
    assert detail["summary"]["actions"].get("clicked", 0) >= 3, detail["summary"]["actions"]
    assert not any("never becomes usable" in t for t in titles), titles
    assert not any("Monthly" in t for t in titles), titles
    assert not any("credits" in t or "Hidden helper" in t for t in titles), titles
    assert not any("something covers it" in t for t in titles), titles


async def test_a_link_escaped_twice_is_reported_and_not_requested(core, site):
    base, module = site
    module.STATE["requests"].clear()
    detail = await run(core, base, "name: Leads\nsteps:\n  - goto: /as?role=admin\n  - goto: /leads\n"
                                    "  - audit: links\n", {"auto_audit": False})
    escaped = [i for i in detail["issues"] if i["title"].startswith("Link address is HTML-escaped twice")]
    assert len(escaped) == 1 and escaped[0]["severity"] == "medium"
    assert "amp;_wpnonce" in escaped[0]["description"]
    assert not any(r.startswith("/export") for r in module.STATE["requests"]), module.STATE["requests"]


async def test_a_save_button_that_waits_for_a_change_is_recognised(site):
    from playwright.async_api import async_playwright

    from leanqa.engine import js
    from leanqa.engine.unlock import opens_when_changed

    base, _ = site
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.add_init_script(js.HELPERS)
        await page.goto(base + "/appearance")
        assert await opens_when_changed(page, {"selector": "#save"}) is True
        assert await page.input_value("#colour") == "#336699"  # put back
        assert await opens_when_changed(page, {"selector": "#stuck"}) is False
        await browser.close()
