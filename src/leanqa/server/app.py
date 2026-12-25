"""HTTP server: REST API, live events, live browser view, the MCP endpoint and the web panel."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field
from starlette.status import WS_1008_POLICY_VIOLATION

from .. import __version__, serverlock
from ..ai.client import normalize_base_url
from ..config import Settings, mask_secret
from ..core import ACTIVE, EDITABLE_SETTINGS, LeanQA, NotFound
from ..engine.context import issue_origin
from ..load.model import DEFAULT_DURATION, DEFAULT_USERS, KIND_HELP, KINDS, Kind
from ..mcp import guide, protocol
from ..mcp.server import INSTRUCTIONS, agent_connect, build_mcp, delegate_test, set_context
from ..scenarios.model import ACTIONS, AUDITS, VIEWPORTS, Scenario, ScenarioError
from ..scenarios.reference import DSL_REFERENCE

WEB_DIST = Path(__file__).resolve().parent.parent / "web_dist"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]", "host.docker.internal", "0.0.0.0"}


class ProjectIn(BaseModel):
    path: str = ""
    base_url: str = ""
    name: str = ""
    start_command: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class ProjectPatch(BaseModel):
    name: str | None = None
    base_url: str | None = None
    start_command: str | None = None
    settings: dict[str, Any] | None = None


class ScenarioIn(BaseModel):
    yaml: str
    enabled: bool | None = None


class ScenarioPatch(BaseModel):
    yaml: str | None = None
    enabled: bool | None = None


class RunIn(BaseModel):
    scenario_ids: list[str] | None = None
    ai_mode: str | None = None
    headless: bool | None = None
    auto_approve: bool = False


class LoadIn(BaseModel):
    # An unknown field is refused (422 naming it), not dropped: a dropped one would run a different test than asked.
    model_config = ConfigDict(extra="forbid")

    kind: Kind = "smoke"
    users: int | None = None  # peak simultaneous visitors; empty: the kind's default
    duration_s: float | None = None  # total time in seconds; empty: the kind's default
    paths: list[str] = Field(default_factory=list)  # pages to request (GET); empty: the app's public pages
    user_confirmed: bool = False  # the person agreed to load a host that is not local, or to writes


class Decision(BaseModel):
    allow: bool
    remember: bool = False


class Answer(BaseModel):
    answer: str


class SignInAnswer(BaseModel):
    values: dict[str, str] | None = None  # identifier / password / otp; empty means "continue without"
    remember: bool = False


class ModelIn(BaseModel):
    name: str
    kind: str = "text"  # text | vision | both
    base_url: str
    api_key: str = ""
    model: str
    price_in: float = 0
    price_out: float = 0
    enabled: bool = True


class AgentTest(BaseModel):
    # An unknown field is refused (422 naming it), not dropped: a dropped scope would test the whole site unasked.
    model_config = ConfigDict(extra="forbid")

    url: str
    goal: str = ""
    scenarios: Any = None
    project_path: str = ""
    wait_seconds: int = 45
    approve_side_effects: bool = False
    settings: Any = None
    unattended: bool = False
    paths: Any = None
    checks: Any = None
    selector: str = ""
    follow_links: bool = False
    secrets: dict[str, str] | None = None
    changed_files: Any = None
    only_changed: bool = False
    save_scenarios: bool = False
    signin: str = ""
    skip_checks: Any = None


class RunSetup(BaseModel):
    start_app: bool | None = None
    submit_forms: bool | None = None
    signin: str | None = None


class AgentConnect(BaseModel):
    project_path: str = ""
    url: str = ""
    capabilities: list[str] | str | None = None
    context: str = ""
    agent_name: str = ""


class AgentContext(BaseModel):
    base_url: str = ""
    start_command: str = ""
    account_identifier: str = ""
    account_password: str = ""
    notes: str = ""
    capabilities: list[str] | str | None = None
    user_confirmed: bool = False  # the user agreed to a start command outside the allow-list (set_context)


class AgentAnswer(BaseModel):
    answer: str = ""
    decline: bool = False


MCP_STREAM_S = 300.0  # how long an idle GET /mcp event stream stays open (a client opens a new one after it)
MCP_PING_S = 15.0  # a keep-alive comment this often, so proxies do not cut the stream


async def _quiet_stream(request: Request):
    yield b": LeanQA MCP: no server-to-client messages; answers come with each POST\n\n"
    loop = asyncio.get_running_loop()
    ends = loop.time() + MCP_STREAM_S
    while loop.time() < ends:
        await asyncio.sleep(min(MCP_PING_S, max(0.0, ends - loop.time())))
        if await request.is_disconnected():
            return
        yield b": ping\n\n"


ORIGIN_PAGE = 500  # rows read at a time when the issue list is filtered by origin
SHUTDOWN_S = 20.0  # how long stopping runs, apps and the browser may take when the server stops


# What an agent that reached this server, but has no LeanQA tools, needs to know: where MCP is, how to add it,
# and the plain HTTP calls that work without it.
AGENT_HELP = ("MCP (streamable HTTP, POST): /mcp on this server; add it to your agent's MCP configuration as a server "
              "named leanqa (or run `leanqa mcp` for stdio), then restart the agent so the tools appear. Without MCP: "
              "POST /api/agent/connect {project_path, url}, POST /api/agent/test {url, scenarios, checks, ...}, GET "
              "/api/agent/runs/{id}. Full guide: GET /llms.txt.")


def cross_site_problem(headers: Any, allowed_hosts: set[str], *, check_origin: bool) -> str | None:
    """Why a request must be refused (a Host that is not ours, an Origin from another site), or None. One rule for
    the HTTP middleware and the WebSocket routes so the two cannot drift apart. Browsers send an Origin on every
    WebSocket and do not apply same-origin rules to it, so WebSockets always check it; for HTTP only the requests
    that change something do (``check_origin``). A request without an Origin (a script, curl) is let through."""
    host = (headers.get("host") or "").rsplit(":", 1)[0].lower()
    if host and host not in allowed_hosts and "*" not in allowed_hosts:
        return f"host {host!r} is not allowed; set LEANQA_ALLOWED_HOSTS"
    origin = headers.get("origin")
    if check_origin and origin:
        origin_host = (urlsplit(origin).hostname or "").lower()
        if not origin.startswith("chrome-extension://") and origin_host not in allowed_hosts and "*" not in allowed_hosts:
            return "cross-site requests are not accepted"
    return None


def create_app(settings: Settings | None = None, core: LeanQA | None = None) -> FastAPI:
    core = core or LeanQA(settings)
    settings = core.base_settings
    panel_url = f"http://{'localhost' if settings.host in ('0.0.0.0', '::') else settings.host}:{settings.port}"
    core.api_url = panel_url.replace("://localhost:", "://127.0.0.1:")
    mcp = build_mcp(core, panel_url)
    # Host and Origin are enforced by the middleware below for every HTTP route (including /mcp); the WebSocket
    # routes check them themselves (_ws_allowed), because Starlette runs http middleware for HTTP scopes only.
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp", json_response=True, stateless_http=True, host=settings.host,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            async with mcp.session_manager.run():
                core.resume_after_restart()  # runs the last stop of this server cut short go on
                yield
        finally:
            # Stopping must end the process: a server stuck in shutdown keeps the data folder locked and the next
            # start is refused. The watchdog ends it if the steps below do not return in time.
            serverlock.shutdown_watchdog(core.settings.home)
            try:
                await asyncio.wait_for(core.shutdown(), timeout=SHUTDOWN_S)
            except TimeoutError:
                serverlock.log(core.settings.home, f"shutdown took longer than {SHUTDOWN_S:g}s: stopped without it")
            serverlock.release_held()

    app = FastAPI(title="LeanQA", version=__version__, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.core = core
    for route in mcp_app.routes:  # the MCP endpoint lives on the same port: POST /mcp
        app.router.routes.append(route)

    allowed_hosts = LOCAL_HOSTS | {h.strip() for h in settings.allowed_hosts.split(",") if h.strip()}
    if settings.host not in ("0.0.0.0", "::"):
        allowed_hosts.add(settings.host)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        """This server can start processes, so it must not obey other websites or rebound DNS names."""
        problem = cross_site_problem(request.headers, allowed_hosts,
                                     check_origin=request.method not in ("GET", "HEAD", "OPTIONS"))
        if problem:
            return JSONResponse({"detail": problem}, status_code=403)
        if (request.url.path.rstrip("/") == "/mcp" and request.method == "GET"
                and "text/event-stream" in request.headers.get("accept", "")):
            # A client that opens the server-to-client stream first and takes a 405 as a broken connection: an
            # event stream with nothing to say (answers come with each POST), kept alive, ended after a while.
            serverlock.log(core.settings.home, "GET /mcp (event stream): an empty stream, kept alive; answers come "
                           "with each POST")
            return StreamingResponse(_quiet_stream(request), media_type="text/event-stream",
                                     headers={"cache-control": "no-cache"})
        if request.url.path.rstrip("/") == "/mcp" and request.method == "GET":
            # No server-to-client stream here (stateless, JSON answers): the MCP spec's answer is 405, which clients
            # take as "POST only". The library's 406 for a JSON-only Accept made some clients give up.
            serverlock.log(core.settings.home, f"GET /mcp (Accept: {request.headers.get('accept', '')[:60]}): "
                           "answered 405, POST only")
            return JSONResponse({"detail": "this MCP endpoint takes POST only (JSON answers, no event stream)",
                                 "connect": AGENT_HELP}, status_code=405, headers={"Allow": "POST"})
        return await call_next(request)

    async def _ws_allowed(ws: WebSocket) -> bool:
        """Refuse a WebSocket from another site or a rebound host name before it is accepted (the handshake then
        ends with 403). Any web page open in the user's browser can open one to this server otherwise."""
        problem = cross_site_problem(ws.headers, allowed_hosts, check_origin=True)
        if problem is None:
            return True
        serverlock.log(core.settings.home, f"WebSocket {ws.url.path} refused before accept: {problem} "
                       f"(origin: {(ws.headers.get('origin') or 'none')[:80]})")
        await ws.close(code=WS_1008_POLICY_VIOLATION)
        return False

    @app.exception_handler(NotFound)
    async def not_found_handler(_request: Request, exc: NotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    # --- meta ---------------------------------------------------------------
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        # active_runs: what a restart would interrupt (they run on after it, see resume_after_restart_s).
        return {"ok": True, "version": __version__, "active_runs": len(core.active_runs())}

    @app.get("/api/doctor")
    async def doctor(project_path: str = "") -> dict[str, Any]:
        """The agent-connection checks of `leanqa doctor`, for the panel."""
        from ..doctor import agent_checks

        folder = Path(project_path).expanduser() if project_path else Path.cwd()
        checks = await asyncio.to_thread(agent_checks, core.settings.host, core.settings.port, folder)
        serverlock.log(core.settings.home, f"GET /api/doctor: {sum(1 for c in checks if c[0] is False)} fault(s)")
        return {"checks": [{"good": good, "text": text, "fix": fix} for good, text, fix in checks]}

    @app.get("/api/meta")
    async def meta() -> dict[str, Any]:
        router = core.router()
        return {
            "version": __version__, "panel_url": panel_url, "mcp_url": f"{panel_url}/mcp",
            "actions": list(ACTIONS), "audits": list(AUDITS), "viewports": VIEWPORTS, "dsl_reference": DSL_REFERENCE,
            "agent_guide": INSTRUCTIONS, "agent_protocol": protocol.PROTOCOL_VERSION,
            "agent_capabilities": protocol.CAPABILITIES, "agent_request_kinds": list(protocol.REQUEST_KINDS),
            "text_ai": router.text_enabled, "vision_ai": router.vision_enabled, "ai_mode": core.settings.ai_mode,
            "in_docker": Path("/.dockerenv").exists(),
        }

    @app.get("/llms.txt", response_class=PlainTextResponse)
    async def llms_txt() -> str:
        return (
            f"# LeanQA\n\n{INSTRUCTIONS}\nMCP endpoint (streamable HTTP): {panel_url}/mcp\n"
            f"Without MCP (plain-text answers, same protocol): POST {panel_url}/api/agent/connect with JSON "
            '{"project_path": "...", "url": "...", "capabilities": [...], "context": "..."}; '
            f"POST {panel_url}/api/agent/projects/PROJECT_ID/context; POST {panel_url}/api/agent/test with JSON "
            '{"url": "...", "goal": "...", "scenarios": optional, "wait_seconds": 45}; '
            f"GET {panel_url}/api/agent/runs/RUN_ID?wait_seconds=60 to wait; "
            f'POST {panel_url}/api/agent/requests/REQUEST_ID with {{"answer": "..."}} or {{"decline": true}}.\n\n'
            f"## Scenario format\n\n{DSL_REFERENCE}"
            f"\n\n## Guide\n\n{guide.index_text()}\nOver HTTP without MCP: GET {panel_url}/llms/TOPIC.md"
        )

    @app.get("/llms/{topic}.md", response_class=PlainTextResponse)
    async def llms_topic(topic: str) -> str:
        return guide.topic_text(topic)

    @app.get("/api/settings")
    async def get_settings_() -> dict[str, Any]:
        return core.settings.public_dict()

    @app.put("/api/settings")
    async def put_settings(values: dict[str, Any]) -> dict[str, Any]:
        result = core.update_settings(values)
        changed = ", ".join(sorted(k for k in values if k in EDITABLE_SETTINGS))
        if changed:
            for run_id in list(core.contexts):
                core.note_user_action(run_id, "changed_settings", "user:panel", changed,
                                      "applies to the next run; this run keeps the settings it started with")
        return result

    # --- models (the AI ladder) -----------------------------------------------
    def _models() -> list[dict[str, Any]]:
        rows = [{**m, "source": "env"} for m in core.base_settings.env_models()]
        rows += [{**m, "source": "panel"} for m in core.db.query("SELECT * FROM models ORDER BY created_at")]
        rows.sort(key=lambda m: float(m["price_in"] or 0) + float(m["price_out"] or 0))
        return [{**m, "api_key": mask_secret(m.get("api_key") or "")} for m in rows]

    @app.get("/api/models")
    async def list_models() -> list[dict[str, Any]]:
        return _models()

    @app.post("/api/models")
    async def add_model(body: ModelIn) -> dict[str, Any]:
        if body.kind not in ("text", "vision", "both"):
            raise ValueError("kind must be text, vision or both")
        values = body.model_dump()
        values["base_url"] = normalize_base_url(values["base_url"])
        row = core.db.insert("models", values)
        return {**row, "api_key": mask_secret(row["api_key"])}

    @app.patch("/api/models/{model_id}")
    async def patch_model(model_id: str, values: dict[str, Any]) -> list[dict[str, Any]]:
        allowed = {k: v for k, v in values.items() if k in ModelIn.model_fields}
        if "kind" in allowed and allowed["kind"] not in ("text", "vision", "both"):
            raise ValueError("kind must be text, vision or both")
        if allowed.get("api_key") in ("", None) or "…" in str(allowed.get("api_key", "")):
            allowed.pop("api_key", None)  # an empty or masked key means "keep the stored one"
        if allowed.get("base_url"):
            allowed["base_url"] = normalize_base_url(str(allowed["base_url"]))
        core.db.update("models", model_id, allowed)
        return _models()

    @app.delete("/api/models/{model_id}")
    async def delete_model(model_id: str) -> dict[str, bool]:
        core.db.delete("models", model_id)
        return {"ok": True}

    @app.post("/api/models/{model_id}/test")
    async def test_model(model_id: str) -> dict[str, Any]:
        from ..ai.client import AiError, chat

        model = next((m for m in core.base_settings.env_models() if m["id"] == model_id), None) or core.db.get("models", model_id)
        if model is None:
            raise NotFound("model not found")
        try:
            completion = await chat(base_url=model["base_url"], api_key=model.get("api_key") or "local",
                                    model=model["model"], prompt="Reply with the single word: ok", max_tokens=10, timeout=20)
        except AiError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "reply": completion.text.strip()[:80]}

    # --- folder picker ----------------------------------------------------------
    @app.get("/api/fs")
    async def browse(path: str = "") -> dict[str, Any]:
        root = core.base_settings.projects_root
        current = Path(path).expanduser() if path else (root or Path.home())
        current = current.resolve()
        if root and root.resolve() not in (current, *current.parents):
            current = root.resolve()
        if not current.is_dir():
            raise ValueError(f"not a folder: {current}")
        folders = []
        try:
            for child in sorted(current.iterdir(), key=lambda p: p.name.lower()):
                if child.is_dir() and not child.name.startswith("."):
                    folders.append({"name": child.name, "path": str(child)})
        except PermissionError:
            raise ValueError(f"no permission to read {current}. Grant your terminal access to this folder "
                             "(on macOS: System Settings > Privacy & Security > Files and Folders).") from None
        markers = ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "composer.json", "Gemfile",
                   "pom.xml", "build.gradle", "Cargo.toml", "manage.py", "index.html", ".git")
        parent = None if (root and current == root.resolve()) or current.parent == current else str(current.parent)
        return {"path": str(current), "parent": parent, "folders": folders[:500],
                "looks_like_project": any((current / m).exists() for m in markers)}

    # --- projects ---------------------------------------------------------------
    @app.get("/api/projects")
    async def list_projects() -> list[dict[str, Any]]:
        projects = core.projects()
        for project in projects:
            project["analysis"] = _slim_analysis(project.get("analysis") or {})
        return [_public(p) for p in projects]

    @app.post("/api/projects")
    async def create_project(body: ProjectIn) -> dict[str, Any]:
        return _public(await core.create_project(**body.model_dump()))

    @app.get("/api/projects/{project_id}")
    async def get_project(project_id: str) -> dict[str, Any]:
        project = core.project(project_id)
        project["reachable"], project["reachable_note"] = False, ""
        if project["base_url"]:
            checked = await core.check_target(project)
            project["reachable"], project["reachable_note"] = checked.is_app, "" if checked.is_app else checked.describe()
        return _public(project)

    @app.patch("/api/projects/{project_id}")
    async def patch_project(project_id: str, body: ProjectPatch) -> dict[str, Any]:
        result = _public(core.update_project(project_id, body.model_dump(exclude_none=True)))
        core.note_user_action_for_project(project_id, "changed_project_settings", "user:panel", "",
                                          "applies to the next run; this run keeps the settings it started with")
        return result

    @app.delete("/api/projects/{project_id}")
    async def delete_project(project_id: str) -> dict[str, bool]:
        core.delete_project(project_id)
        return {"ok": True}

    @app.post("/api/projects/{project_id}/analyze")
    async def analyze(project_id: str) -> dict[str, Any]:
        return await core.reanalyze(project_id)

    @app.post("/api/projects/{project_id}/resolve")
    async def resolve(project_id: str) -> dict[str, Any]:
        """Ask AI where the app runs; the answer replaces an automatically detected URL."""
        return await core.resolve_target(project_id)

    # --- scenarios ----------------------------------------------------------------
    @app.get("/api/projects/{project_id}/scenarios")
    async def list_scenarios(project_id: str) -> list[dict[str, Any]]:
        core.project(project_id)
        return core.scenarios(project_id)

    @app.post("/api/projects/{project_id}/scenarios")
    async def add_scenario(project_id: str, body: ScenarioIn) -> dict[str, Any]:
        return core.save_scenario(project_id, body.yaml, enabled=body.enabled)

    @app.post("/api/projects/{project_id}/scenarios/suggest")
    async def suggest(project_id: str, body: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return await core.suggest_scenarios(project_id, str((body or {}).get("goal", "")))

    @app.post("/api/scenarios/validate")
    async def validate(body: ScenarioIn) -> dict[str, Any]:
        try:
            scenario = Scenario.from_yaml(body.yaml)
        except ScenarioError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "name": scenario.name, "steps": [step.label() for step in scenario.steps]}

    @app.get("/api/projects/{project_id}/export.py", response_class=PlainTextResponse)
    async def export_tests(project_id: str) -> str:
        """The project's journey scenarios as a plain pytest + Playwright file."""
        from ..scenarios.export import to_pytest

        project = core.project(project_id)
        scenarios = []
        for row in core.scenarios(project_id):
            try:
                scenarios.append(Scenario.from_yaml(row["yaml"]))
            except ScenarioError:
                continue
        return to_pytest(scenarios, project["base_url"])

    @app.patch("/api/scenarios/{scenario_id}")
    async def patch_scenario(scenario_id: str, body: ScenarioPatch) -> dict[str, Any]:
        row = core.db.get("scenarios", scenario_id)
        if row is None:
            raise NotFound("scenario not found")
        if body.yaml is not None:
            return core.save_scenario(row["project_id"], body.yaml, scenario_id=scenario_id, enabled=body.enabled)
        if body.enabled is not None:
            core.db.update("scenarios", scenario_id, {"enabled": body.enabled})
        return core.db.get("scenarios", scenario_id)  # type: ignore[return-value]

    @app.delete("/api/scenarios/{scenario_id}")
    async def delete_scenario(scenario_id: str) -> dict[str, bool]:
        core.db.delete("scenarios", scenario_id)
        return {"ok": True}

    # --- runs -----------------------------------------------------------------------
    @app.post("/api/projects/{project_id}/runs")
    async def start_run(project_id: str, body: RunIn | None = None) -> dict[str, Any]:
        body = body or RunIn()
        return await core.start_run(project_id, scenario_ids=body.scenario_ids, options={
            "ai_mode": body.ai_mode, "headless": body.headless, "auto_approve": body.auto_approve,
        })

    @app.get("/api/load/defaults")
    async def load_defaults() -> dict[str, Any]:
        """What the panel's load-test form needs: each kind with a line on what it does and its default users and
        duration, and the server's hard limits."""
        return {
            "kinds": [{"kind": kind, "help": KIND_HELP[kind], "users": DEFAULT_USERS[kind],
                       "duration_s": DEFAULT_DURATION[kind]} for kind in KINDS],
            "max_users": core.settings.load_max_users,
            "max_duration_s": core.settings.load_max_duration_s,
        }

    @app.post("/api/projects/{project_id}/load")
    async def start_load(project_id: str, body: LoadIn | None = None) -> dict[str, Any]:
        """Start a load test as a run. What start_load_test refuses (a host that is not local without
        user_confirmed, writes, a bad setting) answers 400 with its message; an unknown project 404."""
        body = body or LoadIn()
        paths = [p.strip() for p in body.paths if p.strip()]
        load: dict[str, Any] = {"kind": body.kind, "users": body.users, "duration_s": body.duration_s}
        if paths:
            load["targets"] = [{"path": p} for p in paths]
        run = await core.start_load_test(project_id, {k: v for k, v in load.items() if v is not None},
                                         user_confirmed=body.user_confirmed)
        serverlock.log(core.settings.home, f"load test started from the panel: run {run['id']}, project {project_id}, "
                       f"kind {body.kind}, users {body.users or 'default'}, "
                       f"duration {f'{body.duration_s:g} s' if body.duration_s else 'default'}, "
                       f"{len(paths) or 'default'} path(s), confirmed {'yes' if body.user_confirmed else 'no'}")
        return run

    @app.get("/api/runs")
    async def list_runs(project_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        where, params = ("WHERE r.project_id = ?", [project_id]) if project_id else ("", [])
        return core.db.query(
            f"SELECT r.*, p.name AS project_name FROM runs r LEFT JOIN projects p ON p.id = r.project_id {where} "
            "ORDER BY r.created_at DESC LIMIT ?", [*params, max(1, min(limit, 500))])

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str) -> dict[str, Any]:
        return core.run_detail(run_id)

    @app.get("/api/runs/{run_id}/progress")
    async def run_progress(run_id: str) -> dict[str, Any]:
        run = core.run(run_id)
        return {"status": run["status"], "state": protocol.state_of(run["status"]), **core.progress(run_id, run)}

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str) -> list[dict[str, Any]]:
        core.run(run_id)
        return core.db.run_events(run_id)

    def _by(body: dict[str, Any] | None, default: str) -> str:
        """Who asked: "bar" (the test bar in the page), "panel", "agent"; anything else is a person."""
        source = str((body or {}).get("by") or default)
        return source if source == "agent" else f"user:{source}" if source in ("bar", "panel") else "user"

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(run_id: str, body: dict[str, Any] | None = None) -> dict[str, bool]:
        core.run(run_id)
        core.cancel_run(run_id, by=_by(body, "panel"))
        return {"ok": True}

    @app.post("/api/runs/{run_id}/pause")
    async def pause_run(run_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        core.run(run_id)
        return {"ok": True, "pause": core.pause_run(run_id, by=_by(body, "panel"),
                                                    reason=str((body or {}).get("reason") or "")[:200])}

    @app.get("/api/runs/{run_id}/load")
    async def load_stats(run_id: str) -> dict[str, Any]:
        """A load test's live numbers, timeline and plan while it runs; its result once it ended."""
        core.run(run_id)
        try:
            return core.load_stats(run_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/runs/{run_id}/load")
    async def adjust_load(run_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Change a running load test: users (-1: back to the plan), rps (0: no cap), extend_s, next_stage."""
        core.run(run_id)
        body = body or {}
        changes: dict[str, Any] = {}
        try:
            if body.get("users") is not None:
                changes["users"] = int(body["users"])
            if body.get("rps") is not None:
                changes["rps"] = float(body["rps"])
            if body.get("extend_s"):
                changes["extend_s"] = float(body["extend_s"])
            if body.get("next_stage"):
                changes["next_stage"] = True
            if not changes:
                raise ValueError("nothing to change: give users, rps, extend_s or next_stage")
            return {"ok": True, "change": core.adjust_load(run_id, by=_by(body, "panel"), **changes)}
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/runs/{run_id}/hide-bar")
    async def hide_bar(run_id: str, body: dict[str, Any] | None = None) -> dict[str, bool]:
        """The person hid the test bar: hidden for later runs too (the panel shows it again)."""
        core.run(run_id)
        core.update_settings({"show_bar": False})
        core.note_user_action(run_id, "hid_bar", _by(body, "bar"), "", "the run continues; progress is only "
                              "shown in the panel (setting show_bar is now off)")
        return {"ok": True}

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run(run_id: str, body: dict[str, Any] | None = None) -> dict[str, bool]:
        core.run(run_id)
        try:
            return {"ok": core.resume_run(run_id, by=_by(body, "panel"))}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.delete("/api/runs/{run_id}")
    async def delete_run(run_id: str) -> dict[str, bool]:
        run = core.run(run_id)
        if run["status"] in ACTIVE:
            raise ValueError("cancel the run before deleting it")
        core.db.delete_run(run_id)
        shutil.rmtree(core.settings.artifacts_dir / run_id, ignore_errors=True)
        return {"ok": True}

    @app.get("/api/runs/{run_id}/issues")
    async def run_issues(run_id: str, min_severity: str = "", role: str = "", origin: str = "") -> dict[str, Any]:
        """A run's issues as JSON: id, severity, rule, url, selector, role and evidence for each."""
        return core.run_issues(run_id, min_severity=min_severity, role=role, origin=origin)

    @app.get("/api/runs/{run_id}/report.{fmt}")
    async def report(run_id: str, fmt: str) -> Response:
        from ..reports import render_report

        content, media_type = render_report(core, run_id, fmt)
        return Response(content, media_type=media_type)

    # --- issues ---------------------------------------------------------------------
    @app.get("/api/issues")
    async def list_issues(project_id: str | None = None, run_id: str | None = None, severity: str | None = None,
                          kind: str | None = None, status: str | None = None, limit: int = 500,
                          origin: str | None = None) -> list[dict[str, Any]]:
        clauses, params = [], []
        for column, value in (("project_id", project_id), ("run_id", run_id), ("severity", severity),
                              ("kind", kind), ("status", status)):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        if not run_id:  # without a run, "issues" means: as of each project's latest finished run
            latest = core.db.query(
                "SELECT id FROM runs r WHERE status IN ('passed', 'failed') AND created_at = (SELECT MAX(created_at) "
                "FROM runs WHERE project_id = r.project_id AND status IN ('passed', 'failed'))")
            ids = [row["id"] for row in latest] or [""]
            clauses.append(f"run_id IN ({', '.join('?' for _ in ids)})")
            params.extend(ids)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cap = max(1, min(limit, 2000))
        order = ("ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
                 "WHEN 'low' THEN 3 ELSE 4 END, created_at DESC")

        def mark(rows: list[dict[str, Any]]) -> None:
            for row in rows:  # own | third_party | site: what is not the project's is marked, so it can be told apart
                row["origin"] = issue_origin(row)
                row["third_party"] = row["origin"] == "third_party"

        if origin not in ("own", "third_party", "site"):
            rows = core.db.query(f"SELECT * FROM issues {where} {order} LIMIT ?", [*params, cap])
            mark(rows)
            return rows
        # The origin is worked out in Python, so the limit comes after it: read the rows in pages (id breaks ties
        # between equal timestamps, so no page repeats or skips a row) until `cap` of this origin are found.
        found: list[dict[str, Any]] = []
        offset, pages = 0, 0
        while len(found) < cap:
            page = core.db.query(f"SELECT * FROM issues {where} {order}, id LIMIT ? OFFSET ?",
                                 [*params, ORIGIN_PAGE, offset])
            mark(page)
            found.extend(r for r in page if r["origin"] == origin)
            pages += 1
            offset += ORIGIN_PAGE
            if len(page) < ORIGIN_PAGE:
                break
        if pages > 1:
            serverlock.log(core.settings.home, f"GET /api/issues origin={origin}: read {pages} pages to find "
                           f"{min(len(found), cap)} of {cap} wanted issue(s), the limit applies after the filter")
        return found[:cap]

    @app.patch("/api/issues/{issue_id}")
    async def patch_issue(issue_id: str, values: dict[str, Any]) -> dict[str, Any]:
        if values.get("status") not in ("open", "ignored", "fixed"):
            raise ValueError("status must be open, ignored or fixed")
        core.db.update("issues", issue_id, {"status": values["status"]})
        return core.db.get("issues", issue_id) or {}

    @app.post("/api/issues/{issue_id}/accept-baseline")
    async def accept_baseline(issue_id: str) -> dict[str, bool]:
        """Make the current look of a page the new reference for visual comparison."""
        issue = core.db.get("issues", issue_id)
        if issue is None or issue["kind"] != "visual" or not issue["details"].get("baseline_file"):
            raise ValueError("this issue has no visual baseline")
        current = core.settings.artifacts_dir / issue["details"]["current"]
        if not current.is_file():
            raise ValueError("the screenshot of this run is no longer available")
        shutil.copyfile(current, issue["details"]["baseline_file"])
        from ..engine.checks.page import accept_looks

        accept_looks(Path(issue["details"]["baseline_file"]).parent, [Path(issue["details"]["baseline_file"])])
        core.db.update("issues", issue_id, {"status": "fixed"})
        return {"ok": True}

    @app.post("/api/runs/{run_id}/baseline")
    async def accept_run_baseline(run_id: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Accept a run's issues (all, or ``issue_ids``): later runs report only what is new."""
        return {"accepted": core.accept_baseline(run_id, (body or {}).get("issue_ids"))}

    @app.post("/api/runs/{run_id}/setup")
    async def answer_setup(run_id: str, body: RunSetup) -> dict[str, Any]:
        """Answer a run's SETUP request (everything decided at once, before the browser starts)."""
        return core.answer_run_setup(run_id, **body.model_dump())

    # --- permissions and questions -----------------------------------------------------
    @app.get("/api/permissions")
    async def permissions(status: str = "pending") -> list[dict[str, Any]]:
        rows = core.db.query(
            "SELECT pm.*, p.name AS project_name FROM permissions pm LEFT JOIN projects p ON p.id = pm.project_id "
            "WHERE pm.status = ? ORDER BY pm.created_at DESC LIMIT 200", [status])
        for row in rows:  # a coding agent's run: the panel lists the request but does not interrupt the person
            row["agent"] = core.agent_run(row.get("run_id") or "")
        return rows

    @app.post("/api/permissions/{permission_id}")
    async def decide(permission_id: str, body: Decision) -> dict[str, Any]:
        result = core.answer_permission(permission_id, body.allow, body.remember)
        row = core.db.get("permissions", permission_id) or {}
        core.note_user_action(row.get("run_id", ""), "allowed" if body.allow else "denied", "user:panel",
                              f"{row.get('kind', '')}: {str(row.get('detail', ''))[:200]}",
                              "" if body.allow else "what needed this permission was not tested")
        return result

    @app.delete("/api/permissions/{permission_id}")
    async def forget_permission(permission_id: str) -> dict[str, bool]:
        core.db.delete("permissions", permission_id)
        return {"ok": True}

    @app.get("/api/questions")
    async def questions(status: str = "pending") -> list[dict[str, Any]]:
        return core.db.query("SELECT * FROM questions WHERE status = ? ORDER BY created_at DESC LIMIT 100", [status])

    @app.post("/api/questions/{question_id}")
    async def answer(question_id: str, body: Answer) -> dict[str, Any]:
        result = core.answer_question(question_id, body.answer)
        row = core.db.get("questions", question_id) or {}
        core.note_user_action(row.get("run_id", ""), "answered_request", "user:panel",
                              f"request #{question_id}: {str(row.get('question', ''))[:160]}",
                              "the answer was given in the panel, not by the agent")
        return result

    @app.get("/api/signin-requests")
    async def signin_requests() -> list[dict[str, Any]]:
        return core.signin_requests()

    @app.post("/api/signin-requests/{request_id}")
    async def answer_signin(request_id: str, body: SignInAnswer) -> dict[str, Any]:
        waiting = {r["id"]: r for r in core.signin_requests()}.get(request_id) or {}
        result = core.answer_credentials(request_id, body.values, body.remember)
        given = bool(body.values and any(str(v).strip() for v in body.values.values()))
        core.note_user_action(waiting.get("run_id", ""), "gave_signin" if given else "skipped_signin", "user:panel",
                              f"sign-in at {waiting.get('url', '')}",
                              "LeanQA signs in with the details given" if given else
                              "the pages behind sign-in are not tested")
        return result

    @app.get("/api/analytics")
    async def analytics(project_id: str | None = None) -> dict[str, Any]:
        return core.analytics(project_id)

    # --- plain-text API for agents without MCP ---------------------------------------------
    @app.post("/api/agent/test", response_class=PlainTextResponse)
    async def agent_test(body: AgentTest) -> str:
        return await delegate_test(core, panel_url=panel_url, **body.model_dump())

    @app.get("/api/agent/runs/{run_id}", response_class=PlainTextResponse)
    async def agent_run(run_id: str, wait_seconds: int = 0) -> str:
        from ..mcp.server import _wait, run_report

        core.run(run_id)
        await _wait(core, run_id, wait_seconds)
        return run_report(core, run_id, panel_url)

    @app.post("/api/agent/connect", response_class=PlainTextResponse)
    async def agent_connect_(body: AgentConnect) -> str:
        return await agent_connect(core, **body.model_dump())

    @app.post("/api/agent/projects/{project_id}/context", response_class=PlainTextResponse)
    async def agent_context(project_id: str, body: AgentContext) -> str:
        return set_context(core, project_id, **body.model_dump())

    @app.post("/api/agent/requests/{request_id}", response_class=PlainTextResponse)
    async def agent_answer(request_id: str, body: AgentAnswer) -> str:
        from ..mcp.server import _answer

        return _answer(core, request_id, body.answer, body.decline)

    # --- live events ------------------------------------------------------------------
    @app.websocket("/ws")
    async def events(ws: WebSocket) -> None:
        if not await _ws_allowed(ws):
            return
        await ws.accept()
        queue = core.hub.subscribe()

        async def closed() -> None:
            while (await ws.receive())["type"] != "websocket.disconnect":
                pass

        # Wait for the next event or for the connection to close (the tab is closed, or the server is stopping and
        # closes it): waiting on the queue alone kept a stopping server alive as long as a panel tab was open.
        closing = asyncio.ensure_future(closed())
        try:
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({getter, closing}, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    break
                await ws.send_json(getter.result())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            closing.cancel()
            core.hub.unsubscribe(queue)

    @app.websocket("/ws/runs/{run_id}/screen")
    async def screen(ws: WebSocket, run_id: str) -> None:
        """Stream what the browser shows as JPEG frames (works headless and inside Docker)."""
        if not await _ws_allowed(ws):
            return
        await ws.accept()
        try:
            while True:
                ctx = core.contexts.get(run_id)
                if ctx is None:
                    run = core.db.get("runs", run_id)
                    if run is None or run["status"] not in ACTIVE:
                        break
                    await asyncio.sleep(0.4)
                    continue
                page = ctx.page
                if page is None or page.is_closed():
                    await asyncio.sleep(0.2)
                    continue
                await _stream_page(ws, ctx, page)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            with contextlib.suppress(Exception):
                await ws.close()

    # --- files --------------------------------------------------------------------------
    @app.get("/artifacts/{path:path}")
    async def artifact(path: str) -> FileResponse:
        base = core.settings.artifacts_dir.resolve()
        target = (base / path).resolve()
        if base not in target.parents or not target.is_file():
            raise HTTPException(404, "file not found")
        return FileResponse(target)

    @app.get("/{path:path}", include_in_schema=False)
    async def panel(path: str) -> Response:
        if path.startswith(("api/", "ws", "artifacts/")):
            raise HTTPException(404, "not found")
        target = (WEB_DIST / path).resolve()
        if path and WEB_DIST.resolve() in target.parents and target.is_file():
            return FileResponse(target)
        index = WEB_DIST / "index.html"
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(
            "<h1>LeanQA is running</h1><p>The web panel has not been built. Run <code>npm install && npm run build"
            "</code> in <code>web/</code>, or use the API at <a href='/api/docs'>/api/docs</a>.</p>"
            f"<h2>Coding agents</h2><p>{html.escape(AGENT_HELP)}</p>"
        )

    return app


async def _stream_page(ws: WebSocket, ctx: Any, page: Any) -> None:
    cdp = await page.context.new_cdp_session(page)
    frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2)

    def on_frame(params: dict[str, Any]) -> None:
        asyncio.ensure_future(_ack(cdp, params["sessionId"]))
        if frames.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                frames.get_nowait()
        frames.put_nowait(base64.b64decode(params["data"]))

    cdp.on("Page.screencastFrame", on_frame)
    try:
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 55, "maxWidth": 1280, "maxHeight": 900,
                                                "everyNthFrame": 1})
        while ctx.page is page and not page.is_closed():
            try:
                frame = await asyncio.wait_for(frames.get(), 0.5)
            except TimeoutError:
                continue
            await ws.send_bytes(frame)
    finally:
        with contextlib.suppress(Exception):
            await cdp.send("Page.stopScreencast")
            await cdp.detach()


async def _ack(cdp: Any, session_id: int) -> None:
    with contextlib.suppress(Exception):
        await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})


def _slim_analysis(analysis: dict[str, Any]) -> dict[str, Any]:
    """The project list does not need full route tables and outlines."""
    return {
        "languages": analysis.get("languages", {}), "frameworks": analysis.get("frameworks", []),
        "test_frameworks": analysis.get("test_frameworks", []), "routes": len(analysis.get("routes", [])),
        "pages": len(analysis.get("sitemap", [])),
    }


def _public(project: dict[str, Any]) -> dict[str, Any]:
    """A project as the panel sees it: the stored sign-in password is never sent back."""
    settings = project.get("settings") or {}
    signin = settings.get("signin")
    if isinstance(signin, dict):
        shown = {k: v for k, v in signin.items() if k != "password"}
        shown["password_set"] = bool(signin.get("password"))
        project = {**project, "settings": {**settings, "signin": shown}}
    return project
