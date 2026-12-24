"""The artifact route and the panel fallback never serve a file from outside their folders; a tilde in a path setting
is expanded."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from leanqa.config import Settings
from leanqa.core import LeanQA
from leanqa.server import app as server_app
from leanqa.server.app import create_app

MARKER = "outside-the-folder-marker-7c1e"


@pytest.fixture
def client(settings, db, tmp_path, monkeypatch):
    """A server whose artifacts folder and built panel are two folders next to a file that must stay private."""
    (tmp_path / "secret.txt").write_text(MARKER)
    panel = tmp_path / "panel"
    panel.mkdir()
    (panel / "index.html").write_text("<html>panel index</html>")
    (panel / "app.js").write_text("console.log('panel')")
    monkeypatch.setattr(server_app, "WEB_DIST", panel)
    run_dir = settings.artifacts_dir / "run1"
    run_dir.mkdir(parents=True)
    (run_dir / "shot.txt").write_text("a real artifact")
    (settings.home / "artifacts-secret.txt").write_text(MARKER)  # a sibling whose name starts like the folder
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


def test_a_file_under_the_artifacts_folder_is_served(client):
    answer = client.get("/artifacts/run1/shot.txt")
    assert answer.status_code == 200
    assert answer.text == "a real artifact"


@pytest.mark.parametrize("kind", ["plain", "encoded", "encoded_slash_only", "double_encoded", "absolute", "backslash"])
def test_a_path_out_of_the_artifacts_folder_is_not_found(client, settings, tmp_path, kind):
    secret = tmp_path / "secret.txt"
    sibling = settings.home / "artifacts-secret.txt"
    paths = {
        "plain": "/artifacts/../../secret.txt",
        "encoded": "/artifacts/%2e%2e%2f%2e%2e%2fsecret.txt",
        "encoded_slash_only": "/artifacts/..%2f..%2fsecret.txt",
        "double_encoded": "/artifacts/%252e%252e%252f%252e%252e%252fsecret.txt",
        "absolute": f"/artifacts/{secret}",
        "backslash": "/artifacts/..%5c..%5csecret.txt",
    }
    answer = client.get(paths[kind])
    assert MARKER not in answer.text
    if kind != "plain":  # a client may fold ../ before sending, and then the request never names the artifacts route
        assert answer.status_code == 404, (kind, answer.status_code)
    # a sibling folder whose name only starts like the artifacts folder
    for spelling in ("/artifacts/..%2fartifacts-secret.txt", f"/artifacts/{sibling}"):
        other = client.get(spelling)
        assert other.status_code == 404, spelling
        assert MARKER not in other.text


def test_a_folder_under_the_artifacts_folder_is_not_a_file(client):
    assert client.get("/artifacts/run1").status_code == 404
    assert client.get("/artifacts/").status_code == 404


@pytest.mark.parametrize("path", [
    "/../secret.txt",
    "/%2e%2e%2fsecret.txt",
    "/%2e%2e%2f%2e%2e%2fsecret.txt",
    "/..%2fsecret.txt",
    "/%252e%252e%252fsecret.txt",
    "/..%5csecret.txt",
])
def test_the_panel_never_serves_a_file_from_outside_its_folder(client, tmp_path, path):
    answer = client.get(path)
    assert MARKER not in answer.text
    assert answer.text == "<html>panel index</html>"  # it falls back to the page, as for any unknown route


def test_the_panel_serves_its_own_files_and_the_index_for_unknown_routes(client):
    assert client.get("/app.js").text == "console.log('panel')"
    for route in ("/", "/runs/abc", "/no/such/page"):
        answer = client.get(route)
        assert answer.status_code == 200
        assert answer.text == "<html>panel index</html>"
        assert answer.headers["cache-control"] == "no-cache"


def test_an_absolute_path_is_not_a_panel_file(client, tmp_path):
    answer = client.get(f"/{tmp_path / 'secret.txt'}")
    assert MARKER not in answer.text
    assert answer.text == "<html>panel index</html>"


def test_without_a_built_panel_an_unknown_route_gets_the_notice(settings, db, tmp_path, monkeypatch):
    monkeypatch.setattr(server_app, "WEB_DIST", tmp_path / "not-built")
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        answer = test_client.get("/runs/abc")
    assert answer.status_code == 200
    assert "LeanQA is running" in answer.text
    assert "has not been built" in answer.text


def test_the_panel_does_not_answer_for_api_or_artifact_routes(client):
    assert client.get("/api/no-such-route").status_code == 404
    assert client.get("/artifacts/run1/missing.png").status_code == 404


# --- a tilde in a path setting ----------------------------------------------------------------------------------
def test_a_tilde_in_home_and_projects_root_is_expanded():
    s = Settings(_env_file=None, home="~/x-leanqa-test", projects_root="~/x-leanqa-projects")
    assert s.home == Path.home() / "x-leanqa-test"
    assert s.projects_root == Path.home() / "x-leanqa-projects"
    assert s.artifacts_dir == Path.home() / "x-leanqa-test" / "artifacts"


def test_a_tilde_in_the_environment_is_expanded(monkeypatch):
    monkeypatch.setenv("LEANQA_HOME", "~/.x-leanqa-env")
    assert Settings(_env_file=None).home == Path.home() / ".x-leanqa-env"


def test_an_unset_projects_root_stays_unset_and_plain_paths_stay_as_they_are(tmp_path):
    s = Settings(_env_file=None, home=tmp_path / "h")
    assert s.projects_root is None
    assert s.home == tmp_path / "h"
