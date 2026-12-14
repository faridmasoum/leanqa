"""The agent protocol: connect, hand the agent what LeanQA cannot do, wait without polling, report progress."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_server import tool

from leanqa.core import LeanQA
from leanqa.db import Database
from leanqa.mcp.server import _wait, run_report
from leanqa.scenarios.model import Scenario
from leanqa.server.app import create_app

DEMO = Path(__file__).parent / "fixtures" / "demo_site"
DB_CHECK = (
    "name: Order count\nsteps:\n  - goto: /\n"
    "  - ask_agent: {kind: db_query, question: 'How many users are in the database?', expect: '3', remember: true}\n"
)


@pytest.fixture
def client(settings, db):
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


def test_connect_lists_what_is_missing_and_remembers_what_the_agent_gives(client, demo_url):
    reply = tool(client, "connect", project_path=str(DEMO))
    assert reply.startswith("Connected to LeanQA (protocol 1). Project ")
    assert "no capabilities" in reply and "notes:" in reply and "NEXT: test_website(" in reply
    project_id = reply.split("Project ", 1)[1].split(":", 1)[0]

    # connecting again finds the same project; capabilities are filtered to known ones
    again = tool(client, "connect", project_path=str(DEMO), capabilities=["db_query", "read_code", "fly"],
                 context="A small shop: browse products, sign in, add to cart, check out.")
    assert f"Project {project_id}:" in again and "You declared: read_code, db_query" in again
    assert "notes:" not in again

    saved = tool(client, "set_project_context", project_id=project_id, base_url=demo_url,
                 account_identifier="demo", account_password="demo123")
    assert saved.startswith("Saved base_url, test account.")
    project = client.get(f"/api/projects/{project_id}").json()
    assert project["base_url"] == demo_url and project["settings"]["signin"]["identifier"] == "demo"
    assert project["settings"]["agent"]["capabilities"] == ["read_code", "db_query"]
    assert "needs http://" in tool(client, "set_project_context", project_id=project_id, base_url="nope")

    # the same handshake without MCP
    text = client.post("/api/agent/connect", json={"url": demo_url, "capabilities": "seed"}).text
    assert "You declared: seed" in text
    assert client.get("/api/meta").json()["agent_protocol"] == "1"


def test_a_run_hands_the_agent_a_database_check_and_waits_for_the_answer(client, demo_url):
    connected = tool(client, "connect", url=demo_url, capabilities=["db_query"])
    project_id = connected.split("Project ", 1)[1].split(":", 1)[0]
    client.patch(f"/api/projects/{project_id}", json={"settings": {
        **client.get(f"/api/projects/{project_id}").json()["settings"], "auto_audit": False}})

    started = time.monotonic()
    report = tool(client, "test_website", url=demo_url, scenarios=DB_CHECK, wait_seconds=120)
    assert time.monotonic() - started < 60  # returned when the run asked, not when the wait ran out
    assert "STATE: needs_agent" in report and "PROGRESS: " in report and "NEXT: answer the requests" in report
    match = re.search(r"REQUEST #(\w+) \[db_query\]", report)
    assert match, report
    run_id = report.split()[1].rstrip(":")
    assert client.get(f"/api/runs/{run_id}/progress").json()["state"] == "needs_agent"

    answered = tool(client, "answer_request", request_id=match.group(1), answer="3 users")
    assert answered.startswith(f"#{match.group(1)} recorded.") and "NEXT: wait_run(" in answered
    assert "no longer waiting" in tool(client, "answer_request", request_id=match.group(1), answer="again")

    final = tool(client, "wait_run", run_id=run_id, wait_seconds=120)
    assert final.startswith(f"Run {run_id}: PASSED") and "STATE: done" in final, final
    steps = client.get(f"/api/runs/{run_id}").json()["results"][0]["steps"]
    assert steps[1]["note"] == "agent: 3 users"

    # remembered: the next run does not ask again, and passes without waiting for anyone
    report = tool(client, "test_website", url=demo_url, scenarios=DB_CHECK, wait_seconds=120)
    assert "PASSED" in report and "REQUEST #" not in report, report
    second = report.split()[1].rstrip(":")
    assert client.get("/api/questions", params={"status": "answered"}).json()[0]["run_id"] == run_id
    assert all(q["run_id"] != second for q in client.get("/api/questions", params={"status": "answered"}).json())


async def test_no_capability_no_request_and_a_declined_request_skips_the_step(settings, db: Database, demo_url):
    core = LeanQA(settings, db)
    try:
        project = await core.create_project(base_url=demo_url)
        core.update_project(project["id"], {"settings": {"auto_audit": False}})
        scenario = Scenario.from_yaml(DB_CHECK.replace("remember: true", "remember: false"))

        # the agent declared nothing: LeanQA does not send it a database query, the step is skipped
        run = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True})
        detail = core.run_detail((await core.wait_run(run["id"], timeout=60))["id"])
        assert detail["status"] == "passed"
        assert detail["results"][0]["steps"][1]["status"] == "skipped"
        assert db.query("SELECT id FROM questions WHERE run_id = ?", [run["id"]]) == []

        # declared, but it cannot help this time: declining lets the run carry on at once
        core.set_agent_profile(project["id"], capabilities=["db_query"])
        events = core.hub.subscribe()
        run = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True})
        await asyncio.wait_for(_wait(core, run["id"], 120), 60)  # wakes on the change, does not poll to the end
        assert core.run(run["id"])["status"] == "waiting_agent"
        while (event := await events.get())["type"] != "question":
            pass
        assert event["question"]["kind"] == "db_query"
        assert "STATE: needs_agent" in run_report(core, run["id"], "http://x")
        core.answer_question(event["question"]["id"], "", decline=True)
        detail = core.run_detail((await core.wait_run(run["id"], timeout=60))["id"])
        assert detail["results"][0]["steps"][1]["status"] == "skipped"
        assert detail["progress"]["percent"] == 100
        assert db.get("questions", event["question"]["id"])["status"] == "declined"
    finally:
        await core.shutdown()
