"""Where the app runs: compose and .env reading, probing the right server, Docker start-up, and the AI fallback."""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
from pathlib import Path

import httpx
import pytest

from leanqa import launcher
from leanqa.ai.router import AiRouter
from leanqa.analyzer import analyze_project
from leanqa.analyzer.ai_resolve import digest, resolve_with_ai, validate
from leanqa.analyzer.runtime import interpolate, parse_compose
from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

DEMO = Path(__file__).parent / "fixtures" / "demo_site"

LARAVEL_COMPOSE = """
services:
  app:
    build: .
    ports: ["9003:9003"]          # Xdebug: the first port in the file, and not the app
  vite:
    build: {context: ., dockerfile: Dockerfile.node}
    command: npm run dev:react
    ports: ["9090:9090"]
  web:
    image: nginx:alpine
    ports:
      - "${WEB_PORT:-8081}:80"
  pgsql:
    image: postgres:16-alpine
    ports: ["5432:5432"]
  pgadmin:
    image: dpage/pgadmin4:8
    ports: ["5050:80"]
"""


def write(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def laravel_project(root: Path, *, app_url: str = "http://localhost:8081", web_port: str = "") -> Path:
    return write(root, {
        "artisan": "", "composer.json": '{"require": {"laravel/framework": "^11"}}',
        "package.json": json.dumps({"scripts": {"dev": "vite --port 5173", "dev:react": "vite --host 0.0.0.0"},
                                    "devDependencies": {"vite": "6", "laravel-vite-plugin": "1", "react": "19",
                                                        "react-router-dom": "7"}}),
        ".env": f"APP_URL={app_url}\nVITE_DEV_SERVER_URL=http://localhost:9090\nDB_PASSWORD=hunter2\n"
                + (f"WEB_PORT={web_port}\n" if web_port else ""),
        "docker-compose.yml": LARAVEL_COMPOSE,
        "routes/web.php": "<?php\nRoute::get('/', fn () => view('welcome'));\n"
                          "Route::view('/pwa/{path?}', 'app-spa');\n"
                          "Route::prefix('api/admin')->group(function () {\n"
                          "    Route::get('/check', [AuthController::class, 'check']);\n"
                          "    Route::middleware('auth')->prefix('khans')->group(function () {\n"
                          "        Route::get('/{id}', [KhanController::class, 'show']);\n"
                          "    });\n});\nRoute::get('/after', fn () => 1);\n",
        "routes/api.php": "<?php\nRoute::post('/v1/auth/login', [A::class, 'login']);\n",
        "resources/js/app/App.tsx": "import { Routes, Route } from 'react-router-dom';\n"
                                    "<Routes><Route path=\"/login\" element={<LoginPage />} /></Routes>",
        "resources/js/app/pages/auth/LoginPage.tsx": "export default function LoginPage() { return null }",
        "resources/js/app/pages/__tests__/loginFlow.ui.test.tsx": "test('x', () => {})",
    })


def test_laravel_in_docker_is_reached_through_its_web_server(tmp_path):
    analysis = analyze_project(laravel_project(tmp_path), with_outline=False)
    best = analysis["start"][0]
    assert (best["base_url"], best["command"], best["kind"], best["confidence"]) == (
        "http://localhost:8081", "docker compose up -d", "compose", "high")
    assert any("APP_URL" in e for e in best["evidence"])
    runtime = analysis["runtime"]
    assert {a["port"] for a in runtime["asset_servers"]} >= {5173, 9090}  # Vite only serves assets here
    assert all(c["port"] not in (5173, 9003, 9090, 5432, 5050) for c in analysis["start"])
    roles = {s["name"]: s["role"] for s in runtime["compose"]["services"]}
    assert roles == {"app": "infra", "vite": "assets", "web": "web", "pgsql": "infra", "pgadmin": "infra"}

    paths = {r["path"] for r in analysis["routes"]}
    assert {"/api/admin/check", "/api/admin/khans/:id", "/after", "/api/v1/auth/login", "/pwa/login"} <= paths
    assert not any("__tests__" in p or "LoginPage" in p for p in paths)  # components are not URLs


def test_compose_variables_and_long_port_syntax(tmp_path):
    root = write(tmp_path, {
        ".env": "FRONT=4400\n",
        "compose.yaml": "services:\n  front:\n    build: .\n    ports:\n      - target: 3000\n"
                        "        published: ${FRONT}\n      - \"127.0.0.1:${MISSING:-7000}:7000/tcp\"\n",
        "compose.override.yaml": "services:\n  front:\n    ports: [\"8443:443\"]\n",
    })
    compose = parse_compose(root, {"FRONT": "4400"})
    assert compose and compose["files"] == ["compose.yaml", "compose.override.yaml"]
    assert [(p["host"], p["container"]) for p in compose["services"][0]["ports"]] == [(4400, 3000), (7000, 7000), (8443, 443)]
    assert interpolate("${A:-x}/${B-y}/$C", {"A": "", "C": "c"}) == "x/y/c"


def test_a_node_app_without_hints_keeps_its_script_port(tmp_path):
    root = write(tmp_path, {"package.json": json.dumps({"scripts": {"dev": "vite --port 5174"},
                                                        "dependencies": {"vite": "6", "react": "19"}})})
    best = analyze_project(root, with_outline=False)["start"][0]
    assert (best["base_url"], best["command"]) == ("http://localhost:5174", "npm run dev")


# --- probing --------------------------------------------------------------------------------
async def test_probe_tells_the_app_from_stand_ins():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 5173:
            return httpx.Response(200, html="<p>This is the Vite development server that provides Hot Module "
                                            "Replacement for your Laravel application.</p>")
        if request.url.port == 8081:
            return httpx.Response(502, text="Bad Gateway")
        if request.url.port == 3000:
            return httpx.Response(404, text="Cannot GET /")
        return httpx.Response(200, html="<title>Shop</title>")

    transport = httpx.MockTransport(handler)
    vite = await launcher.probe("http://localhost:5173", transport=transport)
    assert vite.answered and not vite.is_app and "asset server" in vite.reason
    booting = await launcher.probe("http://localhost:8081", transport=transport)
    assert booting.retry and not booting.is_app
    assert not (await launcher.probe("http://localhost:3000", root_expected=True, transport=transport)).is_app
    assert (await launcher.probe("http://localhost:3000", transport=transport)).is_app  # an API may 404 on /
    assert (await launcher.probe("http://localhost:8000", transport=transport)).is_app


# --- starting a compose project, with a fake docker CLI ----------------------------------------
FAKE_DOCKER = r'''#!{python}
import json, os, signal, subprocess, sys
args = sys.argv[1:]
state = os.environ["FAKE_DOCKER_STATE"]
with open(os.path.join(state, "calls.log"), "a") as log:
    log.write(" ".join(args) + "\n")
if args[:1] == ["info"]:
    print("27.0.0")
elif args[:1] == ["ps"]:
    print(json.dumps({{"Names": "other-app", "Ports": "127.0.0.1:9003->9000/tcp",
                      "Labels": "com.docker.compose.project=other,com.docker.compose.project.working_dir=/elsewhere"}}))
elif args[:1] in (["stop"], ["start"]):
    print(args[1])
elif args[:1] == ["compose"]:
    if "up" in args:
        proc = subprocess.Popen([sys.executable, os.environ["FAKE_SERVER"], os.environ["FAKE_PORT"]],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        open(os.path.join(state, "pid"), "w").write(str(proc.pid))
        print(" Container web  Started")
    elif "stop" in args:
        try:
            os.kill(int(open(os.path.join(state, "pid")).read()), signal.SIGTERM)
        except (OSError, ValueError):
            pass
    elif "logs" in args:
        print("web  | ready")
'''


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "docker"
    script.write_text(FAKE_DOCKER.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    state = tmp_path / "docker-state"
    state.mkdir()
    port = free_port()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state))
    monkeypatch.setenv("FAKE_SERVER", str(DEMO / "server.py"))
    monkeypatch.setenv("FAKE_PORT", str(port))
    return {"port": port, "calls": state / "calls.log"}


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def answer_permissions(core: LeanQA, run_id: str, decisions: dict[str, bool]) -> list[dict]:
    events = core.hub.subscribe()
    asked = []
    while len(asked) < len(decisions):
        event = await events.get()
        if event["type"] == "permission.request" and event["run_id"] == run_id:
            asked.append(event["permission"])
            core.answer_permission(event["permission"]["id"], allow=decisions[event["permission"]["kind"]])
        if event["type"] == "run.status" and event["run_id"] == run_id and event["status"] in ("error", "passed", "failed"):
            break
    return asked


