"""A run a coding agent started does not call the person: its requests go to the agent and are only listed."""

from __future__ import annotations

import asyncio

import pytest

from leanqa import notify
from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings.model_copy(update={"notify": True}), db)
    yield app
    await app.shutdown()


async def _finished_run(core: LeanQA, agent: bool) -> tuple[str, str]:
    project = await core.create_project(base_url="http://127.0.0.1:9")
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: X\nsteps:\n  - wait: 1\n")],
                                   options={"agent": True} if agent else None)
    await core.wait_run(started["id"], timeout=60)
    return project["id"], started["id"]


async def _next(events: asyncio.Queue, kind: str) -> dict:
    while True:
        event = await asyncio.wait_for(events.get(), 5)
        if event["type"] == kind:
            return event


@pytest.mark.parametrize("agent", [True, False])
async def test_only_a_person_s_run_calls_the_person(core, monkeypatch, agent):
    calls: list[str] = []
    monkeypatch.setattr(notify, "desktop", lambda title, message, enabled=True: calls.append(title) or True)
    project_id, run_id = await _finished_run(core, agent)
    assert core.agent_run(run_id) is agent
    events = core.hub.subscribe()

    asking = asyncio.ensure_future(core.ask_permission(project_id, run_id, "run_command", "start the app"))
    permission = (await _next(events, "permission.request"))["permission"]
    assert permission["agent"] is agent
    core.answer_permission(permission["id"], False)
    assert await asking is False

    signin = asyncio.ensure_future(core.ask_credentials(
        project_id, run_id, "http://127.0.0.1:9/login", [{"kind": "password", "label": "Password"}]))
    request = (await _next(events, "signin.request"))["request"]
    assert request["agent"] is agent
    core.answer_credentials(request["id"], None)
    assert await signin is None

    assert calls == ([] if agent else ["LeanQA needs your permission", "LeanQA is waiting for the password"])


async def test_the_panel_lists_which_permissions_belong_to_an_agent_run(settings, db):
    from fastapi.testclient import TestClient

    from leanqa.server.app import create_app

    core = LeanQA(settings, db)
    with TestClient(create_app(core=core), base_url="http://localhost") as client:
        for agent in (True, False):
            run = db.insert("runs", {"project_id": "p", "status": "waiting_permission",
                                     "options": {"agent": agent}})
            db.insert("permissions", {"project_id": "p", "run_id": run["id"], "kind": "seed", "detail": str(agent),
                                      "status": "pending", "remember": False})
        listed = {row["detail"]: row["agent"] for row in client.get("/api/permissions").json()}
    assert listed == {"True": True, "False": False}
