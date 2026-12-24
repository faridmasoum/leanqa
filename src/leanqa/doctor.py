"""Why an agent does or does not see LeanQA's MCP server.

Used by ``leanqa doctor`` (the "Agent connection" part), the MCP tool ``doctor`` and ``GET /api/doctor``. Each
check is (good, text, fix): good True passes, None is a warning, False is a fault the fix line explains.
Blocking (urllib); the server calls it in a thread so its own probe can be answered.
"""

from __future__ import annotations

import json
import shutil
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import agents

Check = tuple[bool | None, str, str]


def _probe_health(port: int) -> tuple[str, dict[str, Any]]:
    """("leanqa", health) | ("other", {}) | ("none", {}) for whatever listens on 127.0.0.1:port."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as answer:
            body = json.loads(answer.read() or b"{}")
        if isinstance(body, dict) and body.get("ok") and "version" in body:
            return "leanqa", body
        return "other", {}
    except urllib.error.HTTPError:
        return "other", {}
    except (OSError, ValueError):
        with socket.socket() as sock:
            sock.settimeout(1)
            return ("other" if sock.connect_ex(("127.0.0.1", port)) == 0 else "none"), {}


def _probe_mcp(url: str) -> str:
    """The server name an MCP initialize at ``url`` answers with, or an error text starting with '!'."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "leanqa-doctor", "version": "1"}}})
    request = urllib.request.Request(url, data=body.encode(), method="POST", headers={
        "content-type": "application/json", "accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            text = answer.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return f"!HTTP {exc.code}"
    except OSError as exc:
        return f"!{exc}"
    for line in text.splitlines() or [text]:  # JSON, or an event stream's data: line
        line = line.removeprefix("data:").strip()
        try:
            return str(json.loads(line)["result"]["serverInfo"]["name"])
        except (ValueError, KeyError, TypeError):
            continue
    return "!no initialize answer"


def agent_checks(host: str, port: int, project: Path, home: Path | None = None, *,
                 in_server: bool = False) -> list[Check]:
    """The agent-connection checks for a session started in ``project``. ``in_server``: called by the server on
    ``port`` itself (it is running; its own MCP endpoint is not probed again)."""
    home = home or Path.home()
    project = project.resolve()
    url = agents.mcp_url(host, port)
    checks: list[Check] = []
    running = in_server
    if in_server:
        checks.append((True, f"LeanQA answers on port {port}", ""))
    else:
        kind, health = _probe_health(port)
        running = kind == "leanqa"
        if kind == "leanqa":
            checks.append((True, f"LeanQA {health.get('version')} answers on port {port}", ""))
            name = _probe_mcp(url)
            checks.append((name == agents.NAME, f"MCP endpoint {url} answers initialize as {name!r}"
                           if not name.startswith("!") else f"MCP endpoint {url} does not answer: {name[1:]}",
                           "Restart LeanQA (leanqa up); if it persists, run `leanqa up` in a terminal and read its "
                           "output."))
        elif kind == "other":
            checks.append((False, f"Port {port} is held by another program, not LeanQA",
                           "Stop that program, or start LeanQA on another port (LEANQA_PORT=7879 leanqa up) and "
                           "register that address: leanqa install-mcp."))
        else:
            checks.append((False, f"No LeanQA server answers on port {port}: agents set up with the HTTP address "
                                  "see no tools",
                           "Start it: leanqa up (agents set up over stdio start LeanQA themselves)."))
    found = agents.find_entries(project, home)
    if not found:
        checks.append((False, f"No agent config on this machine names {agents.NAME!r} for sessions in {project}",
                       "Register it: leanqa install-mcp (the default client writes .mcp.json in this folder; add "
                       "--scope user for every folder), then restart the agent session."))
    for item in found:
        where = f"{item.client.label} ({item.scope}, {item.path})"
        if item.url:
            entry_port = agents.port_of(item.url)
            same = entry_port == port
            checks.append((same, f"{where} → {item.url}" + ("" if same else f": LeanQA is on port {port}"),
                           f"Point it at {url}: leanqa install-mcp --client {item.client.id} --scope "
                           f"{'user' if item.scope == 'local' else item.scope}"))
            if same and not running:
                checks.append((False, f"{where} needs the server running", "Start it: leanqa up"))
        elif item.command:
            resolved = shutil.which(item.command) or (item.command if Path(item.command).exists() else None)
            checks.append((bool(resolved), f"{where} starts: {item.command} {' '.join(item.value.get('args') or [])}"
                           + ("" if resolved else " (not found)"),
                           "Use the full path the agent can run: leanqa install-mcp --stdio"))
        else:
            checks.append((False, f"{where} has neither an address nor a command",
                           f"Rewrite it: leanqa install-mcp --client {item.client.id}"))
        if item.approval == "declined":
            checks.append((False, f"{item.client.label} was told not to load {agents.NAME!r} from {item.path}",
                           f"Run `{agents.CLI_AGENT_BINARY} mcp reset-project-choices` in this folder, then restart the session "
                           "and approve it."))
        elif item.approval == "pending":
            checks.append((None, f"{item.client.label} asks to approve {agents.NAME!r} from {item.path} when a session "
                                 "starts in this folder",
                           "Approve it when asked (or run /mcp in the session)."))
    cli_agent = agents.BY_ID[agents.CLI_AGENT_ID]
    if found and not any(f.client.id == cli_agent.id for f in found) and shutil.which(agents.CLI_AGENT_BINARY):
        checks.append((None, f"{cli_agent.label} is installed but has no LeanQA entry for this folder",
                       f"leanqa install-mcp --client {cli_agent.id}"))
    checks.append((None, "Agents read MCP servers when a session starts: after any change here, start a new session "
                         f"({cli_agent.label}: `{agents.CLI_AGENT_BINARY} mcp list` shows what it sees)", ""))
    return checks


def render(checks: list[Check]) -> str:
    """Plain text for agents: one line per check, the fix indented under a fault."""
    marks = {True: "ok", None: "note", False: "FAIL"}
    lines = []
    for good, text, fix in checks:
        lines.append(f"[{marks[good]}] {text}")
        if fix and not good:
            lines.append(f"    fix: {fix}")
    return "\n".join(lines)
