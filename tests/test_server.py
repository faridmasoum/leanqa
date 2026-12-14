from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leanqa.core import LeanQA
from leanqa.server.app import create_app

DEMO = Path(__file__).parent / "fixtures" / "demo_site"
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@pytest.fixture
def client(settings, db):
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


def mcp(client: TestClient, method: str, params: dict | None = None) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params is not None else {})}
    response = client.post("/mcp", json=body, headers=MCP_HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def tool(client: TestClient, name: str, **arguments) -> str:
    return mcp(client, "tools/call", {"name": name, "arguments": arguments})["content"][0]["text"]


def test_refuses_other_websites_and_rebound_hosts(client):
    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/projects", json={"base_url": "http://x.test"},
                       headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/projects", json={"base_url": "http://x.test"},
                       headers={"origin": "chrome-extension://abcdef"}).status_code == 200


def test_project_and_scenario_lifecycle(client):
    assert client.post("/api/projects", json={}).status_code == 400
    project = client.post("/api/projects", json={"path": str(DEMO)}).json()
    assert project["base_url"] == "http://localhost:8765" and project["start_command"] == "npm start"
    scenarios = client.get(f"/api/projects/{project['id']}/scenarios").json()
    assert {s["source"] for s in scenarios} == {"project-test", "smart"}

    bad = client.post("/api/scenarios/validate", json={"yaml": "name: x\nsteps:\n  - jump: high\n"}).json()
    assert bad == {"ok": False, "error": "step 1: unknown action 'jump'"}
    assert client.post(f"/api/projects/{project['id']}/scenarios", json={"yaml": "name: x\nsteps: []"}).status_code == 400
    saved = client.post(f"/api/projects/{project['id']}/scenarios",
                        json={"yaml": "name: Mine\nsteps:\n  - goto: /\n"}).json()
    assert saved["source"] == "manual"
    assert client.patch(f"/api/scenarios/{saved['id']}", json={"enabled": False}).json()["enabled"] is False

    # re-analysis keeps hand-written scenarios
    client.post(f"/api/projects/{project['id']}/analyze")
    names = [s["name"] for s in client.get(f"/api/projects/{project['id']}/scenarios").json()]
    assert "Mine" in names and len(names) == len(scenarios) + 1

    listing = client.get("/api/projects").json()[0]
    assert listing["scenario_count"] == len(names) and listing["analysis"]["test_frameworks"] == ["Playwright"]
    assert client.delete(f"/api/projects/{project['id']}").json() == {"ok": True}
    assert client.get(f"/api/projects/{project['id']}").status_code == 404


def test_settings_models_and_folder_picker(client, tmp_path):
    assert client.put("/api/settings", json={"ai_mode": "full", "max_parallel": 4}).json()["ai_mode"] == "full"
    assert client.put("/api/settings", json={"ai_mode": "maximum"}).status_code == 400
    model = client.post("/api/models", json={"name": "Local", "kind": "text", "base_url": "http://localhost:11434/v1",
                                              "model": "tiny", "api_key": "super-secret-key-123"}).json()
    listed = client.get("/api/models").json()
    assert listed[0]["id"] == model["id"] and "super-secret" not in json.dumps(listed)
    assert client.get("/api/meta").json()["text_ai"] is True
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "package.json").write_text("{}")
    assert client.get("/api/fs", params={"path": str(tmp_path)}).json()["folders"][-1]["name"] == "proj"
    assert client.get("/api/fs", params={"path": str(tmp_path / "proj")}).json()["looks_like_project"] is True


def test_agents_can_connect_and_delegate(client, demo_url):
    info = mcp(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "pytest", "version": "0"}})
    assert "Hand it your browser testing" in info["instructions"]
    names = {t["name"] for t in mcp(client, "tools/list")["tools"]}
    assert {"test_website", "get_run", "list_issues", "get_issue", "answer_question", "get_scenario_format"} <= names

    # a journey in words, with no model configured: LeanQA asks for steps instead of guessing or spending
    reply = tool(client, "test_website", url=demo_url, goal="the user can log in and see the dashboard")
    assert "scenarios" in reply and "fill: {target: TARGET" in reply
    assert client.get("/api/runs").json() == []

    # the agent writes the journey itself: exact, and free
    reply = tool(client, "test_website", url=demo_url, wait_seconds=120, scenarios=(
        "name: Login\nsteps:\n  - goto: /login\n  - fill: {target: {label: Username}, value: demo}\n"
        "  - fill: {target: {label: Password}, value: demo123}\n  - click: {role: button, name: Sign in}\n"
        "  - expect_text: Welcome back\n"))
    assert "PASSED" in reply and "Scenarios: 1/1 passed" in reply and "AI: 0 model calls" in reply
    assert len(reply) < 800  # the report must stay cheap to read
    run_id = reply.split()[1].rstrip(":")

    issues = tool(client, "list_issues", run_id=run_id)
    issue_id = issues.splitlines()[0].rsplit("#", 1)[1]
    assert "Screenshot file:" in tool(client, "get_issue", issue_id=issue_id)
    assert "not valid" in tool(client, "test_website", url=demo_url, scenarios="name: x\nsteps:\n  - warp: 9\n")
    assert "http://" in tool(client, "test_website", url="localhost:3000")

    # the same thing without MCP
    text = client.post("/api/agent/test", json={"url": demo_url, "goal": "broken links", "wait_seconds": 120}).text
    assert "Link is broken (404)" in text and "/sale" in text
    assert "MCP endpoint" in client.get("/llms.txt").text
    assert client.get(f"/api/runs/{run_id}/report.xml").text.startswith("<?xml")
    assert "<h2>Issues" in client.get(f"/api/runs/{run_id}/report.html").text
