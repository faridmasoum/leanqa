"""A load test started from the panel: POST /api/projects/{id}/load runs one against the local fixture site, what the
engine's own rules refuse answers 400 with their reason, an unknown project is 404 and an unknown kind is refused."""

from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from leanqa.core import LeanQA
from leanqa.server.app import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "wp_like" / "server.py"
ENDED = ("passed", "failed", "incomplete", "interrupted", "cancelled")


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("wp_like_load_start", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
def client(settings, db):
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


def project(client: TestClient, base_url: str) -> str:
    answer = client.post("/api/projects", json={"base_url": base_url})
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


def wait_for_end(client: TestClient, run_id: str, seconds: float = 25) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ENDED:
            return run
        time.sleep(0.25)
    raise AssertionError(f"run {run_id} did not end in {seconds} s")


def test_the_defaults_name_every_kind_and_the_limits(client, settings):
    answer = client.get("/api/load/defaults")
    assert answer.status_code == 200
    body = answer.json()
    assert [k["kind"] for k in body["kinds"]] == ["smoke", "load", "stress", "spike", "soak", "burst"]
    smoke = body["kinds"][0]
    assert smoke["users"] == 2 and smoke["duration_s"] == 30 and smoke["help"]
    assert body["max_users"] == settings.load_max_users
    assert body["max_duration_s"] == settings.load_max_duration_s


def test_a_load_test_starts_from_the_panel_and_ends_with_statistics(client, site, settings):
    project_id = project(client, site)
    answer = client.post(f"/api/projects/{project_id}/load",
                         json={"kind": "smoke", "users": 1, "duration_s": 1, "paths": ["/load/fast"]})
    assert answer.status_code == 200, answer.text
    run = answer.json()
    assert run["project_id"] == project_id and run["options"]["kind"] == "load"
    assert run["options"]["load"]["kind"] == "smoke" and run["options"]["load"]["users"] == 1
    assert [t["path"] for t in run["options"]["load"]["targets"]] == ["/load/fast"]

    finished = wait_for_end(client, run["id"])
    assert finished["status"] == "passed", finished
    stats = client.get(f"/api/runs/{run['id']}/load")
    assert stats.status_code == 200
    result = stats.json()["result"]
    assert result["kind"] == "smoke" and result["stages"] and result["timeline"]
    assert result["total"]["requests"] > 0
    assert result["targets"] == ["GET /load/fast"]
    log = (settings.home / "server.log").read_text()
    assert f"load test started from the panel: run {run['id']}, project {project_id}, kind smoke, users 1, " in log


def test_a_host_that_is_not_local_is_refused_until_the_person_confirms(client):
    project_id = project(client, "https://example.com")
    answer = client.post(f"/api/projects/{project_id}/load", json={"kind": "smoke", "users": 1, "duration_s": 1})
    assert answer.status_code == 400
    assert "example.com is not on this machine or a private network" in answer.json()["detail"]
    assert "user_confirmed" in answer.json()["detail"]
    assert client.get("/api/runs", params={"project_id": project_id}).json() == []  # nothing was queued


def test_a_setting_the_engine_refuses_answers_400(client, site):
    project_id = project(client, site)
    answer = client.post(f"/api/projects/{project_id}/load", json={"kind": "smoke", "users": -3})
    assert answer.status_code == 400
    assert "load test settings" in answer.json()["detail"]
    other = client.post(f"/api/projects/{project_id}/load", json={"kind": "smoke", "paths": ["/logout"]})
    assert other.status_code == 400 and "not a load target" in other.json()["detail"]


def test_an_unknown_project_is_404(client):
    answer = client.post("/api/projects/nope/load", json={"kind": "smoke"})
    assert answer.status_code == 404
    assert "nope" in answer.json()["detail"]


@pytest.mark.parametrize("body", [{"kind": "tsunami"}, {"kind": "smoke", "usres": 3}, {"users": "many"}])
def test_an_unknown_kind_or_field_is_refused_with_a_reason(client, site, body):
    project_id = project(client, site)
    answer = client.post(f"/api/projects/{project_id}/load", json=body)
    assert answer.status_code == 422
    assert answer.json()["detail"]
    assert client.get("/api/runs", params={"project_id": project_id}).json() == []