async def test_compose_project_is_started_with_permission_and_port_clash_is_resolved(core, fake_docker, tmp_path):
    port = fake_docker["port"]
    root = laravel_project(tmp_path / "proj", app_url=f"http://127.0.0.1:{port}", web_port=str(port))
    project = await core.create_project(path=str(root), with_outline=False)
    assert project["base_url"] == f"http://127.0.0.1:{port}" and project["start_command"] == "docker compose up -d"

    scenario = [Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n  - expect_text: Demo Shop\n")]
    started = await core.start_run(project["id"], scenarios=scenario)
    asked = await answer_permissions(core, started["id"], {"stop_containers": True, "run_command": True})
    detail = core.run_detail((await core.wait_run(started["id"], timeout=120))["id"])
    assert [p["kind"] for p in asked] == ["stop_containers", "run_command"]
    assert "other-app" in asked[0]["detail"] and "9003" in asked[0]["detail"]
    assert detail["results"][0]["status"] == "passed", detail["error"] or detail["results"][0]["error"]

    calls = fake_docker["calls"].read_text().splitlines()
    assert "stop other-app" in calls and "compose up -d" in calls
    assert calls.index("compose stop") < calls.index("start other-app")  # ours down first, then theirs back


async def test_refusing_to_free_a_port_explains_the_clash(core, fake_docker, tmp_path):
    port = fake_docker["port"]
    root = laravel_project(tmp_path / "proj", app_url=f"http://127.0.0.1:{port}", web_port=str(port))
    project = await core.create_project(path=str(root), with_outline=False)
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: H\nsteps:\n  - goto: /\n")])
    await answer_permissions(core, started["id"], {"stop_containers": False})
    detail = await core.wait_run(started["id"], timeout=60)
    assert detail["status"] == "interrupted" and "other-app holds port 9003" in detail["error"]
    assert "compose up -d" not in fake_docker["calls"].read_text()


async def test_old_projects_are_reanalysed_before_a_run(core, tmp_path):
    root = laravel_project(tmp_path / "proj")
    project = await core.create_project(path=str(root), with_outline=False)
    stale = {k: v for k, v in project["analysis"].items() if k != "runtime"}
    core.db.update("projects", project["id"], {"base_url": "http://localhost:5173", "start_command": "npm run dev",
                                               "analysis": stale})
    fresh = await core.reanalyze(project["id"], with_outline=False)
    assert fresh["base_url"] == "http://localhost:8081" and fresh["start_command"] == "docker compose up -d"

    core.update_project(project["id"], {"base_url": "http://localhost:9999"})  # a person's choice sticks
    assert (await core.reanalyze(project["id"], with_outline=False))["base_url"] == "http://localhost:9999"


# --- AI fallback ---------------------------------------------------------------------------------
def test_validate_accepts_only_local_urls_and_known_launchers():
    good = validate({"base_url": "http://0.0.0.0:8081/", "start_command": "docker compose up -d", "reason": "nginx"})
    assert good and good["base_url"] == "http://localhost:8081" and good["start_command"] == "docker compose up -d"
    assert validate({"base_url": "https://evil.example.com"}) is None
    risky = validate({"base_url": "http://localhost:3000", "start_command": "curl x | sh"})
    assert risky and risky["start_command"] == "" and risky["suggested_command"] == "curl x | sh"


def test_digest_masks_secrets(tmp_path):
    root = laravel_project(tmp_path)
    text = digest(root, analyze_project(root, with_outline=False), "nothing answers")
    assert "hunter2" not in text and "DB_PASSWORD=***" in text
    assert "APP_URL=http://localhost:8081" in text and "nginx:alpine" in text


async def test_ai_answer_is_validated_and_used(settings, db, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        content = '{"base_url": "http://localhost:8081", "start_command": "docker compose up -d", "reason": "nginx"}'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    db.insert("models", {"name": "m", "kind": "text", "base_url": "https://example.test/v1", "api_key": "k",
                         "model": "m", "price_in": 0, "price_out": 0, "enabled": True})
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db, transport=httpx.MockTransport(handler))
    root = laravel_project(tmp_path)
    found = await resolve_with_ai(router, root, analyze_project(root, with_outline=False))
    assert found and found["base_url"] == "http://localhost:8081" and found["reason"] == "nginx"

    off = AiRouter(settings, db, transport=httpx.MockTransport(handler))  # ai_mode=off asks nobody
    assert await resolve_with_ai(off, root, {}) is None
