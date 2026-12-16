"""Disabled buttons that wait for their box, and signing in with the details written in the project's code."""

from __future__ import annotations

from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "otp_app"


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def test_completes_locked_missions_and_the_page_button(core, demo_url):
    import server as demo

    demo.STATE["missions"].clear()
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Missions\nsteps:\n  - goto: /missions\n"
        "  - crawl: {max_pages: 2, depth: 1, interact: true, use_routes: false, audits: []}\n"
    )
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=300)
    detail = core.run_detail(started["id"])
    titles = [i["title"] for i in detail["issues"]]
    logs = [r["data"][:200] for r in core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]])
            if '"log"' in r["data"]]

    assert demo.STATE["missions"] == {"read", "check", "list"}, (demo.STATE["missions"], titles, "\n".join(logs))
    assert detail["summary"]["actions"].get("gates_opened", 0) >= 3, detail["summary"]["actions"]
    assert not any("never becomes usable" in t for t in titles), titles
    assert not any("A dialog cannot be closed" in t for t in titles), titles
    assert not any("A dialog covers the page" in t for t in titles), titles  # the floating tab bar
    pages = (core.project(project["id"]).get("analysis") or {}).get("sitemap") or []
    assert any("/missions/next" in str(p) for p in pages), pages


async def test_signs_in_with_the_account_and_code_from_the_code(core, demo_url):
    import server as demo

    demo.STATE["otp_ok"] = demo.STATE["otp_wrong"] = 0
    project = await core.create_project(path=str(FIXTURE), base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Home\nsteps:\n  - goto: /otp-home\n  - expect_text: Welcome home\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    run = await core.wait_run(started["id"], timeout=180)
    detail = core.run_detail(started["id"])
    assert demo.STATE["otp_ok"] >= 1, detail["results"]
    assert demo.STATE["otp_wrong"] == 0
    assert run["summary"]["scenarios"]["passed"] == 1, detail["results"]


async def test_a_signin_flow_step_is_not_a_lost_session(core, demo_url):
    """/otp-invite always goes back to sign-in (it needs the previous step); the session itself is fine."""
    project = await core.create_project(path=str(FIXTURE), base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Crawl\nsteps:\n  - goto: /otp-home\n"
        "  - crawl: {max_pages: 40, depth: 1, interact: false, use_routes: false, audits: []}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    rows = core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]])
    text = "\n".join(r["data"] for r in rows)
    assert "signin-not-kept" not in text and "did not stick" not in text, text[-3000:]
    assert "step of the sign-in flow" in text, text[-3000:]
    pages = (core.project(project["id"]).get("analysis") or {}).get("sitemap") or []
    assert any("/otp-profile" in str(p) for p in pages), pages


async def test_fills_the_field_a_page_button_waits_for(core, demo_url):
    import server as demo

    demo.STATE["nickname"] = ""
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Setup\nsteps:\n  - goto: /setup\n"
        "  - crawl: {max_pages: 2, depth: 1, interact: true, use_routes: false, audits: []}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    titles = [i["title"] for i in core.run_detail(started["id"])["issues"]]
    assert demo.STATE["nickname"], titles  # typed a nickname, then pressed «Start the journey»
    assert not any("never becomes usable" in t for t in titles), titles


async def test_a_rate_limited_signin_is_retried_with_the_same_details(core, demo_url):
    import server as demo

    demo.STATE.update(otp_ok=0, otp_wrong=0, otp_throttle=1, otp_throttled=0)
    project = await core.create_project(path=str(FIXTURE), base_url=demo_url)
    scenario = Scenario.from_yaml("name: Home\nsteps:\n  - goto: /otp-home\n  - expect_text: Welcome home\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    run = await core.wait_run(started["id"], timeout=180)
    detail = core.run_detail(started["id"])
    assert demo.STATE["otp_throttled"] == 1
    assert demo.STATE["otp_ok"] >= 1 and demo.STATE["otp_wrong"] == 0, detail["results"]
    assert run["summary"]["scenarios"]["passed"] == 1, detail["results"]


async def test_a_redirect_to_a_dead_address_names_the_redirect(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Links\nsteps:\n  - goto: /redirects\n"
        "  - crawl: {max_pages: 40, depth: 1, interact: false, use_routes: false, audits: []}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    titles = [i["title"] for i in core.run_detail(started["id"])["issues"]]
    assert any("A redirect leads to an address that does not answer" in t and "/old-app" in t for t in titles), titles
    assert not any(t.startswith("Server not reachable") for t in titles), titles


async def test_a_daily_signin_limit_stops_at_once(core, demo_url):
    import server as demo

    demo.STATE.update(otp_ok=0, otp_wrong=0, otp_daily=True, otp_throttled=0)
    try:
        project = await core.create_project(path=str(FIXTURE), base_url=demo_url)
        scenario = Scenario.from_yaml("name: Home\nsteps:\n  - goto: /otp-home\n")
        started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
        await core.wait_run(started["id"], timeout=180)
    finally:
        demo.STATE["otp_daily"] = False
    rows = core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]])
    text = "\n".join(r["data"] for r in rows)
    assert demo.STATE["otp_throttled"] == 1, text[-2000:]  # asked once; no retries, no other account
    assert "signin-throttled" in text and "about 22 hours" in text, text[-2000:]


async def test_no_visual_baseline_while_a_dialog_covers_the_page(core, demo_url, settings):
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Look\nsteps:\n  - goto: /covered\n  - audit: visual\n  - goto: /about\n  - audit: visual\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    baselines = list((settings.home / "baselines" / project["id"]).glob("*.png"))
    assert len(baselines) == 1, baselines  # /about only: the covered page is not a fair baseline


async def test_copying_counts_as_an_effect_and_a_dead_button_does_not(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Share\nsteps:\n  - goto: /share\n"
        "  - crawl: {max_pages: 1, depth: 0, interact: true, use_routes: false, audits: []}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    titles = [i["title"] for i in core.run_detail(started["id"])["issues"]]
    assert any("«Telegram» (button) does nothing" in t for t in titles), titles
    assert not any("Copy invite" in t for t in titles), titles
    assert not any("Friends" in t for t in titles), titles  # the current item of its menu


async def test_debug_controls_left_in_the_page_are_reported(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Dev\nsteps:\n  - goto: /partner-login\n  - audit: security\n  - goto: /about\n  - audit: security\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    issues = [i for i in core.run_detail(started["id"])["issues"] if "debug control" in i["title"]]
    assert len(issues) == 1 and "/partner-login" in issues[0]["url"], issues


async def test_field_rules_are_not_judged_on_a_form_that_sends_nothing(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml("name: Draft\nsteps:\n  - goto: /draft\n"
        "  - crawl: {max_pages: 1, depth: 0, interact: false, use_routes: false, audits: []}\n"
        "  - fuzz_forms: {max_forms: 1}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=180)
    titles = [i["title"] for i in core.run_detail(started["id"])["issues"]]
    rows = core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]])
    assert not any("without saying why" in t for t in titles), titles
    assert any("valid values were not sent either" in r["data"] for r in rows), [r["data"][:200] for r in rows if "log" in r["data"]]


async def test_waits_for_a_box_that_plays_to_the_end(core, demo_url):
    import server as demo

    demo.STATE["missions"].discard("audio")
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Lesson\nsteps:\n  - goto: /lesson\n"
        "  - crawl: {max_pages: 1, depth: 0, interact: true, use_routes: false, audits: []}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=300)
    titles = [i["title"] for i in core.run_detail(started["id"])["issues"]]
    assert "audio" in demo.STATE["missions"], titles
    assert not any("never becomes usable" in t for t in titles), titles
    rows = core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]])
    assert any("waits for something playing" in r["data"] for r in rows)
