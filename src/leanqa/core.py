"""The application core: projects, scenarios, the run queue, permissions and live events.

The web panel, the command line and the MCP server are thin layers over :class:`LeanQA`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import launcher, notify, project_settings, projectfile, serverlock
from .ai.router import AiRouter
from .analyzer import analyze_project, code_changed_at
from .analyzer.ai_resolve import resolve_with_ai
from .analyzer.data_hints import find_data
from .analyzer.detect import walk
from .analyzer.runtime import asset_refs, origin_of
from .config import Settings, get_settings
from .db import Database, get_db, new_id
from .engine.browser import BrowserManager
from .engine.context import SEVERITIES, RunContext, audit_blocking, issue_origin
from .engine.network import NetworkGuard
from .engine.progress import Progress
from .engine.runner import execute_run, expand_for_roles
from .mcp import protocol
from .scenarios import generator
from .scenarios.model import Scenario, ScenarioError
from .secrets import Secrets, env_file_path, read_env_file

EDITABLE_SETTINGS = {
    "ai_mode": str, "ai_budget_usd": float, "headless": bool, "extension": bool, "max_parallel": int,
    "agent_help": bool, "step_timeout_ms": int, "trace": bool, "record_video": bool, "show_bar": bool,
    "real_input": bool, "click_links": bool, "nav_timeout_ms": int, "agent_max_questions": int,
    "lock_input": bool,
}
NO_MODEL_AGENT_QUESTIONS = 20  # with no text model the agent is the only one who can decide: it may be asked more
SIGNIN_KINDS = ("identifier", "password", "otp", "extra")
SERVER_STOPPED = "the LeanQA server stopped during this run"  # a stop, not a crash: the next start runs it on
ACTIVE = ("queued", "starting", "running", "waiting_permission", "waiting_agent", "waiting_signin", "paused")
PERMISSION_TIMEOUT_S = 900
# Tags of the scenarios LeanQA writes itself (smart packs and goal crawls, a scope's crawl, changed pages, journeys a
# model planned): counted apart from the caller's own in "Scenarios: x/y".
ADDED_TAGS = {"smart", "scope", "changed", "ai"}
WAIT_REASONS = {"waiting_signin": "sign-in", "waiting_permission": "permission", "waiting_agent": "the coding agent",
                "paused": "paused"}  # run status -> what the run waits for (not counted as testing time)
PROGRESS_PHASES = {"starting": "starting"}  # run status -> progress phase (the runner sets the later ones)
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
OUTPUT_LINES = 400  # lines of a started command's output kept in memory (the tail explains a failure)
TAIL_LINES = 30
SETUP_QUESTIONS = {
    "start_app": "start and stop the app itself (start_app: true|false)",
    "submit_forms": "submit test data (empty, invalid and hostile values) into forms (submit_forms: true|false)",
    "signin": "when a page asks to sign in and no account is declared: skip it, or ask (signin: skip|ask)",
}
SAFE_ANSWERS = {"start_app": False, "submit_forms": False, "signin": "skip"}
STACK_FRAME = re.compile(r'^\s*(at\s|File "|\^|~+$|\.\.\.)')


def _exit_reason(output: list[str]) -> str:
    """The line most likely to say why a start command died: an error message, not a stack frame."""
    lines = [line.strip() for line in output if line.strip() and not STACK_FRAME.match(line)]
    for line in reversed(lines):
        if "error" in line.lower():
            return line[:300]
    return lines[-1][:300] if lines else ""


def _failure(command: str, code: int | None, output: list[str], what: str = "failed") -> str:
    """How a project command failed: the command, its exit code and the last lines it printed."""
    reason = _exit_reason(output)
    tail = "\n".join(line[:300] for line in output[-TAIL_LINES:])
    head = f"`{command}` {what}" + (f" with exit code {code}" if code is not None else "")
    return head + (f": {reason}" if reason else "") + (f"\nLast lines of its output:\n{tail}" if tail else "")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _fill(text: str, values: dict[str, str]) -> str:
    return re.sub(r"\{(port|tmp|project)\}", lambda m: values[m.group(1)], text)


def _kill_tree(pid: int, *, force: bool) -> None:
    """Stop a started app together with the children its shell spawned."""
    if sys.platform == "win32":  # no process groups there; taskkill /T walks the tree
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", *(["/F"] if force else [])],
            capture_output=True, check=False,
        )
        return
    os.killpg(os.getpgid(pid), signal.SIGKILL if force else signal.SIGTERM)


def git_identity(folder: str) -> str:
    """The repository a folder belongs to: its git common dir (shared by all worktrees), else the origin URL."""
    import subprocess

    def git(*args: str) -> str:
        try:
            done = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""

    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    if common:
        return "git:" + str(Path(common).resolve())
    remote = git("config", "--get", "remote.origin.url")
    return f"remote:{remote}" if remote else ""


class NotFound(LookupError):
    pass


async def _terminate(process: asyncio.subprocess.Process) -> None:
    try:
        _kill_tree(process.pid, force=False)
        await asyncio.wait_for(process.wait(), 8)
    except (ProcessLookupError, PermissionError):
        pass
    except TimeoutError:
        try:
            _kill_tree(process.pid, force=True)
        except (ProcessLookupError, PermissionError):
            pass


async def _asset_refs_of(url: str) -> list[str]:
    """Scripts and stylesheets the start page loads from another local server."""
    try:
        async with httpx.AsyncClient(timeout=8, verify=False, follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "text/html"})
    except Exception:
        return []
    if "html" not in response.headers.get("content-type", ""):
        return []
    return asset_refs(response.text[:500_000], str(response.url))


async def _answers(url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=4, verify=False) as client:
            await client.get(url)
        return True
    except Exception:
        return False


def _serves_root(analysis: dict[str, Any]) -> bool:
    """The project's own code answers at "/" (so a 404 there means another server owns the port)."""
    return any(r.get("path") == "/" and r.get("method") in ("GET", "PAGE") and r.get("framework") != "static file"
               for r in analysis.get("routes") or [])


class Hub:
    """Fan-out of live events to every connected panel or agent."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2000)
        self._subscribers.add(queue)
        return queue

    @property
    def listening(self) -> bool:
        """Whether anyone (the panel, the terminal) would see a request right now."""
        return bool(self._subscribers)

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass  # a stalled client must not slow down a test run


def _without_empty(item: dict[str, Any]) -> dict[str, Any]:
    """The item without the fields that say nothing: "", None, [] and {} (0 and False are answers and stay)."""
    return {k: v for k, v in item.items() if not (v is None or (isinstance(v, str | list | dict) and not v))}


def _element_changes(issues: list[dict[str, Any]], known: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Issues seen before whose affected elements changed: which were fixed, which remain, which are new. Only for
    issues that keep every element (accessibility issues since round 11)."""
    out = []
    for issue in issues:
        before = known.get(issue["stable"] or issue["fingerprint"])
        now_elements = (issue.get("details") or {}).get("all_elements")
        then_elements = ((before or {}).get("details") or {}).get("all_elements")
        if before is None or now_elements is None or then_elements is None:
            continue
        fixed = [e for e in then_elements if e not in now_elements]
        added = [e for e in now_elements if e not in then_elements]
        if fixed or added:
            out.append({"ref": issue.get("ref") or "", "title": issue["title"], "url": issue["url"],
                        "fixed_elements": fixed, "remaining": now_elements, "added": added,
                        "since_run": before.get("run_id") or ""})
    return out


_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off"}


