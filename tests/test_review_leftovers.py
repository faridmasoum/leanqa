"""Review leftovers: the issue list limit comes after the origin filter, a deleted run takes its AI usage with it, a
refused settings call stores nothing, and a project folder must be inside the projects root."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from test_server import tool

from leanqa import serverlock
from leanqa.core import LeanQA
from leanqa.server import app as server_app
from leanqa.server.app import create_app


@pytest.fixture
def core(settings, db) -> LeanQA:
    return LeanQA(settings, db)


@pytest.fixture
def client(core):
    with TestClient(create_app(core=core), base_url="http://localhost") as test_client:
        yield test_client


def server_log(core: LeanQA) -> str:
    path = core.settings.home / serverlock.LOG_NAME
    return path.read_text() if path.exists() else ""


# --- the issue list: origin filter first, then the limit ----------------------------------------------------------
def seed_issues(core: LeanQA, own: int, third_party: int) -> None:
    """Newest first within a severity: the own issues are newer, so a limit applied first fills up with them."""
    core.db.insert("projects", {"id": "p1", "name": "p1", "path": "", "base_url": "http://x.test"})
    core.db.insert("runs", {"id": "r1", "project_id": "p1", "status": "passed"})
    base = time.time()
    rows = [("own", i) for i in range(own)] + [("third_party", own + i) for i in range(third_party)]
    for origin, index in rows:
        core.db.insert("issues", {
            "id": f"i{index:03d}", "run_id": "r1", "project_id": "p1", "severity": "low", "kind": "a11y",
            "title": f"{origin} {index}", "fingerprint": f"f{index}", "created_at": base - index,
            "details": {"origin": origin}})


def test_the_limit_applies_after_the_origin_filter(core, client):
    seed_issues(core, own=8, third_party=4)
    answer = client.get("/api/issues", params={"origin": "third_party", "limit": 3}).json()
    assert [row["id"] for row in answer] == ["i008", "i009", "i010"]
    assert all(row["origin"] == "third_party" and row["third_party"] for row in answer)
    everything = client.get("/api/issues", params={"origin": "third_party", "limit": 50}).json()
    assert len(everything) == 4


def test_the_origin_filter_reads_on_through_pages_and_says_so(core, client, monkeypatch):
    monkeypatch.setattr(server_app, "ORIGIN_PAGE", 2)
    seed_issues(core, own=7, third_party=3)
    answer = client.get("/api/issues", params={"origin": "third_party", "limit": 2}).json()
    assert [row["id"] for row in answer] == ["i007", "i008"]
    assert "GET /api/issues origin=third_party: read" in server_log(core)
    own = client.get("/api/issues", params={"origin": "own", "limit": 5}).json()
    assert [row["id"] for row in own] == ["i000", "i001", "i002", "i003", "i004"]


def test_without_an_origin_the_limit_still_cuts_the_list(core, client):
    seed_issues(core, own=8, third_party=4)
    answer = client.get("/api/issues", params={"limit": 5}).json()
    assert [row["id"] for row in answer] == ["i000", "i001", "i002", "i003", "i004"]
    assert client.get("/api/issues", params={"limit": 0}).json()[0]["id"] == "i000"  # the cap is at least 1
    assert len(client.get("/api/issues", params={"limit": 0}).json()) == 1


# --- deleting a run deletes its AI usage ---------------------------------------------------------------------------
def test_deleting_a_run_deletes_its_ai_usage_and_keeps_another_runs(db):
    db.insert("projects", {"id": "p1", "name": "p1", "path": "/x"})
    for run_id in ("r1", "r2"):
        db.insert("runs", {"id": run_id, "project_id": "p1", "status": "passed"})
    usage = {"tier": "text", "purpose": "plan", "model": "m", "tokens_in": 1, "tokens_out": 1, "cost_usd": 0.01,
             "cached": False, "ts": time.time(), "project_id": "p1"}
    db.insert("ai_usage", {**usage, "run_id": "r1"})
    db.insert("ai_usage", {**usage, "run_id": "r1"})
    db.insert("ai_usage", {**usage, "run_id": "r2"})
    db.delete_run("r1")
    assert db.query("SELECT run_id FROM ai_usage") == [{"run_id": "r2"}]
    assert db.ai_spend("r1") == 0


# --- a refused settings call stores nothing ------------------------------------------------------------------------
@pytest.mark.parametrize("bad", [{"ai_mode": "sometimes"}, {"show_bar": "maybe"}, {"step_timeout_ms": "soon"}])
def test_a_refused_settings_call_stores_none_of_its_values(core, bad):
    before = core.settings.public_dict()
    with pytest.raises(ValueError):
        core.update_settings({"max_parallel": 3, "lock_input": "no", **bad})
    assert core.db.query("SELECT key FROM kv") == []
    assert core.settings.public_dict() == before
    line = [ln for ln in server_log(core).splitlines() if "were not stored" in ln]
    assert line and "max_parallel, lock_input" in line[-1]


def test_a_good_settings_call_still_stores_everything_and_logs_how_a_word_was_read(core):
    answer = core.update_settings({"max_parallel": 3, "lock_input": "no", "unknown_key": 1})
    assert answer["max_parallel"] == 3
    assert core.settings.lock_input is False
    assert {row["key"] for row in core.db.query("SELECT key FROM kv")} == {"max_parallel", "lock_input"}
    assert "settings: lock_input='no' read as false" in server_log(core)


# --- project folders stay inside the projects root -----------------------------------------------------------------
@pytest.fixture
def fenced(settings, db, tmp_path):
    root = tmp_path / "projects"
    (root / "app").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    settings.projects_root = root
    return LeanQA(settings, db)


async def test_a_folder_outside_the_projects_root_is_refused(fenced, tmp_path):
    root = tmp_path / "projects"
    with pytest.raises(ValueError, match="outside the projects root") as refused:
        await fenced.create_project(path=str(tmp_path / "elsewhere"), with_outline=False)
    assert str(root.resolve()) in str(refused.value)
    with pytest.raises(ValueError, match="outside the projects root"):
        await fenced.create_project(path=str(root / ".." / "elsewhere"), with_outline=False)
    assert fenced.projects() == []
    assert "refused: outside the projects root" in server_log(fenced)


async def test_a_symlink_out_of_the_projects_root_is_refused(fenced, tmp_path):
    (tmp_path / "projects" / "link").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(ValueError, match="outside the projects root"):
        await fenced.create_project(path=str(tmp_path / "projects" / "link"), with_outline=False)


async def test_the_root_and_a_folder_inside_it_are_allowed(fenced, tmp_path):
    inside = await fenced.create_project(path=str(tmp_path / "projects" / "app"), with_outline=False)
    assert inside["path"] == str((tmp_path / "projects" / "app").resolve())
    top = await fenced.create_project(path=str(tmp_path / "projects"), with_outline=False)
    assert top["path"] == str((tmp_path / "projects").resolve())


async def test_a_url_only_project_is_not_affected_by_the_root(fenced):
    assert (await fenced.create_project(base_url="http://x.test"))["path"] == ""


async def test_without_a_projects_root_any_folder_is_allowed(core, tmp_path):
    (tmp_path / "anywhere").mkdir()
    project = await core.create_project(path=str(tmp_path / "anywhere"), with_outline=False)
    assert project["path"] == str((tmp_path / "anywhere").resolve())


def test_update_project_refuses_a_folder_outside_the_projects_root(fenced, tmp_path):
    project = fenced.db.insert("projects", {"name": "u", "path": "", "base_url": "http://x.test"})
    with pytest.raises(ValueError, match="outside the projects root"):
        fenced.update_project(project["id"], {"path": str(tmp_path / "elsewhere")})
    assert fenced.update_project(project["id"], {"name": "renamed"})["name"] == "renamed"


def test_the_http_api_answers_400_and_the_agent_tool_a_readable_message(fenced, tmp_path):
    outside = str(tmp_path / "elsewhere")
    with TestClient(create_app(core=fenced), base_url="http://localhost") as http:
        answer = http.post("/api/projects", json={"path": outside})
        assert answer.status_code == 400
        assert "outside the projects root" in answer.json()["detail"]
        assert str((tmp_path / "projects").resolve()) in answer.json()["detail"]
        text = tool(http, "analyze_project", path=outside)
        assert "outside the projects root" in text
        assert http.get("/api/projects").json() == []
