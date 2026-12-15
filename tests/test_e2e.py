"""End-to-end: a real browser against the deliberately buggy demo shop. No AI is involved."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

DEMO = Path(__file__).parent / "fixtures" / "demo_site"


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, project_id: str, **kwargs):
    started = await core.start_run(project_id, **kwargs)
    await core.wait_run(started["id"], timeout=240)
    return core.run_detail(started["id"])


async def test_finds_every_planted_defect_without_ai(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    scenarios = [Scenario.from_yaml(text) for text in (
        "name: Explore\nsteps:\n  - crawl: {max_pages: 12}\n",
        "name: Phone\nviewport: mobile\nsteps:\n  - goto: /products\n",
        "name: Forms\nsteps:\n  - fuzz_forms\n",
        "name: Missing page\nsteps:\n  - not_found\n",
    )]
    detail = await run(core, project["id"], scenarios=scenarios, options={"auto_approve": True})
    assert detail["status"] == "failed"  # high and critical issues fail the run
    # /products throws an uncaught exception from the shop's own script: a scenario that opens it fails, it does
    # not pass with the exception filed apart. Crawls only report it.
    assert detail["summary"]["scenarios"] == {"total": 4, "passed": 3, "failed": 1}
    failed = [r for r in detail["results"] if r["status"] == "failed"]
    assert [r["name"] for r in failed] == ["Phone"] and "the page crashed" in failed[0]["error"]
    assert detail["summary"]["ai"]["calls"] == 0
    titles = [f"{i['severity']}|{i['kind']}|{i['title']}" for i in detail["issues"]]

    def has(severity: str, kind: str, text: str) -> bool:
        return any(t.startswith(f"{severity}|{kind}|") and text in t for t in titles)

    assert has("critical", "security", "executes injected markup (XSS)")
    assert has("high", "network", "Server error 500")
    assert has("high", "console", "undefinedFunctionCall is not defined")
    assert has("medium", "console", "Failed to initialise analytics")
    assert has("medium", "image", "Broken image: hero-missing.png")
    assert has("medium", "link", "/sale")
    assert has("high", "a11y", "Images must have alternative text")
    assert has("medium", "layout", "scrolls sideways on mobile")
    assert has("medium", "i18n", "Right-to-left text is laid out left-to-right")
    assert has("medium", "i18n", "{{ company.founded }}")
    assert has("medium", "form", "accepts an invalid email address")
    assert has("low", "form", "accepts an empty submission")
    assert has("low", "seo", "no meta description")
    # the site answers unknown addresses with a real 404 page, so that check must stay quiet
    assert not any("soft 404" in t or "blank page" in t for t in titles)
    # every finding carries evidence
    for issue in detail["issues"]:
        assert issue["screenshot"], issue["title"]
        assert (core.settings.artifacts_dir / issue["screenshot"]).stat().st_size > 1000
    # the crawl result is remembered for later planning
    assert len(core.project(project["id"])["analysis"]["sitemap"]) >= 6


async def test_project_tests_run_heal_and_fail_honestly(core, demo_url):
    project = await core.create_project(path=str(DEMO), base_url=demo_url, with_outline=False)
    imported = [s for s in core.scenarios(project["id"]) if s["source"] == "project-test"]
    assert len(imported) == 2
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    extra = [
        Scenario.from_yaml(  # the label is slightly wrong on purpose: it must be healed locally
            "name: Healed login\nsteps:\n  - goto: /login\n  - fill: {target: {label: User name}, value: demo}\n"
            "  - fill: {target: {label: Password}, value: demo123}\n  - press: Enter\n  - expect_url: /dashboard\n"
            "  - expect_text: Welcome back\n"),
        Scenario.from_yaml("name: Wrong expectation\nsteps:\n  - goto: /about\n  - expect_text: Free shipping\n"),
    ]
    detail = await run(core, project["id"], scenarios=extra)
    by_name = {r["name"]: r for r in detail["results"]}
    healed = by_name["Healed login"]
    assert healed["status"] == "passed", healed["error"]
    assert healed["steps"][1]["status"] == "healed" and "fuzzy match" in healed["steps"][1]["note"]
    failed = by_name["Wrong expectation"]
    assert failed["status"] == "failed" and "Free shipping" in failed["error"]
    assert failed["steps"][-1]["screenshot"]
    assert any(i["kind"] == "locator" and i["severity"] == "info" for i in detail["issues"])
    assert detail["summary"]["ai"]["calls"] == 0

    # second run: the heal is remembered, and the project's own imported tests pass as written
    detail = await run(core, project["id"], scenario_ids=[s["id"] for s in imported])
    assert [r["status"] for r in detail["results"]] == ["passed", "passed"], [r["error"] for r in detail["results"]]
    row = core.db.one("SELECT healed FROM heals WHERE project_id = ?", [project["id"]])
    assert row and "user" in row["healed"]


async def test_starts_the_app_only_after_permission(core, tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = f"{sys.executable} server.py {port}"
    project = await core.create_project(path=str(DEMO), base_url=f"http://127.0.0.1:{port}",
                                        start_command=command, with_outline=False)
    scenario = [Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n  - expect_text: Demo Shop\n")]
    events = core.hub.subscribe()

    # denied: nothing is started and the run explains why
    started = await core.start_run(project["id"], scenarios=scenario)
    while True:
        event = await events.get()
        if event["type"] == "permission.request":
            assert event["permission"]["kind"] == "run_command" and command in event["permission"]["detail"]
            assert core.run(started["id"])["status"] == "waiting_permission"
            core.answer_permission(event["permission"]["id"], allow=False)
            break
    detail = await core.wait_run(started["id"], timeout=30)
    assert detail["status"] == "interrupted" and "permission" in detail["error"]
    assert not await core.reachable(project["base_url"])

    # allowed and remembered: the app is started, tested, and stopped again
    started = await core.start_run(project["id"], scenarios=scenario)
    while True:
        event = await events.get()
        if event["type"] == "permission.request":
            core.answer_permission(event["permission"]["id"], allow=True, remember=True)
            break
    detail = core.run_detail((await core.wait_run(started["id"], timeout=90))["id"])
    assert detail["results"][0]["status"] == "passed", detail["error"] or detail["results"][0]["error"]
    assert not await core.reachable(project["base_url"])  # LeanQA stops what it started

    # third run: no question is asked again
    started = await core.start_run(project["id"], scenarios=scenario)
    detail = core.run_detail((await core.wait_run(started["id"], timeout=90))["id"])
    assert detail["results"][0]["status"] == "passed"
    assert len(core.db.query("SELECT id FROM permissions WHERE project_id = ?", [project["id"]])) == 2


async def test_a_start_command_that_dies_says_why(core, tmp_path):
    script = tmp_path / "dev.py"
    script.write_text(
        "import os, sys\n"
        "print('env', os.environ.get('CI'), os.environ.get('LARAVEL_BYPASS_ENV_CHECK'))\n"
        "print('\\x1b[31merror when starting dev server:\\x1b[39m')\n"
        "print('Error: boom')\n"
        "print('    at frame (x.js:1:1)')\n"
        "sys.exit(1)\n"
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    project = await core.create_project(path=str(DEMO), base_url=f"http://127.0.0.1:{port}",
                                        start_command=f"{sys.executable} {script}", with_outline=False)
    scenario = [Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")]
    events = core.hub.subscribe()
    started = await core.start_run(project["id"], scenarios=scenario)
    while True:
        event = await events.get()
        if event["type"] == "permission.request":
            core.answer_permission(event["permission"]["id"], allow=True)
            break
    detail = await core.wait_run(started["id"], timeout=30)
    assert detail["status"] == "interrupted"
    assert "exited with code 1" in detail["error"] and "Error: boom" in detail["error"], detail["error"]
    logs = "\n".join(row["data"] for row in core.db.query("SELECT data FROM events WHERE run_id = ?", [started["id"]]))
    assert "env 1 1" in logs  # CI stays set, and the Laravel plugin's CI check is bypassed
    assert "\x1b" not in detail["error"] and "\\u001b" not in logs and "\x1b" not in logs


async def test_cancel_stops_a_run(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml("name: Long\nsteps:\n  - crawl: {max_pages: 50}\n  - wait: 15000\n")])
    events = core.hub.subscribe()
    while (await events.get())["type"] != "page":
        pass
    core.cancel_run(started["id"])
    detail = await core.wait_run(started["id"], timeout=30)
    assert detail["status"] == "cancelled"


async def test_stuck_run_asks_the_agent_once_and_continues(settings, db, demo_url):
    """No model is configured and fuzzy matching is not confident: the run parks and asks the agent."""
    core = LeanQA(settings.model_copy(update={"ai_mode": "minimal"}), db)
    try:
        project = await core.create_project(base_url=demo_url)
        core.update_project(project["id"], {"settings": {"auto_audit": False}})
        scenario = Scenario.from_yaml(
            "name: Renamed button\nsteps:\n  - goto: /login\n  - fill: {target: {label: Username}, value: demo}\n"
            "  - fill: {target: {label: Password}, value: demo123}\n  - click: {role: button, name: Log in}\n"
            "  - expect_text: Welcome back\n")
        events = core.hub.subscribe()
        started = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True})
        while True:
            event = await events.get()
            if event["type"] == "question":
                question = event["question"]
                break
        assert core.run(started["id"])["status"] == "waiting_agent"
        assert "name='Log in'" in question["question"]
        line = next(row for row in question["question"].splitlines() if row.endswith("| button | Sign in"))
        core.answer_question(question["id"], json.dumps({"id": line.split(" | ")[0]}))
        detail = core.run_detail((await core.wait_run(started["id"], timeout=60))["id"])
        result = detail["results"][0]
        assert result["status"] == "passed", result["error"]
        assert result["steps"][3]["status"] == "healed"
        usage = db.query("SELECT tier, cost_usd FROM ai_usage WHERE run_id = ?", [started["id"]])
        assert usage == [{"tier": "agent", "cost_usd": 0.0}]

        # without an agent behind the run nobody is asked: the step simply fails
        db.execute("DELETE FROM heals")
        started = await core.start_run(project["id"], scenarios=[scenario])
        detail = core.run_detail((await core.wait_run(started["id"], timeout=60))["id"])
        assert detail["results"][0]["status"] == "failed"
        assert db.query("SELECT id FROM questions WHERE run_id = ?", [started["id"]]) == []
    finally:
        await core.shutdown()


async def test_a_wrong_guess_in_a_model_written_journey_does_not_fail_the_run(core, demo_url):
    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    guess = "name: Guess\ntags: [ai]\nsteps:\n  - goto: /dashboard\n  - expect_text: Message sent\n"
    detail = await run(core, project["id"], scenarios=[Scenario.from_yaml(guess)])
    assert detail["results"][0]["status"] == "failed" and detail["results"][0]["source"] == "ai"
    assert detail["status"] == "passed"
    issue = next(i for i in detail["issues"] if i["kind"] == "assertion")
    assert issue["severity"] == "medium" and "written by a model" in issue["description"]
    # the same failure in a hand-written journey does fail the run
    detail = await run(core, project["id"], scenarios=[Scenario.from_yaml(guess.replace("tags: [ai]\n", ""))])
    assert detail["status"] == "failed"