def _as_bool(key: str, value: Any) -> bool:
    """A boolean setting as the panel or an agent may send it. A non-empty string such as "false" is not truthy
    here: it is read for what it says, and anything unclear is refused rather than guessed."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        word = "true" if value else "false"
    elif isinstance(value, str) and value.strip().lower() in _TRUE_WORDS | _FALSE_WORDS:
        word = value.strip().lower()
    else:
        raise ValueError(f"{key} must be true or false (also accepted: 1/0, yes/no, on/off), got {value!r}")
    return word in _TRUE_WORDS


class _RunGate:
    """Lets at most ``limit()`` runs in at once. The limit is read every time a run asks to come in, and waiting runs
    are woken by ``wake()`` when it changes, so a settings change never leaves two counters (the old and the new one)
    that each allow the full number. A lowered limit takes effect as runs finish; no run is cancelled."""

    def __init__(self, limit: Callable[[], int]) -> None:
        self._limit = limit
        self.active = 0
        self._waiters: list[asyncio.Future[None]] = []

    @property
    def waiting(self) -> int:
        return len(self._waiters)

    def has_room(self) -> bool:
        return self.active < max(1, int(self._limit()))

    def wake(self) -> None:
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)

    async def __aenter__(self) -> None:
        while not self.has_room():
            waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            try:
                await waiter
            except BaseException:
                self.wake()  # a wake-up meant for this run must not be lost when it is cancelled
                raise
            finally:
                self._waiters.remove(waiter)
        self.active += 1

    async def __aexit__(self, *_exc: object) -> None:
        self.active -= 1
        self.wake()


class LeanQA:
    def __init__(self, settings: Settings | None = None, db: Database | None = None):
        self.base_settings = settings or get_settings()
        self.db = db or get_db()
        self._site_locks: dict[str, asyncio.Lock] = {}  # shared.lock: runs against one address take turns
        self.hub = Hub()
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.browser = BrowserManager(self.settings)
        self._gate = _RunGate(lambda: self.settings.max_parallel)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self.contexts: dict[str, RunContext] = {}
        self._waiters: dict[str, asyncio.Future[Any]] = {}
        self._actions_told: dict[str, int] = {}  # run id -> the last user action the agent was told about
        self._changes: dict[str, asyncio.Event] = {}  # run id -> set when its status changes (see wait_for_change)
        self._agent_requests: dict[str, int] = {}  # run id -> requests sent to the agent
        # Pending "how do I sign in?" requests. Kept in memory only: what people type there is never written to
        # disk unless they ask for it to be remembered.
        self._signin_requests: dict[str, dict[str, Any]] = {}
        self._apps: dict[str, asyncio.subprocess.Process] = {}
        self._asset_apps: dict[str, asyncio.subprocess.Process] = {}  # e.g. Vite next to Laravel, started by us
        self._compose: dict[str, tuple[str, list[str]]] = {}  # project id -> (folder, compose files) we started
        self._paused: dict[str, list[str]] = {}  # project id -> other containers we stopped to free a port
        self.api_url = ""  # where the panel and its API answer, once the server runs (the test bar's buttons use it)
        self._before_pause: dict[str, str] = {}  # run id -> its status when it was paused
        self._pauses_told: dict[str, float] = {}  # run id -> the pause the agent was last told about
        self._requests_shown: dict[str, int] = {}  # request id -> how many reports showed it unanswered
        # run id -> secret values given for that run only (run_project/test_website ``secrets``): kept in memory,
        # never in the run's stored options, dropped when the run starts using them.
        self._run_secrets: dict[str, dict[str, str]] = {}
        self._managed: dict[str, dict[str, Any]] = {}  # run id -> an app started from the project file (see app:)
        self.docker = launcher.Docker()
        # Who runs a run: other processes on the same data folder (leanqa run, leanqa mcp) leave it alone.
        self.owner = f"{os.getpid()}:{new_id()}"
        self._stopping = False  # set by shutdown(): runs stopped then are interrupted, not cancelled
        self._sweep_orphans()

    # --- runs left behind by a process that ended -----------------------------------
    @staticmethod
    def _owner_alive(owner: str) -> bool:
        from .serverlock import pid_alive

        pid = owner.split(":", 1)[0] if owner else ""
        if not pid.isdigit():
            return False
        return int(pid) == os.getpid() or pid_alive(int(pid))

    def _sweep_orphans(self) -> None:
        """A run whose process ended can never finish: it is ``interrupted``, keeps what finished, and
        ``resume_run`` runs the rest. Runs of a process that is still alive (another LeanQA on this folder) are
        not touched."""
        marks = ", ".join("?" for _ in ACTIVE)
        for row in self.db.query(f"SELECT id, project_id, owner FROM runs WHERE status IN ({marks})", ACTIVE):
            if self._owner_alive(row.get("owner") or ""):
                continue
            reason = "LeanQA stopped during this run (its process ended)"
            self.db.update("runs", row["id"], {"status": "interrupted", "reason": reason, "error": "",
                                               "finished_at": time.time(),
                                               "summary": self._stored_summary(row["id"], "interrupted")})
            self.db.add_event(row["id"], {"type": "run.status", "run_id": row["id"], "project_id": row["project_id"],
                                          "status": "interrupted", "ts": time.time()})
        # Runs from before "interrupted" existed.
        self.db.execute("UPDATE runs SET status = 'interrupted', reason = CASE WHEN reason = '' THEN error ELSE "
                        "reason END WHERE status = 'error'")
        self.db.execute(f"UPDATE permissions SET status = 'denied' WHERE status = 'pending' AND (run_id = '' OR "
                        f"run_id NOT IN (SELECT id FROM runs WHERE status IN ({marks})))", ACTIVE)
        self.db.execute(f"UPDATE questions SET status = 'expired' WHERE status = 'pending' AND run_id NOT IN "
                        f"(SELECT id FROM runs WHERE status IN ({marks}))", ACTIVE)

    def _stored_summary(self, run_id: str, status: str) -> dict[str, Any]:
        """A run's summary from what it stored, for a run that ended without writing its own."""
        run = self.db.get("runs", run_id) or {}
        if (run.get("summary") or {}).get("scenarios"):
            return {**run["summary"], "status": status}
        results = self.db.query("SELECT status FROM results WHERE run_id = ?", [run_id])
        by_severity: dict[str, int] = {}
        third = 0
        for issue in self.db.query("SELECT severity, details FROM issues WHERE run_id = ?", [run_id]):
            if (issue.get("details") or {}).get("third_party"):
                third += 1
                continue
            by_severity[issue["severity"]] = by_severity.get(issue["severity"], 0) + 1
        usage = self.db.one("SELECT COUNT(*) AS calls, COALESCE(SUM(cached), 0) AS hits, COALESCE(SUM(cost_usd), 0) "
                            "AS cost, COALESCE(SUM(tier = 'agent'), 0) AS agent, COALESCE(SUM(tokens_in), 0) AS ti, "
                            "COALESCE(SUM(tokens_out), 0) AS tout FROM ai_usage WHERE run_id = ?", [run_id]) or {}
        skipped = sum(r["status"] == "skipped" for r in results)
        started = run.get("started_at") or run.get("created_at") or time.time()
        return {"status": status, "partial": True,
                "scenarios": {"total": len(results), "passed": sum(r["status"] == "passed" for r in results),
                              "failed": sum(r["status"] == "failed" for r in results),
                              **({"skipped": skipped} if skipped else {})},
                "issues": {"total": sum(by_severity.values()), "by_severity": by_severity, "by_kind": {},
                           **({"third_party": {"total": third, "by_source": {"other": third}}} if third else {})},
                "pages": 0, "duration_ms": int((time.time() - started) * 1000),
                "ai": {"calls": int(usage.get("calls") or 0), "cached": int(usage.get("hits") or 0),
                       "agent": int(usage.get("agent") or 0), "cost_usd": round(float(usage.get("cost") or 0), 6),
                       "tokens_in": int(usage.get("ti") or 0), "tokens_out": int(usage.get("tout") or 0)}}

    def remaining(self, run_id: str) -> list[dict[str, Any]]:
        """The planned scenarios of a run that have no result yet, in run order."""
        run = self.run(run_id)
        done: dict[str, int] = {}
        for row in self.db.query("SELECT name FROM results WHERE run_id = ? AND status != 'cancelled'", [run_id]):
            done[row["name"]] = done.get(row["name"], 0) + 1
        left = []
        for item in run.get("plan") or []:
            if done.get(item["name"], 0) > 0:
                done[item["name"]] -= 1
            else:
                left.append(item)
        return left

    # --- settings -----------------------------------------------------------
    @property
    def settings(self) -> Settings:
        """Environment settings with the overrides saved from the panel applied on top."""
        overrides: dict[str, Any] = {}
        for row in self.db.query("SELECT key, value FROM kv"):
            caster = EDITABLE_SETTINGS.get(row["key"])
            if caster is bool:
                overrides[row["key"]] = row["value"] == "true"
            elif caster:
                overrides[row["key"]] = caster(row["value"])
        return self.base_settings.model_copy(update=overrides) if overrides else self.base_settings

    def update_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        # Every value is checked and converted before the first one is stored: a call that is refused stores nothing.
        pending: list[tuple[str, str]] = []
        notes: list[str] = []
        for key, value in values.items():
            caster = EDITABLE_SETTINGS.get(key)
            if caster is None:
                continue
            try:
                if key == "ai_mode" and value not in ("off", "minimal", "full"):
                    raise ValueError("ai_mode must be off, minimal or full")
                if caster is bool:
                    flag = _as_bool(key, value)
                    if not isinstance(value, bool):  # a string or 0/1: say how it was read
                        notes.append(f"settings: {key}={value!r} read as {str(flag).lower()}")
                    stored = "true" if flag else "false"
                else:
                    stored = str(caster(value))
            except ValueError as exc:
                if pending:
                    serverlock.log(self.settings.home, f"settings: {key} refused ({exc}); the {len(pending)} earlier "
                                   f"value(s) of this call ({', '.join(k for k, _ in pending)}) were not stored")
                raise
            pending.append((key, stored))
        for key, stored in pending:
            self.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", [key, stored])
        for note in notes:
            serverlock.log(self.settings.home, note)
        self.browser.settings = self.settings
        if "max_parallel" in values:  # runs already waiting see the new limit now, not at the next run
            self._gate.wake()
            serverlock.log(self.settings.home, f"settings: at most {max(1, self.settings.max_parallel)} runs at "
                           f"once now ({self._gate.active} inside, {self._gate.waiting} waiting)")
        return self.settings.public_dict()

    def router(self, settings: Settings | None = None) -> AiRouter:
        return AiRouter(settings or self.settings, self.db)

    # --- projects -----------------------------------------------------------
    def project(self, project_id: str) -> dict[str, Any]:
        project = self.db.get("projects", project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        return project

    def projects(self) -> list[dict[str, Any]]:
        projects = self.db.query("SELECT * FROM projects ORDER BY created_at DESC")
        for project in projects:
            project["last_run"] = self.db.one(
                "SELECT id, status, summary, created_at FROM runs WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
                [project["id"]],
            )
            project["scenario_count"] = (self.db.one(
                "SELECT COUNT(*) AS n FROM scenarios WHERE project_id = ?", [project["id"]]) or {}).get("n", 0)
        return projects

    async def create_project(self, *, path: str = "", base_url: str = "", name: str = "",
                             start_command: str | None = None, settings: dict[str, Any] | None = None,
                             with_outline: bool = True) -> dict[str, Any]:
        """Register a project from a folder, a URL, or both. A folder is analysed immediately."""
        path = str(Path(path).expanduser().resolve()) if path else ""
        if not path and not base_url:
            raise ValueError("give a project folder, a URL, or both")
        self._inside_projects_root(path)
        if path and not Path(path).is_dir():
            raise ValueError(f"folder not found: {path}")
        analysis: dict[str, Any] = {}
        if path:
            analysis = await asyncio.to_thread(analyze_project, path, with_outline=with_outline)
        user_url = bool(base_url)
        if path and not base_url:
            analysis = await self._consult_ai_if_unsure(path, analysis)
        target = self._best_target(analysis)
        if not base_url and target:
            base_url = target["base_url"]
        if start_command is None:
            start_command = target["command"] if target else ""
            if start_command and user_url and (await launcher.probe(base_url.rstrip("/"))).is_app:
                # The app already answers at the URL given: whatever serves it, a command guessed from the files
                # (docker compose for another checkout, say) is not how it runs, so none is kept.
                start_command = ""
                settings = {**(settings or {}), "running_at_connect": True}
        if not name:
            name = Path(path).name if path else (urlsplit(base_url).netloc or base_url)
        project = self.db.insert("projects", {
            "name": name, "path": path, "base_url": base_url.rstrip("/"), "start_command": start_command,
            "settings": {**(settings or {}), "base_url_source": "user" if user_url else "auto"}, "analysis": analysis,
        })
        self.reset_scenarios(project["id"], keep_custom=False)
        return self.project(project["id"])

    def find_project_by_path(self, path: str) -> dict[str, Any] | None:
        folder = str(Path(path).expanduser().resolve())
        return self.db.one("SELECT * FROM projects WHERE path = ? ORDER BY created_at DESC LIMIT 1", [folder])

    def find_project_by_url(self, base_url: str) -> dict[str, Any] | None:
        """The project served at this address that was tested last (several checkouts can share a port)."""
        base = base_url.rstrip("/")
        # A project stored with a path on the address (http://host/shop) is that address too.
        return self.db.one(
            "SELECT p.* FROM projects p LEFT JOIN runs r ON r.project_id = p.id WHERE p.base_url = ? OR "
            "p.base_url LIKE ? GROUP BY p.id ORDER BY p.base_url = ? DESC, MAX(r.created_at) DESC, p.created_at DESC "
            "LIMIT 1", [base, base.replace("%", "") + "/%", base])

    def _nested_project(self, folder: str, base: str) -> dict[str, Any] | None:
        """A project at the same origin whose folder holds ``folder`` or lies inside it (the nearest one)."""
        origin = _origin(base)
        here = Path(folder)
        found: list[tuple[int, dict[str, Any]]] = []
        for row in self.db.query("SELECT * FROM projects WHERE path != ''"):
            if _origin(row.get("base_url") or "") != origin:
                continue
            there = Path(row["path"])
            if there == here:
                continue
            if here.is_relative_to(there) or there.is_relative_to(here):
                found.append((abs(len(here.parts) - len(there.parts)), row))
        return min(found, key=lambda item: item[0])[1] if found else None

    async def bind_project(self, *, path: str = "", base_url: str = "") -> tuple[dict[str, Any], str]:
        """The project for a folder and an address, the folder first. An address that belongs to another folder
        (another checkout served on the same port earlier) does not bind to it: the folder gets its own project, so
        its runs report its own build. Returns the project and a note to show the agent ("" when nothing to say)."""
        folder = str(Path(path).expanduser().resolve()) if path else ""
        base = base_url.rstrip("/")
        project = self.find_project_by_path(folder) if folder else None
        note = ""
        if project is None and folder and base:
            nested = self._nested_project(folder, base)
            if nested is not None:
                # The plugin folder and the repository around it, tested at one address: one app, one project.
                note = (f"{folder} is inside {nested['path']} (or holds it), whose project {nested['id']} "
                        f"({nested['name']}) tests {base}: using that project rather than a second one")
                serverlock.log(self.settings.home, f"bind_project: {note}")
                project = nested
        if project is None and base:
            by_url = self.find_project_by_url(base)
            if by_url is not None and folder and by_url["path"] and by_url["path"] != folder:
                # Said so the agent does not read it as a mismatch: matching is by folder, and checkouts that
                # take turns on one port are normal.
                note = (f"{Path(folder).name} is a new project, matched by its folder ({folder}); {base} was "
                        f"registered for {by_url['name']} ({by_url['path']}) before, which is normal when checkouts "
                        "share a port. Each folder keeps its own project, history and build")
                serverlock.log(self.settings.home, f"bind_project: {note}")
                by_url = None
            if by_url is not None and folder and not by_url["path"]:
                by_url = None  # an address-only project: the folder gets one of its own
            project = by_url
        if project is None:
            project = await self.create_project(path=folder, base_url=base, with_outline=False)
        elif base and base != project["base_url"]:
            project = self.update_project(project["id"], {"base_url": base})
        return project, note

    async def reanalyze(self, project_id: str, *, with_outline: bool = True) -> dict[str, Any]:
        """Read the folder again. Unless the person set the URL themselves, the URL and start command follow."""
        project = self.project(project_id)
        if not project["path"]:
            raise ValueError("this project has no folder to analyse")
        analysis = await asyncio.to_thread(analyze_project, project["path"], with_outline=with_outline)
        settings = project.get("settings") or {}
        values: dict[str, Any] = {}
        if settings.get("base_url_source", "auto") != "user":
            analysis = await self._consult_ai_if_unsure(project["path"], analysis, project_id)
            target = self._best_target(analysis)
            if target:
                values = {"base_url": target["base_url"].rstrip("/"), "start_command": target["command"],
                          "settings": {**settings, "base_url_source": "auto"}}
        analysis["sitemap"] = (project.get("analysis") or {}).get("sitemap", []) if not values or \
            values["base_url"] == project["base_url"] else []
        self.db.update("projects", project_id, {"analysis": analysis, **values})
        self.reset_scenarios(project_id, keep_custom=True)
        return self.project(project_id)

    async def _reanalyze_if_changed(self, ctx: RunContext, project: dict[str, Any]) -> dict[str, Any]:
        """Read the folder again when a source file changed after the stored analysis (a REST route or a page
        added since): routes, tests and the API checks come from it. The address the person set is kept."""
        analysis = project.get("analysis") or {}
        stored = float(analysis.get("code_changed_at") or 0)
        try:
            now = await asyncio.to_thread(code_changed_at, project["path"])
        except Exception as exc:  # an unreadable folder: run with what is stored
            ctx.log(f"could not tell whether the code changed since the analysis ({exc})", "warning")
            return project
        if not now or now <= stored:
            return project
        ctx.log("the code changed since the project was analysed" + (
            f" ({time.strftime('%Y-%m-%d %H:%M', time.localtime(stored))})" if stored else "")
            + ": reading its folder again")
        keep_outline = bool((analysis.get("outline") or {}).get("available"))
        return await self.reanalyze(project["id"], with_outline=keep_outline)

    def _inside_projects_root(self, path: str) -> None:
        """With LEANQA_PROJECTS_ROOT set, a project folder must be the root or inside it (symlinks and .. resolved);
        the folder picker alone is not a fence, the API and the agent tools reach the same calls."""
        root = self.base_settings.projects_root
        if not path or root is None:
            return
        resolved, fence = Path(path).expanduser().resolve(), root.resolve()
        if not resolved.is_relative_to(fence):
            serverlock.log(self.settings.home, f"project folder {str(resolved)[:200]} refused: outside the projects "
                           f"root {fence}")
            raise ValueError(f"project folder {resolved} is outside the projects root {fence}; "
                             "choose a folder inside it")

    def update_project(self, project_id: str, values: dict[str, Any]) -> dict[str, Any]:
        project = self.project(project_id)
        self._inside_projects_root(str(values.get("path") or ""))  # a folder is not changed here, but never accepted
        allowed = {k: v for k, v in values.items() if k in ("name", "base_url", "start_command", "settings")}
        incoming = allowed.get("settings")
        if isinstance(incoming, dict):  # the keys LeanQA reads are checked; a wrong value is refused, not stored
            known = project_settings.clean({k: v for k, v in incoming.items() if k in project_settings.PROJECT_KEYS})
            incoming = {**{k: v for k, v in incoming.items() if k not in known},
                        **{k: v for k, v in known.items() if v is not None}}
            allowed["settings"] = incoming
        if isinstance(incoming, dict) and isinstance(incoming.get("signin"), dict):
            # The panel never receives the stored password, so a save without one keeps it.
            stored = ((project.get("settings") or {}).get("signin") or {})
            signin = {k: v for k, v in incoming["signin"].items() if k != "password_set"}
            if "password" not in signin and stored.get("password"):
                signin["password"] = stored["password"]
            allowed["settings"] = {**incoming, "signin": {k: v for k, v in signin.items() if v}}
        if "base_url" in allowed:
            allowed["base_url"] = str(allowed["base_url"]).rstrip("/")
        changed_target = any(k in allowed and allowed[k] != project.get(k) for k in ("base_url", "start_command"))
        if changed_target:  # a person chose the URL: re-analysis must not overwrite it
            allowed["settings"] = {**(project.get("settings") or {}), **(allowed.get("settings") or {}),
                                   "base_url_source": "user"}
        self.db.update("projects", project_id, allowed)
        return self.project(project_id)

    async def resolve_target(self, project_id: str) -> dict[str, Any]:
        """Ask AI where the app runs, check the answer, and use it when it is better than what is stored."""
        project = self.project(project_id)
        if not project["path"]:
            raise ValueError("this project has no folder to read")
        if (project.get("settings") or {}).get("base_url_source") == "user":
            serverlock.log(self.settings.home, f"resolve_target of {project_id}: the address {project['base_url']} "
                           "was set by the user and is kept")
            raise ValueError(f"the address {project['base_url']} was set by the user and is kept; AI does not "
                             "replace it. Change it with set_project_context(base_url=...) when it is wrong")
        router = self.router()
        if not router.text_enabled:
            raise ValueError("no text model is configured; add one in Settings or set LEANQA_TEXT_MODEL")
        analysis = project.get("analysis") or {}
        current = await launcher.probe(project["base_url"], root_expected=_serves_root(analysis)) \
            if project["base_url"] else None
        problem = "" if current is None or current.is_app else current.describe()
        found = await resolve_with_ai(router, Path(project["path"]), analysis, problem=problem, project_id=project_id)
        if not found:
            raise ValueError("the model gave no usable answer")
        values: dict[str, Any] = {"base_url": found["base_url"],
                                  "settings": {**(project.get("settings") or {}), "base_url_source": "ai"}}
        if found["start_command"]:
            values["start_command"] = found["start_command"]
        analysis = {**analysis, "runtime": {**(analysis.get("runtime") or {}), "ai": found}}
        self.db.update("projects", project_id, {**values, "analysis": analysis})
        return {"project": self.project(project_id), "answer": found}

    @staticmethod
    def _best_target(analysis: dict[str, Any]) -> dict[str, Any] | None:
        ai = (analysis.get("runtime") or {}).get("ai")
        starts = analysis.get("start") or []
        if ai and (not starts or starts[0].get("confidence") == "low"):
            return {"base_url": ai["base_url"], "command": ai["start_command"] or (starts[0]["command"] if starts else "")}
        return starts[0] if starts else None

    async def _consult_ai_if_unsure(self, path: str, analysis: dict[str, Any], project_id: str = "") -> dict[str, Any]:
        """When the files do not say clearly where the app runs, ask the cheapest model once."""
        runtime = analysis.get("runtime") or {}
        if runtime.get("confidence") not in ("low", "none"):
            return analysis
        router = self.router()
        if not router.text_enabled:
            return analysis
        found = await resolve_with_ai(router, Path(path), analysis, project_id=project_id,
                                      problem="the local analysis is not sure where the app runs")
        if found:
            analysis = {**analysis, "runtime": {**runtime, "ai": found}}
        return analysis

    def delete_project(self, project_id: str) -> None:
        for run in self.db.query("SELECT id FROM runs WHERE project_id = ?", [project_id]):
            self.cancel_run(run["id"])
        self.db.delete_project(project_id)

    # --- scenarios ----------------------------------------------------------
    def scenarios(self, project_id: str) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM scenarios WHERE project_id = ? ORDER BY created_at, name", [project_id])

    def reset_scenarios(self, project_id: str, *, keep_custom: bool) -> None:
        """(Re)create generated scenarios. Hand-written, AI and agent scenarios are kept."""
        project = self.project(project_id)
        existing = {(s["source"], s["origin"], s["name"]): s for s in self.scenarios(project_id)}
        if not keep_custom:
            self.db.execute("DELETE FROM scenarios WHERE project_id = ?", [project_id])
            existing = {}
        rejected = {(r["origin"], r["name"]) for r in ((project.get("analysis") or {}).get("tests") or {})
                    .get("rejected") or []}
        for (source, origin, name), row in list(existing.items()):  # an imported test that can no longer be read
            if source == "project-test" and (origin, name) in rejected:
                self.db.delete("scenarios", row["id"])
        base = time.time()
        for offset, item in enumerate(generator.default_scenarios(project.get("analysis") or {})):
            known = existing.get((item["source"], item["origin"], item["name"]))
            if known:
                if item["source"] == "project-test":  # the project's test changed: follow it
                    self.db.update("scenarios", known["id"], {"yaml": item["yaml"]})
                continue
            self.db.insert("scenarios", {**item, "project_id": project_id, "enabled": True,
                                         "created_at": base + offset / 1000})

    def save_scenario(self, project_id: str, yaml_text: str, *, source: str = "manual", scenario_id: str | None = None,
                      enabled: bool | None = None) -> dict[str, Any]:
        scenario = Scenario.from_yaml(yaml_text)  # raises ScenarioError with a readable message
        if scenario_id:
            values: dict[str, Any] = {"name": scenario.name, "yaml": yaml_text}
            if enabled is not None:
                values["enabled"] = enabled
            self.db.update("scenarios", scenario_id, values)
            return self.db.get("scenarios", scenario_id)  # type: ignore[return-value]
        self.project(project_id)
        return self.db.insert("scenarios", {"project_id": project_id, "name": scenario.name, "source": source,
                                            "origin": "", "enabled": True if enabled is None else enabled,
                                            "yaml": yaml_text})

    async def suggest_scenarios(self, project_id: str, goal: str = "") -> list[dict[str, Any]]:
        """Ask the model ladder for flow scenarios and store them (disabled until reviewed is not needed)."""
        project = self.project(project_id)
        router = self.router()
        if not router.text_enabled:
            raise ValueError("no text model is configured; add one in Settings or set LEANQA_TEXT_MODEL")
        scenarios = await generator.plan_with_ai(router, project, goal)
        return [self.save_scenario(project_id, s.to_yaml(), source="ai") for s in scenarios]

    # --- runs -----------------------------------------------------------------
    def run(self, run_id: str) -> dict[str, Any]:
        run = self.db.get("runs", run_id)
        if run is None:
            raise NotFound(f"run {run_id} does not exist")
        return run

    def reclassify_failure(self, run_id: str, scenario: str, cause: str, note: str = "", step: int = 0
                           ) -> dict[str, Any]:
        """Move a finished run's failed scenario to another cause (set_failure_cause). Its step records the move,
        its assertion issue takes the cause's severity, and the run's status is worked out again."""
        from .engine.runner import HARNESS_CAUSES, result_cause

        run = self.run(run_id)
        if run["status"] in ACTIVE:
            raise ValueError(f"run {run_id} is still {run['status']}; reclassify after it finished")
        results = self.db.query("SELECT * FROM results WHERE run_id = ?", [run_id])
        result = next((r for r in results if r["name"] == scenario and r["status"] == "failed"), None)
        if result is None:
            failed = [r["name"] for r in results if r["status"] == "failed"]
            raise ValueError(f"no failed scenario named “{scenario}”" + (f"; failed: {', '.join(failed[:8])}"
                                                                         if failed else "; nothing failed"))
        steps = result.get("steps") or []
        if isinstance(steps, str):
            steps = json.loads(steps)
        record = next((s for s in steps if (s.get("index") == step if step else s.get("status") == "failed")), None)
        if record is None or record.get("status") != "failed":
            raise ValueError(f"step {step} of “{scenario}” did not fail")
        before = str(record.get("cause") or "unclear")
        record["cause"] = cause
        record["reclassified"] = {"from": before, "note": note[:500], "at": time.time()}
        self.db.update("results", result["id"], {"steps": steps})
        for issue in self.db.query("SELECT * FROM issues WHERE run_id = ? AND kind = 'assertion'", [run_id]):
            if f"“{scenario}”" in issue["title"] and issue["severity"] in ("high", "medium") and \
                    issue.get("details", {}).get("source") != "ai":
                severity = "medium" if cause in HARNESS_CAUSES else "high"
                self.db.update("issues", issue["id"], {"severity": severity,
                                                        "details": {**(issue.get("details") or {}), "cause": cause}})
        summary = dict(run.get("summary") or {})
        status = run["status"]
        if status in ("passed", "failed", "incomplete") and summary:
            results = self.db.query("SELECT * FROM results WHERE run_id = ?", [run_id])
            own = [r for r in results if r["status"] == "failed" and r.get("source") != "ai"]
            app = [r for r in own if result_cause(r) not in HARNESS_CAUSES]
            harness = [r["name"] for r in own if result_cause(r) in HARNESS_CAUSES]
            verdicts = dict(summary.get("verdicts") or {})
            # (the audit's own findings only: not third-party or site issues, not a scenario's failure)
            blocking = {"n": audit_blocking(self.db.query(
                "SELECT severity, kind, details FROM issues WHERE run_id = ? AND severity IN ('critical', 'high')",
                [run_id]))}
            unchecked = verdicts.get("scenarios") == "incomplete" and not summary.get("harness_only")
            status = ("failed" if app or summary.get("roles_failed") or int(blocking.get("n") or 0)
                      and verdicts.get("audit") == "failed" else
                      "incomplete" if harness or unchecked or summary.get("requested_not_tested") else "passed")
            verdicts["scenarios"] = "failed" if app else "incomplete" if harness or unchecked else "passed"
            summary.update(status=status, verdicts=verdicts)
            summary.pop("harness_only", None)
            if harness and not app:
                summary["harness_only"] = harness
            self.db.update("runs", run_id, {"status": status, "summary": summary})
        serverlock.log(self.settings.home, f"reclassify {run_id} “{scenario}” step {record.get('index')}: "
                                           f"{before} -> {cause}; run {status}")
        return {"from": before, "step": record.get("index"), "status": status}

    def run_detail(self, run_id: str) -> dict[str, Any]:
        run = self.run(run_id)
        run["results"] = self.db.query("SELECT * FROM results WHERE run_id = ?", [run_id])
        run["issues"] = self.db.query(
            "SELECT * FROM issues WHERE run_id = ? ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
            "WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, created_at", [run_id])
        for issue in run["issues"]:
            issue["origin"] = issue_origin(issue)
            issue["third_party"] = issue["origin"] == "third_party"
        run["questions"] = self.db.query("SELECT * FROM questions WHERE run_id = ? AND status = 'pending'", [run_id])
        run["permissions"] = self.db.query("SELECT * FROM permissions WHERE run_id = ? AND status = 'pending'", [run_id])
        run["signin_requests"] = self.signin_requests(run_id)
        run["project"] = self.db.one("SELECT id, name, base_url FROM projects WHERE id = ?", [run["project_id"]])
        run["progress"] = self.progress(run_id, run)
        ctx = self.contexts.get(run_id)
        run["paused"] = dict(ctx.paused) if ctx is not None and ctx.paused else None
        return run

    def run_screenshots(self, run_id: str, run: dict[str, Any] | None = None) -> list[dict[str, str]]:
        """Every image the run saved, each with what it shows and its full path: the step that took it (a
        screenshot step, or a failure), else the issue it belongs to, else its file name. Steps first, in order."""
        folder = self.settings.artifacts_dir / run_id
        if not folder.is_dir():
            return []
        run = run or self.run_detail(run_id)
        named: dict[str, tuple[str, str]] = {}  # file name -> (name, source)
        for result in run.get("results") or []:
            for step in result.get("steps") or []:
                shot = isinstance(step, dict) and step.get("screenshot")
                if shot:
                    kind = "step" if step.get("status") != "failed" else "failure"
                    named.setdefault(Path(shot).name, (f"{result['name']}, step {step.get('index')}: "
                                                       f"{step.get('label', '')}"[:160], kind))
        for issue in run.get("issues") or []:
            if issue.get("screenshot"):
                named.setdefault(Path(issue["screenshot"]).name, (issue["title"][:160], "issue"))
        out, rest = [], []
        for file in sorted(folder.iterdir(), key=lambda f: f.stat().st_mtime):
            if file.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            name, source = named.get(file.name, (file.stem, "file"))
            (out if source in ("step", "failure") else rest).append({"name": name, "path": str(file),
                                                                     "source": source})
        return out + rest

    def run_issues(self, run_id: str, min_severity: str = "", role: str = "", origin: str = "") -> dict[str, Any]:
        """A run's issues in a stable, machine-readable shape (GET /api/runs/{id}/issues): ``id`` is the reference
        the reports show (#...), stable across runs; ``selector`` the first affected element; ``role`` the role the
        issue was found as; ``evidence`` what proves it. A field with nothing to say (no selector, signed out, no
        screenshot) is left out, never sent as "" or null."""
        run = self.run(run_id)  # NotFound for an unknown run
        order = ["critical", "high", "medium", "low", "info"]
        if min_severity and min_severity not in order:
            raise ValueError(f"min_severity must be one of {', '.join(order)}")
        floor = order.index(min_severity) if min_severity else len(order) - 1
        rows = self.db.query("SELECT * FROM issues WHERE run_id = ? ORDER BY created_at", [run_id])
        out = []
        for row in rows:
            details = row.get("details") or {}
            roles = [str(r) for r in details.get("roles") or []]
            item_origin = issue_origin(row)
            if order.index(row["severity"]) > floor or (role and role not in roles) or \
                    (origin and item_origin != origin):
                continue
            selectors = [str(s) for s in details.get("elements") or []]
            if details.get("selector") and details["selector"] not in selectors:
                selectors.insert(0, str(details["selector"]))
            evidence = {k: v for k, v in details.items()
                        if k in ("html", "resource", "status", "form", "payload", "link", "missing", "metrics",
                                 "step", "healed", "occurrences", "viewport", "ratio", "after_step", "pages",
                                 "covered_by", "control", "fields", "endpoint", "controls", "call_log")}
            evidence["description"] = row["description"]
            if row.get("screenshot"):
                evidence["screenshot"] = f"/artifacts/{row['screenshot']}"
            out.append(_without_empty({
                "id": f"#{row['ref']}" if row.get("ref") else row["id"], "row_id": row["id"],
                "severity": row["severity"], "rule": row.get("rule") or "", "kind": row["kind"],
                "title": row["title"], "url": row["url"], "selector": selectors[0] if selectors else "",
                "selectors": selectors, "role": roles[0] if roles else "", "roles": roles, "origin": item_origin,
                "status": row.get("status") or "open", "scenario": row.get("scenario") or "",
                # what get_issue prints, at the top level too: the explanation, where in the run, the screenshot
                "message": row["description"], "step": details.get("step"),
                "after_step": details.get("after_step") or "", "occurrences": int(details.get("occurrences") or 1),
                "screenshot": f"/artifacts/{row['screenshot']}" if row.get("screenshot") else "",
                "screenshot_file": str(self.settings.artifacts_dir / row["screenshot"]) if row.get("screenshot")
                else "",
                "evidence": _without_empty(evidence),
                # Other plugins', the theme's or trackers' issues keep their severity, but never count toward
                # the run's result: said on each, so a high from a tracker is not read as the project's.
                **({"counted": False, "not_counted_because": "third party (not this project's code)"
                    if item_origin == "third_party" else "the site as a whole (server, headers)"}
                   if item_origin != "own" else {}),
            }))
        rank = {"own": 0, "site": 1, "third_party": 2}
        out.sort(key=lambda i: (rank.get(i.get("origin") or "own", 0), order.index(i["severity"])))
        by_origin = {o: sum(1 for i in out if (i.get("origin") or "own") == o) for o in rank}
        return {"run_id": run_id, "status": run["status"], "count": len(out),
                "by_origin": {o: n for o, n in by_origin.items() if n}, "issues": out}

    def progress(self, run_id: str, run: dict[str, Any] | None = None) -> dict[str, Any]:
        """How far a run is and how long it will still take (see engine.progress)."""
        ctx = self.contexts.get(run_id)
        if ctx is not None:
            return ctx.progress.snapshot()
        run = run or self.run(run_id)
        total = len((run.get("options") or {}).get("scenarios") or [])
        finished = run["status"] not in ACTIVE
        elapsed = ((run.get("finished_at") or time.time()) - run["started_at"]) if run.get("started_at") else 0.0
        summary = run.get("summary") or {}
        if summary.get("active_ms") is not None:  # testing time; older runs only have the wall time
            elapsed = summary["active_ms"] / 1000
        return {"percent": 100 if finished else 0, "phase": "done" if finished else run["status"], "scenario": "",
                "scenario_index": total if finished else 0, "scenario_total": total, "step_index": 0,
                "step_total": 0, "elapsed_s": round(elapsed, 1), "eta_s": 0.0 if finished else None,
                "waited_s": round((summary.get("waited_ms") or 0) / 1000, 1), "waiting_for": ""}

    async def wait_for_change(self, run_id: str, timeout: float) -> None:
        """Sleep until the run's status changes (a request, a pause, the end) or ``timeout`` passes. No polling:
        an agent holding a wait_run call open costs nothing while the run works."""
        event = self._changes.setdefault(run_id, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), max(0.0, timeout))
        except TimeoutError:
            pass

    def _changed(self, run_id: str) -> None:
        event = self._changes.pop(run_id, None)
        if event is not None:
            event.set()

    async def start_run(self, project_id: str, *, scenario_ids: list[str] | None = None,
                        scenarios: list[Scenario] | None = None, options: dict[str, Any] | None = None,
                        secrets: dict[str, str] | None = None) -> dict[str, Any]:
        """Queue a run. ``scenarios`` are ad-hoc (not stored); otherwise the project's enabled ones run.
        ``secrets`` (NAME -> value) exist for this run only, in memory: see leanqa.secrets."""
        project = self.project(project_id)
        options = dict(options or {})
        options.pop("secrets", None)  # never stored with the run
        for_file, for_run = projectfile.split_settings(options.pop("settings", None))
        if for_run:
            options["project_settings"] = for_run  # this run only, over the project's own values
        stored = (project.get("settings") or {}).get("project_file") or {}
        if stored:  # leanqa.yml blocks saved with update_project_settings: over the file, under the run's settings
            serverlock.log(self.settings.home, f"run of {project_id}: project file blocks from the project's "
                           f"settings: {', '.join(stored)}")
            for_file = projectfile._merge(stored, for_file)
        spec = projectfile.resolve(project.get("path") or "", for_file or None)
        if spec is not None:
            options["spec"] = {**spec.model_dump(), "source": spec.source}
        managed = spec is not None and spec.app is not None and bool(spec.app.start)
        if not project["base_url"] and not managed:
            raise ValueError("the project has no URL yet; set its base URL first, or declare app.start in leanqa.yml")
        items: list[tuple[str, str, Scenario]] = []
        scope = options.get("scope")
        if scope:
            from .scenarios import scope as scoping

            known, unknown = scoping.split_checks(scope.get("checks"))  # raises when no name is known
            ignored = list(dict.fromkeys([*(scope.get("ignored") or []), *unknown]))
            scope = {"paths": scoping.clean_paths(scope.get("paths")), "checks": known,
                     "selector": str(scope.get("selector") or "").strip(),
                     "follow_links": bool(scope.get("follow_links")),
                     **({"start": str(scope["start"])} if scope.get("start") else {}),
                     **({"ignored": ignored} if ignored else {})}
            if unknown:
                serverlock.log(self.settings.home, f"run of {project_id}: unknown checks left out: {unknown}")
            options["scope"] = scope
            if not scenarios and not scenario_ids and not scoping.scenarios_only(scope["checks"]):
                # saved or given scenarios run as they are, kept inside the scope; checks "none" runs the saved ones
                scenarios = scoping.scenarios_for_scope(scope["paths"], scope["checks"],
                                                        follow_links=scope["follow_links"],
                                                        selector=scope["selector"], start=scope.get("start", ""))
            elif scenarios and any("scope" in s.tags for s in scenarios):
                serverlock.log(self.settings.home, f"run of {project_id}: the scope's own scenarios came with the "
                               "given ones (a journey planned inside the paths); nothing added beside them")
            elif scenarios and not scoping.scenarios_only(scope["checks"]):
                beside = scoping.checks_beside_scenarios(scope["paths"], scope["checks"],
                                                         start=scope.get("start", ""), scenarios=scenarios)
                if beside:
                    serverlock.log(self.settings.home, f"run of {project_id}: added “{beside[0].name}” beside "
                                   "the given scenarios (those checks only run as their own step)")
                    for path, codes in scoping.expected_statuses(scenarios).items():
                        serverlock.log(self.settings.home, f"run of {project_id}: “{beside[0].name}” opens {path} "
                                       f"expecting HTTP {' or '.join(map(str, codes))}, as the given scenarios do")
                    scenarios = [*scenarios, *beside]
        if scenarios:
            items = [("", "agent" if (options or {}).get("agent") else "adhoc", s) for s in scenarios]
        else:
            rows = self.scenarios(project_id)
            rows = [r for r in rows if r["id"] in scenario_ids] if scenario_ids else [r for r in rows if r["enabled"]]
            for row in rows:
                try:
                    items.append((row["id"], row["source"], Scenario.from_yaml(row["yaml"])))
                except ScenarioError:
                    continue
        # The caller's own scenarios are kept as given; a plan LeanQA wrote itself gives way to the changed pages.
        items = self._focus_on_changes(project, items, options,
                                       keep=bool(scenarios) and not options.pop("planned_only", False))
        if not items:
            raise ValueError("there is nothing to run: no enabled scenarios")
        items = [(sid, source, row) for sid, source, s in items for row in s.expand_rows()]  # each: one per row
        items = expand_for_roles(items, spec)
        options["scenarios"] = [s.name for _, _, s in items]
        if scope:  # the SCOPE line names the caller's own scenarios next to the checks
            own = sum("scope" not in s.tags for _, _, s in items)
            options["scope"]["scenarios"] = own
            serverlock.log(self.settings.home, f"run of {project_id}: scope with {own} own scenario row(s), checks "
                           f"{', '.join(options['scope']['checks'])}")
        # What LeanQA added (goal packs, a scope's crawl, changed pages) is counted apart from the caller's own.
        added = [s.name for _, _, s in items if ADDED_TAGS & set(s.tags)]
        if added and len(added) < len(items):
            options["added"] = added
        plan = [{"id": sid, "source": source, "name": s.name, "yaml": s.to_yaml()} for sid, source, s in items]
        run = self.db.insert("runs", {"project_id": project_id, "status": "queued", "options": options,
                                      "owner": self.owner, "plan": plan})
        if secrets:
            self._run_secrets[run["id"]] = {str(k): str(v) for k, v in secrets.items() if v is not None}
        self._publish_status(run["id"], project_id, "queued")
        self._tasks[run["id"]] = asyncio.create_task(self._run_task(run["id"], project, items, options))
        return self.run(run["id"])

    async def start_load_test(self, project_id: str, load: dict[str, Any] | None = None, *, profile: str = "",
                              settings: Any = None, user_confirmed: bool = False,
                              secrets: dict[str, str] | None = None) -> dict[str, Any]:
        """Queue a load test as a run. ``load`` holds LoadSpec fields; ``profile`` names one of leanqa.yml's
        load.profiles (``load`` values win over it). Raises LoadRefused when it may not run as asked."""
        from .load.model import LoadSpec
        from .load.run import check_allowed

        project = self.project(project_id)
        spec_file = projectfile.resolve(project.get("path") or "", settings)
        section = spec_file.load if spec_file is not None else None
        raw: dict[str, Any] = {}
        if profile:
            if section is None or profile not in section.profiles:
                known = ", ".join(section.profiles) if section is not None and section.profiles else "none"
                raise ValueError(f"no load profile “{profile}” in leanqa.yml (load.profiles: {known})")
            raw = section.profiles[profile].model_dump(exclude_defaults=True)
        raw.update({k: v for k, v in (load or {}).items() if v not in (None, "", [], {}, 0)})
        try:
            spec = LoadSpec.model_validate(raw)
        except Exception as exc:
            raise ValueError(f"load test settings: {str(exc).splitlines()[0]}; see get_load_test_format") from None
        managed = spec_file is not None and spec_file.app is not None and bool(spec_file.app.start)
        if not project["base_url"] and not managed:
            raise ValueError("the project has no URL yet; set its base URL first, or declare app.start in leanqa.yml")
        check_allowed(project["base_url"] or "http://127.0.0.1/", spec, section.allow_hosts if section else [],
                      confirmed=user_confirmed, writes_ok=user_confirmed)
        options: dict[str, Any] = {"kind": "load", "load": spec.model_dump(), "agent": True,
                                   "scenarios": [f"Load test ({spec.kind})"]}
        if spec_file is not None:
            options["spec"] = {**spec_file.model_dump(), "source": spec_file.source}
        run = self.db.insert("runs", {"project_id": project_id, "status": "queued", "options": options,
                                      "owner": self.owner})
        if secrets:
            self._run_secrets[run["id"]] = {str(k): str(v) for k, v in secrets.items() if v is not None}
        self._publish_status(run["id"], project_id, "queued")
        self._tasks[run["id"]] = asyncio.create_task(self._run_task(run["id"], project, [], options))
        return self.run(run["id"])

    def load_stats(self, run_id: str) -> dict[str, Any]:
        """The live numbers of a load test that runs, or its result once it ended."""
        run = self.run(run_id)
        if (run.get("options") or {}).get("kind") != "load":
            raise ValueError(f"run {run_id} is not a load test")
        ctx = self.contexts.get(run_id)
        if ctx is not None and ctx.load_test is not None:
            return {"status": run["status"], "live": ctx.load_test.live(),
                    "timeline": ctx.load_test.metrics.timeline(), "plan": [s.model_dump() for s in ctx.load_test.stages],
                    "changes": ctx.load_test.controls.changes}
        if ctx is not None and run["status"] in ACTIVE:
            return {"status": run["status"], "live": ctx.load_live or None}
        return {"status": run["status"], "result": (run.get("summary") or {}).get("load")}

    def adjust_load(self, run_id: str, *, by: str = "agent", **changes: Any) -> dict[str, Any]:
        """Change a load test while it runs: users (fixed count; -1 back to the plan), rps (0: no cap), extend_s,
        next_stage."""
        ctx = self.contexts.get(run_id)
        if ctx is None or ctx.load_test is None:
            raise ValueError(f"run {run_id} is not a load test that is running now")
        settings = self.settings
        planned_s = sum(stage.duration_s for stage in ctx.load_test.stages)
        change = ctx.load_test.controls.apply(max_users=settings.load_max_users,
                                              max_total_s=settings.load_max_duration_s, planned_s=planned_s, **changes)
        if "extend_s_asked" in change:
            ctx.log(f"load test: extension of {change['extend_s_asked']} s cut to {change['extend_s']} s, because "
                    f"the plan ({round(planned_s)} s) and extensions together may not pass "
                    f"load_max_duration_s ({round(settings.load_max_duration_s)} s)")
        detail = ", ".join(f"{k}={v}" for k, v in change.items() if k != "at")
        if by == "agent":
            ctx.log(f"the agent changed the load test: {detail}")
        else:  # a person, in the panel: the agent that started the run is told
            ctx.user_action("load_adjusted", by, detail, "the load from here on follows the new values")
        return change

    def _focus_on_changes(self, project: dict[str, Any], items: list[tuple[str, str, Scenario]],
                          options: dict[str, Any], *, keep: bool) -> list[tuple[str, str, Scenario]]:
        """``changed_files`` (e.g. ``git diff --name-only``) and ``routes``: test those pages first, or only them
        with ``only_changed``. Files that map to no page (a layout, a stylesheet) make it a full run."""
        changed = [str(f).strip() for f in options.get("changed_files") or [] if str(f).strip()]
        routes = [str(r).strip() for r in options.get("routes") or [] if str(r).strip().startswith("/")]
        if not changed and not routes:
            return items
        from .analyzer.impact import routes_for_files

        paths, unmapped = routes_for_files(project.get("path") or "", project.get("analysis") or {}, changed)
        paths = list(dict.fromkeys([*routes, *paths]))
        options["priority_paths"] = paths
        options["impact"] = {"files": len(changed), "paths": paths[:50], "unmapped": unmapped[:20]}
        if not options.get("only_changed") or not paths or unmapped or keep:
            return items
        crawl = {"start": paths, "max_pages": len(paths) + 2, "depth": 0, "use_routes": False}
        serverlock.log(self.settings.home, f"run of {project['id']}: only_changed, so only the {len(paths)} page(s) "
                       f"the changed files map to are tested: {', '.join(paths[:8])}")
        focused = [
            Scenario.from_dict({"name": "Changed pages", "tags": ["changed"], "steps": [{"crawl": crawl}, {"fuzz_forms": {"max_forms": 4}}]}),
            Scenario.from_dict({"name": "Changed pages on a phone", "viewport": "mobile", "tags": ["changed"],
                                "steps": [{"crawl": {**crawl, "interact": False}}]}),
        ]
        return [("", "agent", s) for s in focused]

    def pause_run(self, run_id: str, by: str = "user", reason: str = "") -> dict[str, Any]:
        """Hold a run at its next checkpoint until ``resume_run`` or ``cancel_run``. ``by``: "user:bar",
        "user:panel", "agent", ..."""
        ctx = self.contexts.get(run_id)
        if ctx is None:
            raise NotFound(f"run {run_id} is not running")
        return ctx.request_pause(by, reason)

    def active_runs(self) -> list[dict[str, Any]]:
        """Runs that are not finished: what a restart of the server would interrupt."""
        marks = ", ".join("?" for _ in ACTIVE)
        return self.db.query(f"SELECT id, project_id, status FROM runs WHERE status IN ({marks})", list(ACTIVE))

    def resume_after_restart(self) -> list[str]:
        """Run on the runs this server's last stop interrupted (not a crash, not a load test), when they stopped
        recently and need no secret that only the stopped process had. Returns the ids resumed."""
        from . import serverlock

        limit = int(getattr(self.settings, "resume_after_restart_s", 0) or 0)
        if limit <= 0:
            return []
        resumed: list[str] = []
        rows = self.db.query("SELECT id FROM runs WHERE status = 'interrupted' AND reason = ? AND finished_at > ?",
                             [SERVER_STOPPED, time.time() - limit])
        for row in rows:
            run = self.run(row["id"])
            if (run.get("options") or {}).get("kind") == "load":
                continue
            if any("${" in str(item.get("yaml") or "") for item in self.remaining(row["id"])):
                serverlock.log(self.settings.home, f"run {row['id']} not resumed after the restart: its scenarios "
                               "use secrets given at its start; resume_run(run_id, secrets=...) runs it on")
                continue
            try:
                if self.resume_run(row["id"], by="server restart"):
                    resumed.append(row["id"])
                    self.db.add_event(row["id"], {"type": "log", "level": "warning", "ts": time.time(),
                                                  "message": "the server restarted during this run: running on "
                                                             "from where it stopped"})
            except (NotFound, ValueError) as exc:
                serverlock.log(self.settings.home, f"run {row['id']} not resumed after the restart: {exc}")
        if resumed:
            serverlock.log(self.settings.home, f"resumed after the restart: {', '.join(resumed)}")
        return resumed

    def resume_run(self, run_id: str, by: str = "user", secrets: dict[str, str] | None = None) -> bool:
        """Continue a paused run, or run what is left of an interrupted one (in the same run, keeping what
        finished). Returns False when there is nothing to resume."""
        ctx = self.contexts.get(run_id)
        if ctx is not None:
            return ctx.resume(by)
        run = self.run(run_id)
        if run["status"] != "interrupted":
            if run["status"] in ACTIVE:
                raise NotFound(f"run {run_id} is run by another LeanQA process; resume it there")
            return False
        options = dict(run.get("options") or {})
        if options.get("kind") == "load":
            raise ValueError("a load test cannot be resumed; start it again")
        left = self.remaining(run_id)
        if not left:
            return False
        items = [(item.get("id") or "", item.get("source") or "agent", Scenario.from_yaml(item["yaml"]))
                 for item in left]
        project = self.project(run["project_id"])
        options["resumed"] = int(options.get("resumed") or 0) + 1
        self.db.execute("DELETE FROM results WHERE run_id = ? AND status = 'cancelled'", [run_id])
        self.db.update("runs", run_id, {"status": "queued", "owner": self.owner, "options": options, "reason": "",
                                        "error": "", "finished_at": None})
        if secrets:
            self._run_secrets[run_id] = {str(k): str(v) for k, v in secrets.items() if v is not None}
        self._publish_status(run_id, run["project_id"], "queued")
        self._tasks[run_id] = asyncio.create_task(self._run_task(run_id, project, items, options))
        return True

    def note_user_action(self, run_id: str, kind: str, by: str, detail: str = "", effect: str = "") -> None:
        """A person did something about a run from outside it (the panel): kept with the run's other actions."""
        ctx = self.contexts.get(run_id or "")
        if ctx is not None:
            ctx.user_action(kind, by, detail, effect)

    def note_user_action_for_project(self, project_id: str, kind: str, by: str, detail: str = "",
                                     effect: str = "") -> None:
        for ctx in list(self.contexts.values()):
            if ctx.project.get("id") == project_id and not ctx.cancelled.is_set():
                ctx.user_action(kind, by, detail, effect)

    def user_actions(self, run_id: str) -> list[dict[str, Any]]:
        """What people did during the run, in order: live while it runs, from its summary afterwards."""
        ctx = self.contexts.get(run_id)
        if ctx is not None:
            return list(ctx.user_actions)
        run = self.db.get("runs", run_id) or {}
        return list((run.get("summary") or {}).get("user_actions") or [])

    def untold_user_actions(self, run_id: str) -> list[dict[str, Any]]:
        told = self._actions_told.get(run_id, 0)
        return [a for a in self.user_actions(run_id) if a.get("n", 0) > told]

    def user_actions_told(self, run_id: str) -> None:
        actions = self.user_actions(run_id)
        if actions:
            self._actions_told[run_id] = max(a.get("n", 0) for a in actions)

    def request_shown(self, request_id: str) -> int:
        """Count one more report showing this request unanswered; the count so far (1 the first time). An answer
        that failed the tool's own checks never reaches the run, so this is how the next report knows."""
        self._requests_shown[request_id] = self._requests_shown.get(request_id, 0) + 1
        return self._requests_shown[request_id]

    def pause_told(self, run_id: str, pause: dict[str, Any]) -> None:
        """The agent has been told about this pause (it is told once, not on every wait)."""
        self._pauses_told[run_id] = float(pause.get("at") or 0)

    def pause_was_told(self, run_id: str) -> bool:
        ctx = self.contexts.get(run_id)
        if ctx is None or not ctx.paused:
            return True
        return self._pauses_told.get(run_id) == float(ctx.paused.get("at") or 0)

    def _on_pause(self, run_id: str, project_id: str, info: dict[str, Any] | None) -> None:
        if info is not None:
            status = self.run(run_id)["status"]
            self._before_pause[run_id] = status if status != "paused" else "running"
            self._set_status(run_id, project_id, "paused")
            self.hub.publish({"type": "run.paused", "run_id": run_id, "project_id": project_id, "pause": info,
                              "ts": time.time()})
        else:
            self._set_status(run_id, project_id, self._before_pause.pop(run_id, "running"))
            self.hub.publish({"type": "run.resumed", "run_id": run_id, "project_id": project_id, "ts": time.time()})

    def cancel_run(self, run_id: str, by: str = "agent") -> None:
        ctx = self.contexts.get(run_id)
        if ctx is not None:
            if not ctx.cancelled.is_set():
                ctx.stopped_by = by
                ctx.stop_info = {"by": by, "at": time.time(), "progress": ctx.progress.snapshot(),
                                 "scenario": ctx.scenario}
                ctx.log(f"cancelled by {by}", "warning")
                if by.startswith("user"):
                    ctx.user_action("cancelled", by, "", "the run stopped: the results cover only what ran before; "
                                    "the rest was not tested")
            ctx.cancelled.set()
        for key, waiter in list(self._waiters.items()):
            if key.startswith(run_id + ":") and not waiter.done():
                waiter.set_result(None)
        task = self._tasks.get(run_id)
        run = self.db.get("runs", run_id)
        if run and run["status"] in ("queued", "starting") and task and not task.done():
            task.cancel()

    async def wait_run(self, run_id: str, timeout: float | None = None) -> dict[str, Any]:
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout)
            except (TimeoutError, asyncio.CancelledError):
                pass
        return self.run(run_id)

    def _overhead(self, project_id: str) -> dict[str, float]:
        """The usual time a run of this project takes to start and to finish around its scenarios (the median of
        its last 10 finished runs that measured it): part of the time-left estimate the agent's wait hint uses."""
        rows = self.db.query("SELECT summary FROM runs WHERE project_id = ? AND finished_at IS NOT NULL "
                             "ORDER BY created_at DESC LIMIT 10", [project_id])
        out: dict[str, float] = {}
        for key in ("before_s", "after_s"):
            values = sorted(float(t[key]) for r in rows if isinstance(t := (r.get("summary") or {}).get("timing"), dict)
                            and isinstance(t.get(key), int | float))
            if values:
                out[key] = values[len(values) // 2]
        return out

    def _durations(self, project_id: str) -> dict[str, float]:
        """Scenario name -> seconds it took in the project's recent runs: the basis of the time-left estimate."""
        rows = self.db.query(
            "SELECT r.name, AVG(r.duration_ms) AS ms FROM results r JOIN runs ON runs.id = r.run_id "
            "WHERE runs.project_id = ? AND r.status IN ('passed', 'failed') "
            "AND runs.created_at > ? GROUP BY r.name", [project_id, time.time() - 30 * 86400])
        return {row["name"]: float(row["ms"]) / 1000 for row in rows if row["ms"]}

    async def _refresh_data_hints(self, ctx: RunContext, project: dict[str, Any]) -> dict[str, Any]:
        """Read the test data in the project's code again (seeders, fixed codes, test values, validation rules): it
        is cheap and keeps up with seeders that changed since the project was analysed."""
        path = project.get("path") or ""
        if not path or not Path(path).expanduser().is_dir():
            return project
        try:
            root = Path(path).expanduser().resolve()
            data = await asyncio.to_thread(lambda: find_data(root, list(walk(root))))
        except Exception:
            return project
        analysis = {**(project.get("analysis") or {}), "data": data}
        self.db.update("projects", project["id"], {"analysis": analysis})
        found = [f"{len(data['accounts'])} accounts"] if data["accounts"] else []
        if data["otp"]:
            found.append("a fixed verification code")
        if data["rules"]:
            found.append(f"validation rules for {len(data['rules'])} fields")
        if found:
            ctx.log("test data found in the project's code: " + ", ".join(found))
        return {**project, "analysis": analysis}

    def _publish_status(self, run_id: str, project_id: str, status: str, **extra: Any) -> None:
        event = {"type": "run.status", "run_id": run_id, "project_id": project_id, "status": status,
                 "ts": time.time(), **extra}
        self.db.add_event(run_id, event)
        self.hub.publish(event)
        self._changed(run_id)

    def _set_status(self, run_id: str, project_id: str, status: str, **values: Any) -> None:
        ctx = self.contexts.get(run_id)
        if ctx is not None:  # time spent waiting for a person or the agent is not counted as work
            if status in WAIT_REASONS:
                ctx.progress.pause(WAIT_REASONS[status])
            else:
                ended = ctx.progress.resume()
                if ended is not None and ended[0] > 1:
                    ctx.log(f"waited {ended[0]:.0f}s for {ended[1] or 'an answer'}; not counted as testing time")
                if status in PROGRESS_PHASES:
                    ctx.progress.set_phase(PROGRESS_PHASES[status])
        self.db.update("runs", run_id, {"status": status, **values})
        self._publish_status(run_id, project_id, status,
                             **{k: v for k, v in values.items() if k in ("summary", "error", "reason")})

    async def _run_task(self, run_id: str, project: dict[str, Any], items: list[tuple[str, str, Scenario]],
                        options: dict[str, Any]) -> None:
        settings = project_settings.apply_overrides(
            self.settings, {**(project.get("settings") or {}), **(options.get("project_settings") or {})})
        overrides = {k: options[k] for k in ("ai_mode", "headless") if options.get(k) is not None}
        if options.get("agent") and not (project.get("settings") or {}).get("agent_max_questions") and \
                not AiRouter(settings, self.db).text_enabled:
            overrides["agent_max_questions"] = max(settings.agent_max_questions, NO_MODEL_AGENT_QUESTIONS)
        if overrides:
            settings = settings.model_copy(update=overrides)
        project_id = project["id"]
        router = self.router(settings)
        ctx = RunContext(
            run_id=run_id, project=project, settings=settings, db=self.db, emit=self.hub.publish,
            ask_permission=lambda kind, detail: self.ask_permission(project_id, run_id, kind, detail,
                                                                    auto=bool(options.get("auto_approve"))),
            ai=router, options=options,
            ask_credentials=lambda url, fields, note: self.ask_credentials(project_id, run_id, url, fields, note),
            ask_agent=lambda kind, question, **extra: self.request_agent(run_id, project_id, kind, question, **extra),
            progress=Progress([(s.name, [step.action for step in s.steps]) for _, _, s in items]
                              if options.get("kind") != "load" else [("Load test", ["load"])],
                              history=self._durations(project_id), overhead=self._overhead(project_id)),
        )
        for other in self.contexts.values():  # runs against the same app load it at the same time
            if _origin_of(other.base_url) == _origin_of(ctx.base_url):
                other.concurrent += 1
                ctx.concurrent += 1
        self.contexts[run_id] = ctx
        ctx.on_pause = lambda info: self._on_pause(run_id, project_id, info)
        ctx.on_user_action = lambda _item: self._changed(run_id)
        ctx.api_url = self.api_url
        if options.get("agent") and settings.agent_help:
            router.agent_askers[run_id] = lambda purpose, question: self.ask_agent(run_id, project_id, purpose, question)
            router.look_askers[run_id] = lambda purpose, question, image: self.request_agent(
                run_id, project_id, "look", f"{question}\n\nScreenshot: {image}",
                payload={"screenshot": image}, purpose=purpose)
        started_app = False
        held_before = self._holds(project_id)
        given = self._run_secrets.pop(run_id, {})
        try:
            ctx.spec = projectfile.from_options(options)
            ctx.secret_store = self._secrets_for(ctx, project, given)
            if not self._gate.has_room():
                ctx.log(f"waiting for a free slot: {self._gate.active} run(s) going, at most "
                        f"{max(1, self.settings.max_parallel)} at once")
            async with self._gate:
                self._set_status(run_id, project_id, "starting", started_at=time.time())
                if ctx.spec is not None:
                    ctx.log(f"project file: {ctx.spec.source}" + (" (unattended)" if ctx.spec.unattended else ""))
                    if ctx.spec.unattended:
                        router.agent_askers.pop(run_id, None)
                        router.look_askers.pop(run_id, None)
                if project.get("path") and "runtime" not in (project.get("analysis") or {}) and \
                        (project.get("settings") or {}).get("base_url_source", "auto") != "user":
                    ctx.log("this project was analysed by an older version: reading its folder again")
                    ctx.project = project = await self.reanalyze(project_id, with_outline=False)
                    ctx.log(f"the app is expected at {project['base_url']}"
                            + (f" (`{project['start_command']}`)" if project["start_command"] else ""))
                elif project.get("path"):
                    project = await self._reanalyze_if_changed(ctx, project)
                    ctx.project = project
                ctx.project = project = await self._refresh_data_hints(ctx, project)
                if options.get("kind") != "load":  # a load test submits no form and signs in only as `role`
                    await self._decide_upfront(ctx)
                started_app = await self._ensure_app(ctx)
                started_app = await self._ensure_assets(ctx, started_app) or started_app
                if ctx.spec is not None and ctx.spec.network.block_external:
                    # the app's other hosts (also_hosts) are the app too
                    ctx.guard = NetworkGuard(ctx.base_url, [*ctx.spec.network.allow,
                                                            *(urlsplit(u).hostname or "" for u in ctx.spec.also_hosts)])
                self._set_status(run_id, project_id, "running")
                if options.get("kind") == "load":
                    from .load.run import execute_load

                    summary = await execute_load(ctx, self.browser)
                else:
                    from .engine import shared

                    earlier = self._earlier_results(ctx) if options.get("resumed") else []
                    summary = await shared.around_run(
                        ctx, self._site_locks, lambda: execute_run(ctx, items, self.browser, earlier=earlier),
                        _origin_of(ctx.base_url))
                if self._stopping and summary["status"] == "cancelled":
                    self._interrupted(ctx, SERVER_STOPPED)
                else:
                    self._set_status(run_id, project_id, summary["status"], summary=summary, finished_at=time.time())
        except asyncio.CancelledError:
            if self._stopping:
                self._interrupted(ctx, SERVER_STOPPED)
            else:
                self._set_status(run_id, project_id, "cancelled", finished_at=time.time(),
                                 summary=self._stored_summary(run_id, "cancelled"))
        except Exception as exc:
            text = ANSI_ESCAPE.sub("", str(exc)).strip()
            message = ctx.redact(text[:3000]) if text else exc.__class__.__name__
            ctx.log(f"run stopped: {message}", "error")
            self._interrupted(ctx, message)
        finally:
            router.forget_run(run_id)
            ctx.progress.finish()
            self.contexts.pop(run_id, None)
            self._tasks.pop(run_id, None)
            self._agent_requests.pop(run_id, None)
            self._changed(run_id)
            await self._stop_managed(run_id)
            # Also when starting failed half-way (cancelled while waiting, compose timed out): whatever this run
            # started is stopped, not left running.
            started_here = started_app or (not held_before and self._holds(project_id))
            if started_here and not (project.get("settings") or {}).get("keep_app_running"):
                await self._stop_app(project_id)

    def _earlier_results(self, ctx: RunContext) -> list[dict[str, Any]]:
        """A resumed run: what finished before it was interrupted counts in its result, and its issues are known,
        so they are not reported twice."""
        for row in self.db.query("SELECT * FROM issues WHERE run_id = ?", [ctx.run_id]):
            row["details"] = row.get("details") or {}
            ctx.issues.setdefault(row["fingerprint"], row)
        rows = self.db.query("SELECT * FROM results WHERE run_id = ?", [ctx.run_id])
        ctx.log(f"resumed: {len(rows)} scenarios had finished before the run was interrupted; the rest runs now")
        return rows

    def _interrupted(self, ctx: RunContext, reason: str) -> None:
        """The run stopped before it finished, through no choice of anyone: it keeps what finished and can be
        resumed (resume_run)."""
        from .engine.runner import summarize

        try:
            results = self.db.query("SELECT * FROM results WHERE run_id = ?", [ctx.run_id])
            started = (self.db.get("runs", ctx.run_id) or {}).get("started_at") or time.time()
            summary = summarize(ctx, results, started, False)
            summary["status"] = "interrupted"
            summary["partial"] = True
        except Exception:
            summary = self._stored_summary(ctx.run_id, "interrupted")
        self._set_status(ctx.run_id, ctx.project["id"], "interrupted", reason=reason, error=reason, summary=summary,
                         finished_at=time.time())

    @staticmethod
    def _secrets_for(ctx: RunContext, project: dict[str, Any], given: dict[str, str]) -> Secrets:
        """The run's secret values: given for this run, then the project's signin.env_file, then the environment.
        Every value is redacted from everything the run writes."""
        file_values: dict[str, str] = {}
        env_file = ctx.spec.signin.env_file if ctx.spec is not None else ""
        path = env_file_path(project.get("path") or "", env_file)
        if path is not None:
            if path.is_file():
                file_values = read_env_file(path)
                ctx.log(f"read {len(file_values)} values from {path.name} (signin.env_file); none is stored")
            else:
                ctx.log(f"signin.env_file {env_file} was not found next to the project", "warning")
        store = Secrets(given, file_values, on_use=ctx.add_secret)
        for name, value in [*given.items(), *file_values.items()]:
            store._used(name, value)
        return store

    def _holds(self, project_id: str) -> bool:
        return any(project_id in d for d in (self._apps, self._asset_apps, self._compose, self._paused))

    # --- deciding before the browser starts ---------------------------------------------
    async def _decide_upfront(self, ctx: RunContext) -> None:
        """With a project file, everything the run may need to ask is settled now, at once: declared answers are
        used, an unattended run takes the safe answer for the rest, and otherwise one SETUP request lists every open
        question (answer_run_setup). No question is asked in the middle of the run."""
        spec = ctx.spec
        if spec is None:
            return
        open_ = spec.undecided()
        managed = spec.app is not None and bool(spec.app.start)
        if (spec.app is None or spec.app.manage is None) and (managed or ctx.project.get("start_command")):
            if managed or not (await self.check_target(ctx.project)).is_app:
                open_.insert(0, "start_app")
        if ctx.options.get("auto_approve"):
            # approve_side_effects answers "yes" to the side effects the file leaves open (never to one it declares
            # "no"); the rest (how to treat a sign-in screen) follows the usual rules below.
            approved = [k for k in open_ if k in ("submit_forms", "start_app")]
            ctx.decisions.update({k: True for k in approved})
            if approved:
                ctx.log("approve_side_effects allowed what leanqa.yml leaves open: " + ", ".join(approved))
            open_ = [k for k in open_ if k not in approved]
        if not open_:
            return
        if spec.unattended:
            ctx.decisions.update({k: SAFE_ANSWERS[k] for k in open_})
            # How to treat a sign-in screen only matters if a page asks: ask_credentials says so when one does.
            told = [k for k in open_ if k != "signin"]
            if told:
                went_on = {"submit_forms": "forms not submitted", "start_app": "the app not started"}
                ctx.notice("undeclared", "Some decisions were not in the project file, so the safe answer was used",
                           "Not declared: " + "; ".join(SETUP_QUESTIONS[k] for k in told) + ". The run went on "
                           f"without them ({', '.join(went_on[k] for k in told)}). Declare them in leanqa.yml "
                           "(get_project_file_format), or pass approve_side_effects=true to allow the side effects "
                           "the file leaves open (a \"no\" in the file always wins).")
            return
        project_id, run_id = ctx.project["id"], ctx.run_id
        detail = "Before testing, decide once whether LeanQA may: " + "; ".join(SETUP_QUESTIONS[k] for k in open_)
        request = self.db.insert("permissions", {"project_id": project_id, "run_id": run_id, "kind": "run_setup",
                                                 "detail": detail, "status": "pending", "remember": False})
        ctx.options["_setup_keys"] = open_
        previous = self.run(run_id)["status"]
        self._set_status(run_id, project_id, "waiting_permission")
        self.hub.publish({"type": "permission.request", "run_id": run_id, "project_id": project_id,
                          "permission": {**request, "agent": self.agent_run(run_id)}, "ts": time.time()})
        self._call_attention(run_id, "LeanQA needs a few answers before it starts", detail)
        answer = await self._wait(f"{run_id}:permission:{request['id']}", PERMISSION_TIMEOUT_S)
        if isinstance(answer, dict):
            chosen = {k: answer[k] for k in open_ if k in answer}
        elif answer is True:  # "allow" in the panel: yes to everything, and ask for sign-in details
            chosen = {k: ("ask" if k == "signin" else True) for k in open_}
        else:
            chosen = {}
        ctx.decisions.update({k: chosen.get(k, SAFE_ANSWERS[k]) for k in open_})
        if answer is None:
            self.db.update("permissions", request["id"], {"status": "denied"})
        if self.run(run_id)["status"] == "waiting_permission":
            self._set_status(run_id, project_id, previous)
        ctx.log("decided before starting: " + ", ".join(f"{k}={v}" for k, v in ctx.decisions.items()))

    def answer_run_setup(self, run_id: str, *, start_app: bool | None = None, submit_forms: bool | None = None,
                         signin: str | None = None) -> dict[str, Any]:
        """Answer the SETUP request of a run in one go. A question left out gets the safe answer."""
        row = self.db.one("SELECT * FROM permissions WHERE run_id = ? AND kind = 'run_setup' AND status = 'pending' "
                          "ORDER BY created_at DESC LIMIT 1", [run_id])
        if row is None:
            raise NotFound(f"run {run_id} is not waiting for setup answers")
        if signin not in (None, "skip", "ask"):
            raise ValueError("signin must be skip or ask")
        answer = {k: v for k, v in (("start_app", start_app), ("submit_forms", submit_forms), ("signin", signin))
                  if v is not None}
        self.db.update("permissions", row["id"], {"status": "allowed"})
        waiter = self._waiters.get(f"{run_id}:permission:{row['id']}")
        if waiter and not waiter.done():
            waiter.set_result(answer)
        self.hub.publish({"type": "permission.answered", "run_id": run_id, "permission_id": row["id"],
                          "allowed": True, "ts": time.time()})
        return {"run_id": run_id, "answers": answer}

    # --- an app started from the project file (app:) ---------------------------------------
    async def _start_managed(self, ctx: RunContext) -> bool:
        """Prepare and start the app exactly as the project file says: a throwaway folder and database, setup
        commands, the server on a free port, then wait until ``ready_url`` answers. Stopped after the run."""
        app = ctx.spec.app
        project = ctx.project
        cwd = project.get("path") or str(Path.cwd())
        if app.setup and app.database != "disposable":
            raise RuntimeError("leanqa.yml: app.setup only runs when app.database is \"disposable\" (LeanQA never "
                               "prepares a database you keep). Point app.env at a throwaway database and declare it.")
        port = _free_port() if app.port == "auto" else int(app.port)
        tmp = tempfile.mkdtemp(prefix="leanqa-app-")
        values = {"port": str(port), "tmp": tmp, "project": cwd}
        env = {k: _fill(v, values) for k, v in app.env.items()}
        start = _fill(app.start, values)
        ready = _fill(app.ready_url or "http://127.0.0.1:{port}/", values)
        state: dict[str, Any] = {"tmp": tmp, "teardown": [_fill(c, values) for c in app.teardown], "env": env,
                                 "cwd": cwd, "process": None}
        self._managed[ctx.run_id] = state
        if not await ctx.ask_permission("run_command", f"Start the app from the project file in {cwd}: `{start}`"):
            raise RuntimeError("the project file declares how to start the app, but starting it was not allowed "
                               "(app.manage)")
        for command in app.setup:
            command = _fill(command, values)
            ctx.log(f"setup: {command}")
            code, output = await self._run_shell(ctx, command, cwd, env, float(app.timeout_s))
            if code != 0:
                raise RuntimeError("setup " + _failure(command, code, output))
        origin = launcher.origin(ready)
        ctx.project = {**project, "base_url": origin}  # this run only: the port changes every time
        ctx.log(f"starting the app: {start}")
        process, output = await self._spawn(ctx, start, cwd, "app", env)
        state["process"] = process
        deadline = time.monotonic() + float(app.timeout_s)
        last = launcher.Probe(ready)
        while time.monotonic() < deadline:
            ctx.check_cancelled()
            last = await launcher.probe(ready)
            if last.is_app and last.status < 400:
                ctx.log(f"the app is up at {origin}")
                return True
            if process.returncode is not None:
                await asyncio.sleep(0.2)
                raise RuntimeError(_failure(start, process.returncode, output, "exited before the app came up"))
            await asyncio.sleep(0.5)
        raise RuntimeError(_failure(start, None, output, f"was started, but {ready} did not answer "
                                    f"{'200' if not last.answered else f'200 (last: {last.describe()})'} within "
                                    f"{app.timeout_s} s"))

    async def _stop_managed(self, run_id: str) -> None:
        state = self._managed.pop(run_id, None)
        if state is None:
            return
        process = state.get("process")
        if process is not None and process.returncode is None:
            await _terminate(process)
        for command in state["teardown"]:
            try:
                await self._run_shell(None, command, state["cwd"], state["env"], 120)
            except Exception:
                pass
        shutil.rmtree(state["tmp"], ignore_errors=True)

    async def _run_shell(self, ctx: RunContext | None, command: str, cwd: str, env: dict[str, str],
                         timeout: float) -> tuple[int, list[str]]:
        """Run one project command to completion; its output is kept (and its first lines logged)."""
        process = await asyncio.create_subprocess_shell(
            command, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "CI": "1", "FORCE_COLOR": "0", "NO_COLOR": "1", **env},
        )
        output: list[str] = []

        async def pump() -> None:
            assert process.stdout is not None
            async for raw in process.stdout:
                line = ANSI_ESCAPE.sub("", raw.decode("utf-8", "ignore")).rstrip()
                if line:
                    output.append(line)
                    if len(output) > OUTPUT_LINES:
                        del output[: OUTPUT_LINES // 2]
                    if ctx is not None and len(output) <= 30:
                        ctx.log(f"[setup] {line[:300]}")

        reader = asyncio.create_task(pump())
        try:
            await asyncio.wait_for(process.wait(), timeout)
        except TimeoutError:
            await _terminate(process)
            output.append(f"(stopped after {int(timeout)} s)")
            return 124, output
        except asyncio.CancelledError:
            await _terminate(process)
            raise
        finally:
            try:
                await asyncio.wait_for(reader, 5)
            except (TimeoutError, Exception):
                pass
        return process.returncode or 0, output

    # --- starting the application under test --------------------------------------
    @staticmethod
    async def reachable(url: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=4, verify=False, follow_redirects=True) as client:
                response = await client.get(url)
                return response.status_code < 600
        except Exception:
            return False

    async def _ensure_app(self, ctx: RunContext) -> bool:
        """Make sure *this project* answers at its URL, starting it (with permission) when it does not.

        Returns True when LeanQA started something that it must stop after the run.
        """
        if ctx.spec is not None and ctx.spec.app is not None and ctx.spec.app.start:
            return await self._start_managed(ctx)
        project = ctx.project
        url = ctx.base_url
        command = (project.get("start_command") or "").strip()
        result = await self.check_target(project)
        if result.is_app:
            return False
        if result.answered and not result.retry:
            ctx.log(f"wrong server: {result.reason}", "warn")
            if launcher.is_compose_command(command) and project.get("path"):
                return await self._start_compose(ctx, command)
            if await self._ask_ai_for_target(ctx, result.reason):
                return await self._ensure_app(ctx)
            raise RuntimeError(f"{result.reason}. Set the project's URL to where the app really runs, "
                               "or configure a text model so LeanQA can ask AI.")
        if not command or not project.get("path"):
            if await self._ask_ai_for_target(ctx, f"nothing answers at {url} and no start command is known"):
                return await self._ensure_app(ctx)
            source = (project.get("settings") or {}).get("base_url_source") or "auto"
            where = ("you set it" if source == "user" else
                     "it was read from the project's code (.env, compose), not given by anyone")
            serverlock.log(self.settings.home, f"run of {project['id']}: nothing answers at {url} ({source} address)")
            raise RuntimeError(
                f"nothing answers at {url}, the address stored for project {project['id']} ({where}). Start the "
                "application, or test the address it really runs at: pass it as url to test_website or connect, "
                "or set it with set_project_context(base_url=...)."
            )
        if launcher.is_compose_command(command):
            return await self._start_compose(ctx, command)
        return await self._start_process(ctx, command)

    async def check_target(self, project: dict[str, Any]) -> launcher.Probe:
        """Does the project's own app answer at its URL (not an asset server or another project's container)?"""
        url = project["base_url"]
        result = await launcher.probe(url, root_expected=_serves_root(project.get("analysis") or {}))
        if result.is_app:
            owner = await self._foreign_owner(project, url)
            if owner is not None:
                result.is_app = False
                result.reason = f"{url} is served by container “{owner.name}” of another project"
        return result

    async def _foreign_owner(self, project: dict[str, Any], url: str) -> launcher.Container | None:
        """A container from a different compose project that publishes this URL's port."""
        if not project.get("path") or urlsplit(url).hostname not in ("localhost", "127.0.0.1", "0.0.0.0"):
            return None
        wordpress = (project.get("analysis") or {}).get("wordpress") or {}
        if wordpress.get("kind") in ("plugin", "theme"):
            # A plugin or theme checkout holds no compose file of the site: the site always runs elsewhere.
            serverlock.log(self.settings.home, f"check_target of {project.get('id', '?')}: not looking for another "
                           f"project's container at {url}: the site of a WordPress {wordpress['kind']} lives in "
                           "another compose project by design")
            return None
        if not (await self.docker.available())[0]:
            return None
        return await self.docker.port_owner(launcher.url_port(url), project["path"])

    async def _ask_ai_for_target(self, ctx: RunContext, problem: str) -> bool:
        """Ask the model ladder for a better URL or start command; True when the project changed."""
        project = ctx.project
        if not project.get("path") or ctx.options.get("_asked_ai_for_target") or ctx.ai is None:
            return False
        if (project.get("settings") or {}).get("base_url_source") == "user":
            ctx.log(f"the address {ctx.base_url} was set by the user and is kept; AI is not asked where the app "
                    "runs", "warn")
            return False
        ctx.options["_asked_ai_for_target"] = True
        if not ctx.ai.can_ask_text(ctx.run_id):
            ctx.log("no text model is configured, so AI cannot be asked where the app runs", "warn")
            return False
        ctx.log(f"asking AI where the app runs ({problem})")
        found = await resolve_with_ai(ctx.ai, Path(project["path"]), project.get("analysis") or {}, problem=problem,
                                      run_id=ctx.run_id, project_id=project["id"])
        if not found:
            ctx.log("AI gave no usable answer", "warn")
            return False
        command = found["start_command"] or project.get("start_command") or ""
        if found["base_url"] == ctx.base_url and command == project.get("start_command"):
            ctx.log("AI agrees with the current URL and start command")
            return False
        if found["suggested_command"]:
            ctx.log(f"AI suggested `{found['suggested_command']}`, which LeanQA will not run on its own", "warn")
        ctx.log(f"AI says the app runs at {found['base_url']}: {found['reason']}")
        new_command = bool(found["start_command"]) and found["start_command"] != project.get("start_command")
        if found["base_url"] != ctx.base_url and not new_command:
            # A cached or guessed answer may be stale: only an address that answers replaces the current one. (With a
            # new start command the app is not running yet, so there is nothing to ask.)
            seen = await launcher.probe(found["base_url"], root_expected=_serves_root(project.get("analysis") or {}))
            if not seen.answered:
                ctx.log(f"AI named {found['base_url']}, but nothing answers there: keeping {ctx.base_url}", "warn")
                return False
        values = {"base_url": found["base_url"], "start_command": command,
                  "settings": {**(project.get("settings") or {}), "base_url_source": "ai"}}
        self.db.update("projects", project["id"], values)
        project.update(values)
        return True

    async def _stream(self, ctx: RunContext, argv: list[str], cwd: str, timeout: float) -> tuple[int, list[str]]:
        """Run a short-lived command (e.g. ``docker compose up -d``), mirroring its output into the run log."""
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL, env={**os.environ, "FORCE_COLOR": "0", "NO_COLOR": "1"},
        )
        output: list[str] = []

        async def pump() -> None:
            assert process.stdout is not None
            async for raw in process.stdout:
                line = ANSI_ESCAPE.sub("", raw.decode("utf-8", "ignore")).rstrip()
                if line:
                    output.append(line)
                    if len(output) <= 80:
                        ctx.log(f"[docker] {line[:300]}")

        reader = asyncio.create_task(pump())
        try:
            while process.returncode is None:
                if ctx.cancelled.is_set():
                    process.terminate()
                    ctx.check_cancelled()
                try:
                    await asyncio.wait_for(process.wait(), 1)
                except TimeoutError:
                    timeout -= 1
                    if timeout <= 0:
                        process.kill()
                        raise RuntimeError(f"`{' '.join(argv)}` did not finish in time") from None
        finally:
            await asyncio.wait_for(reader, 5)
        return process.returncode or 0, output

    async def _start_compose(self, ctx: RunContext, command: str) -> bool:
        """Bring the project's Docker Compose services up, with permission, and wait until the app answers."""
        project, url = ctx.project, ctx.base_url
        path = project["path"]
        analysis = project.get("analysis") or {}
        compose = (analysis.get("runtime") or {}).get("compose") or {}
        files = launcher.compose_files_in(command) or compose.get("files") or []
        timeout = float((project.get("settings") or {}).get("start_timeout_s", 600))
        ok, why = await self.docker.available()
        if not ok:
            raise RuntimeError(f"{project['name']} runs with Docker Compose, but {why}.")

        rows = await self.docker.compose_ps(path, files)
        states = {str(r.get("Service")): str(r.get("State", "")).lower() for r in rows}
        expected = [s["name"] for s in compose.get("services") or [] if s.get("role") == "web"]
        if expected and all(states.get(name) == "running" for name in expected):
            ctx.log(f"the compose services are running; waiting for {url}")
            await self._wait_for_app(ctx, path, files, min(timeout, 90))
            return False

        # Ports that another project's containers already hold would make `up` fail half-way.
        holders: dict[str, tuple[launcher.Container, list[int]]] = {}
        running = await self.docker.running()
        for _service, port in launcher.published_ports(analysis):
            for container in running:
                if port in container.ports and container.project_dir and not launcher._same_dir(container.project_dir, path):
                    holders.setdefault(container.name, (container, []))[1].append(port)
        if holders:
            names = sorted(holders)
            busy = "; ".join(f"{n} holds port {', '.join(map(str, holders[n][1]))}" for n in names)
            allowed = await ctx.ask_permission(
                "stop_containers",
                f"Stop {', '.join(names)} ({busy}) so {project['name']} can start; they are started again after the run",
            )
            if not allowed:
                raise RuntimeError(f"cannot start {project['name']}: {busy}. Stop it, change the port in "
                                   f"{(files or ['docker-compose.yml'])[0]}, or allow LeanQA to stop it.")
            for name in names:
                code, out = await self.docker.runner(["docker", "stop", name], "", 60)
                if code != 0:
                    raise RuntimeError(f"could not stop {name}: {out.strip()[:300]}")
                ctx.log(f"stopped {name} to free port {', '.join(map(str, holders[name][1]))}")
                self._paused.setdefault(project["id"], []).append(name)

        allowed = await ctx.ask_permission("run_command", f"Run `{command}` in {path} to start the app")
        if not allowed:
            raise RuntimeError(f"nothing answers at {url} and permission to start the app was denied")
        argv = shlex.split(command)
        if "-d" not in argv and "--detach" not in argv and "up" in argv:
            argv.insert(argv.index("up") + 1, "-d")  # a foreground `up` would never return
        ctx.log(f"starting the app: {' '.join(argv)} (building images can take a few minutes)")
        self._compose[project["id"]] = (path, files)
        code, output = await self._stream(ctx, argv, path, timeout)
        if code != 0:
            reason = _exit_reason(output)
            tail = "\n".join(output[-10:])
            raise RuntimeError(f"`{' '.join(argv)}` failed with code {code}: {reason}\n{tail}")
        await self._wait_for_app(ctx, path, files, timeout)
        return True

    async def _wait_for_app(self, ctx: RunContext, path: str, files: list[str], timeout: float) -> None:
        url = ctx.base_url
        analysis = ctx.project.get("analysis") or {}
        deadline = time.monotonic() + timeout
        last = launcher.Probe(url)
        checks = 0
        while time.monotonic() < deadline:
            ctx.check_cancelled()
            last = await launcher.probe(url, root_expected=_serves_root(analysis))
            if last.is_app:
                ctx.log(f"the app is up at {url}")
                return
            if last.answered and not last.retry:
                break  # a different server answers: waiting will not help
            checks += 1
            if checks % 5 == 0:
                exited = [r for r in await self.docker.compose_ps(path, files)
                          if str(r.get("State", "")).lower() in ("exited", "dead")]
                if exited:
                    service = str(exited[0].get("Service", ""))
                    logs = await self.docker.logs(path, files, service)
                    raise RuntimeError(f"compose service “{service}” stopped while starting: "
                                       f"{_exit_reason(logs.splitlines())}\n{chr(10).join(logs.splitlines()[-10:])}")
            await asyncio.sleep(2)
        logs = await self.docker.logs(path, files, lines=20)
        raise RuntimeError(f"the containers started but {last.describe()}" + (f"\n{logs[-1500:]}" if logs else ""))

    async def _start_process(self, ctx: RunContext, command: str) -> bool:
        project, url = ctx.project, ctx.base_url
        allowed = await ctx.ask_permission("run_command", f"Run `{command}` in {project['path']} to start the app")
        if not allowed:
            raise RuntimeError(f"nothing answers at {url} and permission to start the app was denied")
        ctx.log(f"starting the app: {command}")
        process, output = await self._spawn(ctx, command, project["path"], "app")
        self._apps[project["id"]] = process
        deadline = time.monotonic() + float((project.get("settings") or {}).get("start_timeout_s", 120))
        analysis = project.get("analysis") or {}
        while time.monotonic() < deadline:
            ctx.check_cancelled()
            result = await launcher.probe(url, root_expected=_serves_root(analysis))
            if result.is_app:
                ctx.log(f"the app is up at {url}")
                return True
            if result.answered and not result.retry:
                await self._stop_app(project["id"])
                raise RuntimeError(f"`{command}` started, but {result.reason}. This command does not serve the "
                                   "application itself; set the project's URL or start command.")
            if process.returncode is not None:
                await asyncio.sleep(0.2)  # let the reader collect the last lines
                reason = _exit_reason(output)
                tail = "\n".join(output[-8:])
                summary = f"`{command}` exited with code {process.returncode} before the app came up"
                raise RuntimeError(f"{summary}: {reason}\n{tail}" if reason else f"{summary}.\n{tail}")
            await asyncio.sleep(1)
        await self._stop_app(project["id"])
        raise RuntimeError(_failure(command, None, output, f"was started but nothing answered at {url} in time"))

    @staticmethod
    async def _spawn(ctx: RunContext, command: str, cwd: str, tag: str,
                     env: dict[str, str] | None = None) -> tuple[asyncio.subprocess.Process, list[str]]:
        """Start ``command`` in its own process group; its output is collected (the last lines are kept) and the
        first lines logged. ``env`` is added to this process's environment."""
        process = await asyncio.create_subprocess_shell(
            command, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "BROWSER": "none", "CI": "1", "FORCE_COLOR": "0", "NO_COLOR": "1",
                 # laravel-vite-plugin refuses to start its dev server when CI is set
                 "LARAVEL_BYPASS_ENV_CHECK": "1", **(env or {})},
        )
        output: list[str] = []

        async def pump() -> None:
            assert process.stdout is not None
            async for raw in process.stdout:
                line = ANSI_ESCAPE.sub("", raw.decode("utf-8", "ignore")).rstrip()
                if line:
                    output.append(line)
                    if len(output) > OUTPUT_LINES:
                        del output[: OUTPUT_LINES // 2]
                    if len(output) <= 60:
                        ctx.log(f"[{tag}] {line[:300]}")

        asyncio.create_task(pump())
        return process, output

    # --- the asset server (Vite next to Laravel, Symfony, Rails, Django) ---------------
    async def _ensure_assets(self, ctx: RunContext, started_app: bool) -> bool:
        """The HTML may load its scripts from a second local server. When that one is down nothing renders,
        so start it (with permission) or stop the run with a clear reason instead of testing blank pages.

        Returns True when LeanQA started the asset server and must stop it after the run.
        """
        project, url = ctx.project, ctx.base_url
        servers = ((project.get("analysis") or {}).get("runtime") or {}).get("asset_servers") or []
        refs: list[str] = []
        # Laravel writes public/hot a moment after its dev server starts: give a fresh start some time.
        attempts = 8 if started_app and servers else 1
        for attempt in range(attempts):
            refs = await _asset_refs_of(url)
            if refs or attempt == attempts - 1:
                break
            await asyncio.sleep(2)
        down: dict[str, str] = {}
        for ref in refs:
            origin = origin_of(ref)
            if origin not in down and not await _answers(ref):
                down[origin] = ref
        if not down:
            return False

        origin, ref = next(iter(down.items()))
        port = launcher.url_port(origin)
        command = next((s.get("command") for s in servers if s.get("port") == port and s.get("command")), "") or \
            next((s.get("command") for s in servers if s.get("command")), "")
        if not command and project.get("path"):
            # The stored analysis may predate asset commands: read the folder again, keep only what is needed.
            try:
                fresh = await asyncio.to_thread(analyze_project, project["path"], with_outline=False)
                servers = (fresh.get("runtime") or {}).get("asset_servers") or []
            except Exception:
                servers = []
            command = next((s.get("command") for s in servers if s.get("port") == port and s.get("command")), "") or \
                next((s.get("command") for s in servers if s.get("command")), "")
            if command:
                analysis = dict(project.get("analysis") or {})
                analysis["runtime"] = {**(analysis.get("runtime") or {}), "asset_servers": servers}
                self.db.update("projects", project["id"], {"analysis": analysis})
                project["analysis"] = analysis
        why = (f"the pages load their scripts from {origin} (e.g. {ref}), but nothing answers there, "
               "so every page would stay blank")
        if not command or not project.get("path"):
            raise RuntimeError(f"{why}. Start the asset dev server (for example `npm run dev`) or build the assets "
                               "(`npm run build`), then run again.")
        ctx.log(f"{why}; it is started with `{command}`", "warn")
        allowed = await ctx.ask_permission("run_command", f"Run `{command}` in {project['path']} to serve the "
                                                          f"app's scripts at {origin}")
        if not allowed:
            raise RuntimeError(f"{why}, and permission to run `{command}` was denied.")
        process, output = await self._spawn(ctx, command, project["path"], "assets")
        self._asset_apps[project["id"]] = process
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            ctx.check_cancelled()
            if all([await _answers(r) for r in down.values()]):
                ctx.log(f"the asset server is up at {', '.join(down)}")
                return True
            if process.returncode is not None:
                await asyncio.sleep(0.2)
                await self._stop_app(project["id"])
                reason = _exit_reason(output)
                raise RuntimeError(f"`{command}` exited with code {process.returncode}"
                                   + (f": {reason}" if reason else "") + "\n" + "\n".join(output[-8:]))
            await asyncio.sleep(1)
        await self._stop_app(project["id"])
        raise RuntimeError(f"`{command}` was started but {origin} did not answer within 90 s")

    async def _stop_app(self, project_id: str) -> None:
        asset_server = self._asset_apps.pop(project_id, None)
        if asset_server is not None and asset_server.returncode is None:
            await _terminate(asset_server)
        compose = self._compose.pop(project_id, None)
        if compose is not None:
            path, files = compose
            await self.docker.runner(["docker", "compose", *launcher._file_args(files), "stop"], path, 120)
        for name in self._paused.pop(project_id, []):
            await self.docker.runner(["docker", "start", name], "", 60)
        process = self._apps.pop(project_id, None)
        if process is None or process.returncode is not None:
            return
        await _terminate(process)

    # --- permissions ------------------------------------------------------------------
    async def ask_permission(self, project_id: str, run_id: str, kind: str, detail: str, *, auto: bool = False) -> bool:
        """Ask the user before doing something with side effects. Remembered answers are reused.

        With a project file, its declared answers and the answers given before the run started are used; an
        unattended run takes "no" for anything else instead of waiting.

        Precedence (the same for every side effect): 1. what leanqa.yml (or ``settings``) declares, also a "no";
        2. ``approve_side_effects`` (``auto``), for what the file leaves open; 3. an answer given before the run
        (answer_run_setup); 4. unattended: "no"; 5. ask.

        A question is asked and its answer announced once per run: the same kind and detail asked again gets the
        first answer back, silently (no row, no status change, no call for attention)."""
        ctx = self.contexts.get(run_id)
        if ctx is None:
            return await self._decide_permission(project_id, run_id, kind, detail, auto=auto)
        known = ctx.permission_answers.get((kind, detail))
        if known is not None:
            ctx.say_once(f"permission-again|{kind}|{detail}",
                         f"already answered in this run: {detail} \u2192 {'yes' if known else 'no'}")
            return known
        answer = await self._decide_permission(project_id, run_id, kind, detail, auto=auto)
        ctx.permission_answers[(kind, detail)] = answer
        return answer

    async def _decide_permission(self, project_id: str, run_id: str, kind: str, detail: str, *,
                                 auto: bool = False) -> bool:
        ctx = self.contexts.get(run_id)
        if ctx is None or ctx.spec is None:
            if auto:
                return True
        if ctx is not None and ctx.spec is not None:
            key = "start_app" if kind == "run_command" else kind
            if key in ctx.decisions:
                return bool(ctx.decisions[key])
            declared = ctx.spec.decided(kind, ctx.base_url)
            if declared is not None:
                if kind == "submit_forms" and ctx.spec.forms.submit and not declared:
                    ctx.notice("forms-host", "Forms were not submitted: the app's host is not in forms.hosts",
                               f"{urlsplit(ctx.base_url).hostname} is not listed in forms.hosts "
                               f"({', '.join(ctx.spec.forms.hosts)}), so no test data was sent.")
                return declared
            if auto:
                return True
            if ctx.spec.unattended:
                ctx.notice(f"undeclared|{kind}", "Something was not allowed because the project file does not "
                           "declare it", f"{detail}. Unattended runs never wait for an answer; declare it in leanqa.yml "
                           "to allow it.")
                return False
        remembered = self.db.one(
            "SELECT status FROM permissions WHERE project_id = ? AND kind = ? AND detail = ? AND remember = 1 "
            "AND status IN ('allowed', 'denied') ORDER BY created_at DESC LIMIT 1", [project_id, kind, detail],
        )
        if remembered:
            return remembered["status"] == "allowed"
        request = self.db.insert("permissions", {"project_id": project_id, "run_id": run_id, "kind": kind,
                                                 "detail": detail, "status": "pending", "remember": False})
        previous = self.run(run_id)["status"]
        self._set_status(run_id, project_id, "waiting_permission")
        self.hub.publish({"type": "permission.request", "run_id": run_id, "project_id": project_id,
                          "permission": {**request, "agent": self.agent_run(run_id)}, "ts": time.time()})
        self._call_attention(run_id, "LeanQA needs your permission", detail)
        answer = await self._wait(f"{run_id}:permission:{request['id']}", PERMISSION_TIMEOUT_S)
        if answer is None:
            self.db.update("permissions", request["id"], {"status": "denied"})
        if self.run(run_id)["status"] == "waiting_permission":
            self._set_status(run_id, project_id, previous)
        return bool(answer)

    def answer_permission(self, permission_id: str, allow: bool, remember: bool = False) -> dict[str, Any]:
        request = self.db.get("permissions", permission_id)
        if request is None:
            raise NotFound("permission request not found")
        self.db.update("permissions", permission_id, {"status": "allowed" if allow else "denied", "remember": remember})
        waiter = self._waiters.get(f"{request['run_id']}:permission:{permission_id}")
        if waiter and not waiter.done():
            waiter.set_result(allow)
        self.hub.publish({"type": "permission.answered", "run_id": request["run_id"], "permission_id": permission_id,
                          "allowed": allow, "ts": time.time()})
        return self.db.get("permissions", permission_id)  # type: ignore[return-value]

    # --- sign-in details ----------------------------------------------------------------
    async def ask_credentials(self, project_id: str, run_id: str, url: str, fields: list[dict[str, Any]],
                              note: str = "") -> dict[str, str] | None:
        """Pause the run until someone types the sign-in details the page asks for. ``None``: continue without."""
        ctx = self.contexts.get(run_id)
        if ctx is not None and ctx.options.get("signin") == "skip":
            # The caller asked for no sign-in (also without a project file): nobody is asked.
            ctx.log(f"{url} asks to sign in; continuing without: the caller asked to skip sign-in", "info")
            return None
        if ctx is not None and ctx.spec is not None:
            choice = ctx.decisions.get("signin") or ctx.spec.signin.on_missing
            if ctx.spec.unattended or choice == "skip" or (choice is None and ctx.spec.signin.roles):
                ctx.log("a page asks to sign in with details the project file does not declare; continuing without "
                        "(signin.on_missing)", "warning")
                ctx.notice("signin-skipped", "A page asked to sign in and no account is declared, so LeanQA did not "
                           "sign in", f"{url} asks to sign in. Pages behind it are tested only when a scenario signs "
                           "in itself (fill the form, with the password as ${NAME} and secrets={NAME: ...}) or an "
                           "account is declared in leanqa.yml (signin.roles; signin: ask to be asked instead).",
                           url=url)
                return None
        if not self.hub.listening and not (ctx is not None and ctx.options.get("agent")):
            if ctx is not None:
                ctx.log("a page asks to sign in, but nobody is watching this run to give the details; continuing "
                        "without. Add them in the project's settings (Settings → Sign in) or set "
                        "LEANQA_SIGNIN_USER and LEANQA_SIGNIN_PASSWORD.", "warning")
            return None
        project = self.db.get("projects", project_id) or {}
        request = {"id": new_id(), "run_id": run_id, "project_id": project_id, "project_name": project.get("name", ""),
                   "url": url, "fields": fields, "note": note, "created_at": time.time(),
                   "agent": self.agent_run(run_id)}
        self._signin_requests[request["id"]] = request
        previous = self.run(run_id)["status"]
        self._set_status(run_id, project_id, "waiting_signin")
        self.hub.publish({"type": "signin.request", "run_id": run_id, "project_id": project_id, "request": request,
                          "ts": time.time()})
        wanted = " and ".join(str(f.get("label", "")).lower() for f in fields)
        self._call_attention(run_id, f"LeanQA is waiting for the {wanted}",
                             f"{project.get('name', '')}: {urlsplit(url).path or '/'} asks for the {wanted}. "
                             "Type it in the LeanQA panel to continue the test.")
        try:
            answer = await self._wait(f"{run_id}:signin:{request['id']}", PERMISSION_TIMEOUT_S)
        finally:
            self._signin_requests.pop(request["id"], None)
            self.hub.publish({"type": "signin.answered", "run_id": run_id, "request_id": request["id"],
                              "ts": time.time()})
            if self.run(run_id)["status"] == "waiting_signin":
                self._set_status(run_id, project_id, previous)
        if not answer:
            return None
        values, remember = answer
        if remember:
            stored = self.db.get("projects", project_id)
            if stored is not None:
                settings = dict(stored.get("settings") or {})
                signin = dict(settings.get("signin") or {})
                # A one-time code is not kept: the next run gets a new one. A fixed development code can be typed
                # into the project's settings instead.
                signin.update({k: v for k, v in values.items() if v and k != "otp"})
                settings["signin"] = signin
                self.db.update("projects", project_id, {"settings": settings})
        return values

    def _call_attention(self, run_id: str, title: str, message: str) -> None:
        """A run waits for the person: the panel opens its prompt itself; a desktop notification reaches them when
        the panel is in a background tab or closed. A run a coding agent started stays quiet: its requests go to
        that agent (and stay listed in the panel, where a person can still answer them)."""
        if self.agent_run(run_id):
            return
        notify.desktop(title, message, enabled=self.settings.notify)

    def agent_run(self, run_id: str) -> bool:
        """Whether a coding agent (MCP or the agent REST endpoint) started this run."""
        ctx = self.contexts.get(run_id)
        if ctx is not None:
            return bool(ctx.options.get("agent"))
        row = self.db.get("runs", run_id) or {}
        return bool((row.get("options") or {}).get("agent"))

    def signin_requests(self, run_id: str | None = None) -> list[dict[str, Any]]:
        return [r for r in self._signin_requests.values() if run_id is None or r["run_id"] == run_id]

    def answer_credentials(self, request_id: str, values: dict[str, str] | None, remember: bool = False) -> dict[str, Any]:
        """``values`` None (or empty) means: continue the run without signing in."""
        request = self._signin_requests.pop(request_id, None)  # answered: no longer listed as waiting
        if request is None:
            raise NotFound("this sign-in request is no longer waiting")
        # Every detail given is kept, also one the request did not list (an email with the password asked for):
        # the sign-in screen may take it, and asking again for it would cost another round.
        clean = {k: str(v).strip() for k, v in (values or {}).items() if k in SIGNIN_KINDS and str(v or "").strip()}
        waiter = self._waiters.get(f"{request['run_id']}:signin:{request_id}")
        if waiter and not waiter.done():
            waiter.set_result((clean, remember) if clean else None)
        return {"ok": True, "skipped": not clean, "run_id": request["run_id"]}

    # --- the coding agent: what it declared, and requests to it --------------------------------
    def agent_profile(self, project_id: str) -> dict[str, Any]:
        """What the agent said in `connect`: its capabilities and its description of the project."""
        project = self.db.get("projects", project_id) or {}
        return dict((project.get("settings") or {}).get("agent") or {})

    def set_agent_profile(self, project_id: str, **values: Any) -> dict[str, Any]:
        project = self.project(project_id)
        settings = dict(project.get("settings") or {})
        profile = {**(settings.get("agent") or {}), **{k: v for k, v in values.items() if v is not None}}
        settings["agent"] = profile
        self.db.update("projects", project_id, {"settings": settings})
        return profile

    async def ask_agent(self, run_id: str, project_id: str, purpose: str, question: str) -> str | None:
        """Last rung of the model ladder (see ai.router): a plain question to the agent."""
        return await self.request_agent(run_id, project_id, "question", question, purpose=purpose)

    async def request_agent(self, run_id: str, project_id: str, kind: str, question: str, *,
                            payload: dict[str, Any] | None = None, expects: str = "text", key: str = "",
                            validate: Any = None, purpose: str = "") -> str | None:
        """Park the run and hand the agent something LeanQA cannot do itself (see mcp.protocol).

        ``None`` means: no agent behind this run, it did not declare the capability, it declined, it did not answer
        in time, or the run already asked enough. Callers then carry on with what LeanQA can do alone. ``key`` keeps
        the answer for the project, so later runs get it without asking. ``validate(answer) -> str`` returns why an
        answer cannot be used ("" when it can); an unusable answer is sent back once with the reason.
        """
        if key:
            known = self.db.get_knowledge(project_id, key)
            if known is not None:
                return known
        ctx = self.contexts.get(run_id)
        settings = ctx.settings if ctx is not None else self.settings
        if ctx is None or not ctx.options.get("agent") or not settings.agent_help:
            return None
        if ctx.spec is not None and ctx.spec.unattended:
            return None  # an unattended run finishes on its own: it parks for nobody
        if not protocol.allowed(kind, self.agent_profile(project_id).get("capabilities") or []):
            return None
        asked = self._agent_requests.get(run_id, 0)
        if asked >= settings.agent_max_questions:
            ctx.notice("agent-requests-limit", "LeanQA stopped asking the coding agent in this run",
                       f"It already sent {asked} requests (LEANQA_AGENT_MAX_QUESTIONS). The rest of the run uses only "
                       "what LeanQA can find by itself.")
            return None
        self._agent_requests[run_id] = asked + 1
        if kind in protocol.SIDE_EFFECTS:
            detail = f"let the coding agent {'run a seeder' if kind == 'seed' else 'run a command'}: {question[:300]}"
            if not await self.ask_permission(project_id, run_id, f"agent_{kind}", detail,
                                             auto=bool(ctx.options.get("auto_approve"))):
                return None
        text = question
        for _attempt in range(2):
            answer = await self._ask_agent_once(run_id, project_id, kind, text, payload or {}, expects,
                                                purpose or kind)
            if answer is None:
                return None
            problem = validate(answer) if validate else ""
            if not problem:
                if key:
                    self.db.set_knowledge(project_id, key, answer)
                return answer
            text = f"{question}\n\nYour previous answer could not be used: {problem}. Answer again."
        return None

    async def _ask_agent_once(self, run_id: str, project_id: str, kind: str, question: str,
                              payload: dict[str, Any], expects: str, purpose: str) -> str | None:
        row = self.db.insert("questions", {"run_id": run_id, "project_id": project_id, "purpose": purpose,
                                           "question": question, "status": "pending", "kind": kind,
                                           "payload": payload, "expects": expects})
        previous = self.run(run_id)["status"]
        self._set_status(run_id, project_id, "waiting_agent")
        self.hub.publish({"type": "question", "run_id": run_id, "project_id": project_id, "question": row,
                          "ts": time.time()})
        answer = await self._wait(f"{run_id}:question:{row['id']}", self.settings.agent_help_timeout_s)
        if answer is None and (self.db.get("questions", row["id"]) or {}).get("status") == "pending":
            self.db.update("questions", row["id"], {"status": "expired"})
            self.hub.publish({"type": "question.answered", "run_id": run_id, "question_id": row["id"],
                              "status": "expired", "ts": time.time()})
        if self.run(run_id)["status"] == "waiting_agent" and not self.db.one(
                "SELECT id FROM questions WHERE run_id = ? AND status = 'pending'", [run_id]):
            self._set_status(run_id, project_id, previous if previous != "waiting_agent" else "running")
        return answer

    def answer_question(self, question_id: str, answer: str, *, decline: bool = False) -> dict[str, Any]:
        """The agent's (or a person's) answer to a request. ``decline``: it cannot help; the run carries on."""
        row = self.db.get("questions", question_id)
        if row is None:
            raise NotFound("request not found")
        if row["status"] != "pending":
            raise ValueError(f"this request is no longer waiting for an answer (it is {row['status']})")
        if not decline and not str(answer or "").strip():
            raise ValueError("the answer is empty; give one, or decline")
        status = "declined" if decline else "answered"
        self.db.update("questions", question_id, {"status": status, "answer": "" if decline else answer})
        ctx = self.contexts.get(row["run_id"])
        if decline and ctx is not None:
            ctx.declined.add(row.get("kind") or "")  # one decline is the answer for the run (see engine.auth)
        waiter = self._waiters.get(f"{row['run_id']}:question:{question_id}")
        if waiter and not waiter.done():
            waiter.set_result(None if decline else answer)
        self.hub.publish({"type": "question.answered", "run_id": row["run_id"], "question_id": question_id,
                          "status": status, "ts": time.time()})
        return self.db.get("questions", question_id)  # type: ignore[return-value]

    async def _wait(self, key: str, timeout: float) -> Any:
        waiter: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._waiters[key] = waiter
        try:
            return await asyncio.wait_for(waiter, timeout)
        except TimeoutError:
            return None
        finally:
            self._waiters.pop(key, None)

    # --- baseline: what a run found that is new ------------------------------------------
    def compare(self, run_id: str) -> dict[str, Any]:
        """A run's issues against the project's baseline (issues accepted once are not new again): new ones (worst
        first), still open, fixed (accepted, not seen again on a page this run covered), and the new ones below the
        project's minimum severity, which stay out of the default answer."""
        run = self.run(run_id)
        spec = projectfile.from_options(run.get("options") or {})
        minimum = spec.report.min_severity if spec is not None else "info"
        rank = {name: i for i, name in enumerate(SEVERITIES)}
        issues = self.db.query("SELECT * FROM issues WHERE run_id = ?", [run_id])
        issues.sort(key=lambda i: (rank.get(i["severity"], 9), i["created_at"]))
        source = self.baseline_source(run["project_id"])
        baseline = {row["stable"]: row for row in self.db.query("SELECT * FROM baseline WHERE project_id = ?",
                                                                 [source["id"] if source else run["project_id"]])}
        previous = None
        if not baseline:  # nothing accepted yet: what the last comparable run found is what is known
            previous = self._previous_run(run)
            if previous is not None:
                baseline = {(row["stable"] or row["fingerprint"]): row for row in self.db.query(
                    "SELECT * FROM issues WHERE run_id = ?", [previous["id"]])}
                for row in baseline.values():
                    row["stable"] = row["stable"] or row["fingerprint"]
        visited = set(((run.get("summary") or {}).get("visited")) or [])
        current = {i["stable"] or i["fingerprint"] for i in issues}
        # Nothing accepted: an issue an earlier run of the project already found (a run of other paths too) is
        # known, not new; its latest sighting is what its elements are compared with.
        earlier = self._earlier_sightings(run, current)
        accepted = bool(baseline) and previous is None  # a baseline someone accepted decides alone what is new
        new = [i for i in issues if (i["stable"] or i["fingerprint"]) not in baseline
               and (accepted or (i["stable"] or i["fingerprint"]) not in earlier)]
        changed = _element_changes(issues, {**earlier, **baseline})
        # Other plugins', trackers' and CDNs' problems, and the site's own (scope): counted, never in the default
        # answer.
        third = [i for i in new if issue_origin(i) == "third_party"]
        site = [i for i in new if issue_origin(i) == "site"]
        own = [i for i in new if issue_origin(i) == "own"]
        shown = [i for i in own if rank.get(i["severity"], 9) <= rank[minimum]]
        fixed = [b for b in baseline.values() if b["stable"] not in current
                 and (urlsplit(b["url"]).path.rstrip("/") or "/") in visited]
        return {"baseline": len(baseline) if previous is None else 0, "baseline_from": source,
                "previous": previous["id"] if previous is not None else None, "new": new, "shown": shown,
                "below": len(own) - len(shown),
                "open": len(issues) - len(new), "fixed": fixed, "min_severity": minimum, "third_party": len(third),
                "site": len(site), "changed": changed,
                # list_issues groups by rule: the same count, so the headline and the list agree
                "groups": len({i.get("rule") or i["fingerprint"] for i in shown}), "other": len(third) + len(site)}

    def _earlier_sightings(self, run: dict[str, Any], stables: set[str]) -> dict[str, dict[str, Any]]:
        """The latest row of each of ``stables`` in the project's earlier runs (whatever paths they tested)."""
        if not stables:
            return {}
        marks = ", ".join("?" for _ in stables)
        rows = self.db.query(
            f"SELECT * FROM issues WHERE project_id = ? AND run_id != ? AND created_at < ? AND stable IN ({marks}) "
            "ORDER BY created_at DESC", [run["project_id"], run["id"], run["created_at"], *stables])
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            out.setdefault(row["stable"], row)
        return out

    def _previous_run(self, run: dict[str, Any]) -> dict[str, Any] | None:
        """The latest finished run of the same project before ``run`` that tested the same part of it (the same
        requested paths), so its issues are a fair comparison."""
        scope = ((run.get("options") or {}).get("scope") or {}).get("paths") or []
        for row in self.db.query(
                "SELECT * FROM runs WHERE project_id = ? AND id != ? AND created_at < ? AND status IN "
                "('passed', 'failed') ORDER BY created_at DESC LIMIT 20",
                [run["project_id"], run["id"], run["created_at"]]):
            if (((row.get("options") or {}).get("scope") or {}).get("paths") or []) == scope:
                return row
        return None

    def issue(self, ref: str, run_id: str = "") -> dict[str, Any] | None:
        """An issue by its row id or by the ref the reports show (#7e532486a882). A ref is the same problem from run
        to run, so it names one row only with ``run_id``; without it, the newest."""
        ref = str(ref or "").strip().lstrip("#")
        if not ref:
            return None
        row = self.db.get("issues", ref)
        if row is not None:
            return row
        if run_id:
            return self.db.one("SELECT * FROM issues WHERE ref = ? AND run_id = ? ORDER BY created_at DESC LIMIT 1",
                               [ref, run_id])
        return self.db.one("SELECT * FROM issues WHERE ref = ? ORDER BY created_at DESC, rowid DESC LIMIT 1", [ref])

    def issue_history(self, issue: dict[str, Any], limit: int = 5) -> list[dict[str, Any]]:
        """The same issue (same ref) in the project's other runs, newest first."""
        if not issue.get("ref"):
            return []
        return self.db.query("SELECT * FROM issues WHERE project_id = ? AND ref = ? AND run_id != ? "
                             "ORDER BY created_at DESC LIMIT ?",
                             [issue["project_id"], issue["ref"], issue["run_id"], limit])

    def git_identity(self, project: dict[str, Any]) -> str:
        """What makes two checkouts the same app: the repository's shared git folder (every worktree of a clone has
        the same one), else its origin remote. "" outside git. Kept in the project's settings once known."""
        known = (project.get("settings") or {}).get("git_identity")
        if known is not None or not project.get("path"):
            return known or ""
        identity = git_identity(project["path"])
        self.db.update("projects", project["id"], {"settings": {**(project.get("settings") or {}),
                                                                "git_identity": identity}})
        project.setdefault("settings", {})["git_identity"] = identity
        return identity

    def baseline_source(self, project_id: str) -> dict[str, Any] | None:
        """Another project whose baseline this one uses: a checkout (a git worktree or clone) of the same repository
        that has a baseline while this one has none yet. None when the project has its own, or no sibling."""
        if self.db.one("SELECT 1 AS x FROM baseline WHERE project_id = ? LIMIT 1", [project_id]):
            return None
        project = self.project(project_id)
        identity = self.git_identity(project)
        if not identity:
            return None
        for other in self.db.query("SELECT * FROM projects WHERE id != ? AND path != '' ORDER BY created_at DESC",
                                   [project_id]):
            if self.git_identity(other) == identity and \
                    self.db.one("SELECT 1 AS x FROM baseline WHERE project_id = ? LIMIT 1", [other["id"]]):
                return {"id": other["id"], "name": other["name"], "path": other["path"]}
        return None

    def accept_baseline(self, run_id: str, issue_ids: list[str] | None = None) -> int:
        """Accept a run's issues (all, or the given ones): later runs report them as still open, not as new."""
        run = self.run(run_id)
        rows = self.db.query("SELECT * FROM issues WHERE run_id = ?", [run_id])
        wanted = {i.lstrip("#") for i in issue_ids or []}
        count = 0
        for issue in rows:
            if wanted and issue["id"] not in wanted and issue.get("ref") not in wanted:
                continue
            self.db.insert("baseline", {
                "project_id": run["project_id"], "stable": issue["stable"] or issue["fingerprint"],
                "rule": issue.get("rule") or "", "severity": issue["severity"], "title": issue["title"],
                "url": issue["url"], "run_id": run_id, "accepted_at": time.time()})
            count += 1
        if not wanted:
            # Accepting a whole run also accepts how its pages look: later visual changes are regressions.
            from .engine.checks.page import accept_looks

            accept_looks(self.settings.home / "baselines" / run["project_id"])
        return count

    def clear_baseline(self, project_id: str) -> None:
        self.db.execute("DELETE FROM baseline WHERE project_id = ?", [project_id])

    # --- analytics ---------------------------------------------------------------------
    def analytics(self, project_id: str | None = None) -> dict[str, Any]:
        where, params = ("WHERE project_id = ?", [project_id]) if project_id else ("", [])
        runs = self.db.query(
            f"SELECT id, project_id, status, summary, created_at, started_at, finished_at FROM runs {where} "
            "ORDER BY created_at DESC LIMIT 60", params)
        finished = [r for r in runs if r["status"] in ("passed", "failed", "incomplete")]
        issues_where = "WHERE i.status = 'open'" + (" AND i.project_id = ?" if project_id else "")
        latest = {}
        for run in finished:  # "open issues" always means: as of each project's latest finished run
            latest.setdefault(run["project_id"], run["id"])
        latest_ids = list(latest.values())
        marks = ", ".join("?" for _ in latest_ids) or "''"
        open_issues = self.db.query(
            f"SELECT severity, kind, url, title FROM issues i {issues_where} AND i.run_id IN ({marks})",
            [*params, *latest_ids])
        by_severity: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        by_page: dict[str, int] = {}
        for issue in open_issues:
            by_severity[issue["severity"]] = by_severity.get(issue["severity"], 0) + 1
            by_kind[issue["kind"]] = by_kind.get(issue["kind"], 0) + 1
            page = urlsplit(issue["url"]).path or "/"
            by_page[page] = by_page.get(page, 0) + 1
        flaky = self.db.query(
            f"SELECT r.name, COUNT(*) AS runs, SUM(r.status = 'failed') AS failed FROM results r "
            f"JOIN runs ON runs.id = r.run_id {where.replace('project_id', 'runs.project_id')} "
            "GROUP BY r.name HAVING failed > 0 AND failed < runs ORDER BY failed DESC LIMIT 10", params)
        ai = self.db.query(
            f"SELECT tier, model, COUNT(*) AS calls, SUM(cached) AS hits, SUM(cost_usd) AS cost, "
            f"SUM(tokens_in) AS tokens_in, SUM(tokens_out) AS tokens_out FROM ai_usage {where} GROUP BY tier, model",
            params)
        return {
            "runs": {"total": len(runs), "passed": sum(r["status"] == "passed" for r in runs),
                     "failed": sum(r["status"] == "failed" for r in runs),
                     "pass_rate": round(sum(r["status"] == "passed" for r in finished) / len(finished), 3) if finished else None},
            "trend": [
                {"run_id": r["id"], "at": r["created_at"], "status": r["status"],
                 "issues": ((r.get("summary") or {}).get("issues") or {}).get("total", 0),
                 "by_severity": ((r.get("summary") or {}).get("issues") or {}).get("by_severity", {}),
                 "duration_ms": (r.get("summary") or {}).get("duration_ms", 0),
                 "ai_cost_usd": ((r.get("summary") or {}).get("ai") or {}).get("cost_usd", 0)}
                for r in reversed(runs[:30])
            ],
            "open_issues": {"total": len(open_issues), "by_severity": by_severity, "by_kind": by_kind,
                            "worst_pages": sorted(by_page.items(), key=lambda kv: -kv[1])[:8]},
            "flaky": flaky,
            "ai": {"by_model": [{**{k: v for k, v in a.items() if k != "hits"}, "cached": int(a["hits"] or 0)} for a in ai],
                   "total_cost_usd": round(sum(float(a["cost"] or 0) for a in ai), 6),
                   "calls": sum(int(a["calls"] or 0) for a in ai), "cached": sum(int(a["hits"] or 0) for a in ai)},
        }

    async def shutdown(self) -> None:
        # Runs that are still going are interrupted, not cancelled: nobody chose to stop them, and the next start
        # can resume them (resume_run).
        self._stopping = True
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=15)
        for project_id in {*self._apps, *self._asset_apps}:
            await self._stop_app(project_id)
        for run_id in list(self._managed):
            await self._stop_managed(run_id)
        await self.browser.shutdown()


def _origin_of(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}"


def _origin(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}".lower() if parts.netloc else ""
