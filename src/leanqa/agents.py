"""Where coding agents keep their MCP servers, how to add LeanQA there, and how to find it again.

One table (``CLIENTS``) feeds ``leanqa install-mcp``, ``leanqa doctor`` and the docs. The panel's Agents page
(web/src/pages/Agents.tsx) shows the same files and keys; tests/test_round15.py keeps the two in step.

Formats follow each vendor's documentation at the time of writing. The writers merge: other servers in a file
are never touched, and the file is copied once to ``<name>.leanqa-backup`` before LeanQA first changes it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger("leanqa.agents")
NAME = "leanqa"
TOOL_TIMEOUT_S = 30  # one call of an external command-line tool
BACKUP_SUFFIX = ".leanqa-backup"
# The only places the product's own identifiers appear: the installer cannot work without them (the id is typed
# on the command line and stored in configs; the user file, the settings folder and the binary are what it reads,
# writes and runs for that one client).
CLI_AGENT_ID = "claude-code"
CLI_AGENT_USER_FILE = ".claude.json"
CLI_AGENT_SETTINGS_DIR = ".claude"
CLI_AGENT_BINARY = "claude"


@dataclass(frozen=True)
class Client:
    id: str
    label: str
    project_file: str | None  # relative to the project folder
    user_file: str | None  # relative to the home folder
    servers_key: str  # the object that holds the servers ("" = TOML table mcp_servers)
    url_key: str  # the key an HTTP entry keeps its address in
    extra: dict[str, Any] = field(default_factory=dict)  # added to an HTTP entry
    note: str = ""


CLIENTS: tuple[Client, ...] = (
    Client(CLI_AGENT_ID, "CLI agent (.mcp.json)", ".mcp.json", CLI_AGENT_USER_FILE, "mcpServers", "url",
           {"type": "http"},
           "This client reads MCP servers when a session starts: restart the session (or run /mcp) after adding "
           "it. A project's .mcp.json is offered for approval the first time a session starts in that folder."),
    Client("cursor", "Cursor", ".cursor/mcp.json", ".cursor/mcp.json", "mcpServers", "url", {},
           "Restart Cursor or reload MCP servers after saving."),
    Client("windsurf", "Windsurf", None, ".codeium/windsurf/mcp_config.json", "mcpServers", "serverUrl", {},
           "Then press Refresh in the Windsurf MCP panel."),
    Client("vscode", "VS Code (Copilot)", ".vscode/mcp.json", None, "servers", "url", {"type": "http"},
           "Works with Copilot agent mode. Start the server from the MCP view if it does not start by itself."),
    Client("codex", "Codex CLI", None, ".codex/config.toml", "", "url", {},
           "Codex CLI keeps its settings in TOML. If your version only supports local servers, use --stdio."),
    Client("gemini", "Gemini CLI", ".gemini/settings.json", ".gemini/settings.json", "mcpServers", "httpUrl", {},
           "Run /mcp inside Gemini CLI to check the connection."),
)
BY_ID = {client.id: client for client in CLIENTS}


def mcp_url(host: str, port: int) -> str:
    """The address an agent on this machine uses. 127.0.0.1 rather than localhost: localhost can resolve to ::1,
    where LeanQA does not listen by default."""
    host = "127.0.0.1" if host in ("0.0.0.0", "::", "localhost", "") else host
    return f"http://{host}:{port}/mcp"


def stdio_command() -> tuple[str, list[str]]:
    """How an agent starts LeanQA over stdio: the leanqa command when it is on PATH, else this Python."""
    import sys

    found = shutil.which("leanqa")
    return (found, ["mcp"]) if found else (sys.executable, ["-m", "leanqa", "mcp"])


def entry(client: Client, url: str | None, stdio: bool = False) -> dict[str, Any]:
    """The server entry for one client: an HTTP address, or a command for stdio."""
    if stdio:
        command, args = stdio_command()
        return ({"type": "stdio"} if client.id == CLI_AGENT_ID else {}) | {"command": command, "args": args}
    return dict(client.extra) | {client.url_key: url}


def config_path(client: Client, scope: str, project: Path, home: Path) -> Path:
    """The file one scope of a client keeps its servers in; ValueError when the client has no such scope."""
    relative = client.project_file if scope == "project" else client.user_file
    if not relative:
        other = "user" if scope == "project" else "project"
        raise ValueError(f"{client.label} has no {scope} config file; use --scope {other}.")
    return (project if scope == "project" else home) / relative


def _backup(path: Path) -> None:
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.read_text().strip():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a JSON object; LeanQA left it unchanged.")
    return data


def _write_toml_entry(path: Path, value: dict[str, Any]) -> None:
    """Replace or append the [mcp_servers.leanqa] table, leaving the rest of the file as it is."""
    text = path.read_text() if path.exists() else ""
    body = "\n".join(f"{key} = {json.dumps(item)}" for key, item in value.items())
    table = f"[mcp_servers.{NAME}]\n{body}\n"
    pattern = re.compile(rf"^\[mcp_servers\.{NAME}\]\n(?:(?!\[).*\n?)*", re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(table + "\n", text, count=1).rstrip("\n") + "\n"
    else:
        text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + table
    path.write_text(text)


def write_entry(client: Client, path: Path, value: dict[str, Any]) -> str:
    """Merge LeanQA's entry into one config file. Returns "added", "updated" or "unchanged"."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not client.servers_key:
        before = read_toml_entry(path)
        if before == value:
            return "unchanged"
        _backup(path)
        _write_toml_entry(path, value)
        return "updated" if before else "added"
    data = _read_json(path)
    servers = data.setdefault(client.servers_key, {})
    if not isinstance(servers, dict):
        raise ValueError(f"{path}: {client.servers_key} is not an object; LeanQA left the file unchanged.")
    before = servers.get(NAME)
    if before == value:
        return "unchanged"
    _backup(path)
    servers[NAME] = value
    path.write_text(json.dumps(data, indent=2) + "\n")
    return "updated" if before else "added"


def read_toml_entry(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        import tomllib

        table = tomllib.loads(path.read_text()).get("mcp_servers", {}).get(NAME)
    except (ValueError, OSError):
        return None
    return table if isinstance(table, dict) else None


def cli_agent_add_command(url: str | None, scope: str, stdio: bool = False) -> list[str]:
    """The client's own `mcp add` for user (or local) scope, which it writes into its own user config file."""
    if stdio:
        command, args = stdio_command()
        return [CLI_AGENT_BINARY, "mcp", "add", "--scope", scope, NAME, "--", command, *args]
    return [CLI_AGENT_BINARY, "mcp", "add", "--transport", "http", "--scope", scope, NAME, url or ""]


def install(client_id: str, scope: str, project: Path, home: Path, url: str, stdio: bool = False,
            run_binary: bool = True) -> dict[str, Any]:
    """Register LeanQA with one client. Returns {client, scope, path?, command?, action, note}."""
    client = BY_ID.get(client_id)
    if client is None:
        raise ValueError(f"Unknown client {client_id!r}; one of: {', '.join(BY_ID)}.")
    value = entry(client, url, stdio)
    if client.id == CLI_AGENT_ID and scope in ("user", "local"):
        # The client rewrites its user config file while it runs; its own command is the safe writer.
        command = cli_agent_add_command(url, scope, stdio)
        if run_binary and shutil.which(CLI_AGENT_BINARY):
            _run_tool([CLI_AGENT_BINARY, "mcp", "remove", "--scope", scope, NAME])
            done = _run_tool(command)
            if done.returncode != 0:
                raise ValueError(f"`{' '.join(command)}` failed: {(done.stderr or done.stdout).strip()[:300]}")
            return {"client": client.label, "scope": scope, "command": command, "action": "added", "note": client.note}
        return {"client": client.label, "scope": scope, "command": command, "action": "run this command",
                "note": client.note}
    path = config_path(client, scope, project, home)
    action = write_entry(client, path, value)
    return {"client": client.label, "scope": scope, "path": str(path), "action": action, "note": client.note}


def _run_tool(command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run an external command-line tool for at most TOOL_TIMEOUT_S, in its own process group so a timeout
    stops what it started too and the process is reaped. A timeout is a failed call (ValueError)."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               start_new_session=True)
    try:
        out, err = process.communicate(timeout=TOOL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        logger.warning("`%s` ran past %ss: stopping it (pid %s) and everything it started", " ".join(command),
                       TOOL_TIMEOUT_S, process.pid)
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            process.communicate(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            logger.warning("pid %s did not exit within 5s of the kill", process.pid)
        raise ValueError(f"`{' '.join(command)}` did not finish in {TOOL_TIMEOUT_S} seconds and was stopped. "
                         "Run it by hand to see what it waits for.") from None
    return subprocess.CompletedProcess(command, process.returncode, out, err)


@dataclass
class Found:
    client: Client
    scope: str  # project | user | local
    path: Path
    value: dict[str, Any]
    approval: str = ""  # the CLI agent's project entries: approved | declined | pending

    @property
    def url(self) -> str | None:
        address = self.value.get(self.client.url_key) or self.value.get("url") or self.value.get("serverUrl") \
            or self.value.get("httpUrl")
        return address if isinstance(address, str) else None

    @property
    def command(self) -> str | None:
        command = self.value.get("command")
        return command if isinstance(command, str) else None


def _cli_agent_approval(project: Path, home: Path, user_config: dict[str, Any]) -> str:
    """Whether the CLI agent will load the project's .mcp.json entry for LeanQA in that folder."""
    settings: dict[str, Any] = {}
    for name in (f"{CLI_AGENT_SETTINGS_DIR}/settings.json", f"{CLI_AGENT_SETTINGS_DIR}/settings.local.json"):
        try:
            settings |= _read_json(project / name)
        except (ValueError, OSError):
            continue
    record = (user_config.get("projects") or {}).get(str(project)) or {}
    lists = {key: list(settings.get(key) or []) + list(record.get(key) or [])
             for key in ("enabledMcpjsonServers", "disabledMcpjsonServers")}
    if NAME in lists["disabledMcpjsonServers"]:
        return "declined"
    if NAME in lists["enabledMcpjsonServers"] or settings.get("enableAllProjectMcpServers") \
            or record.get("enableAllProjectMcpServers"):
        return "approved"
    return "pending"


def find_entries(project: Path, home: Path) -> list[Found]:
    """Every LeanQA entry an agent on this machine would load for a session started in ``project``."""
    found: list[Found] = []
    user_config: dict[str, Any] = {}
    try:
        user_config = _read_json(home / CLI_AGENT_USER_FILE)
    except (ValueError, OSError):
        pass
    for client in CLIENTS:
        for scope in ("project", "user"):
            try:
                path = config_path(client, scope, project, home)
            except ValueError:
                continue
            if client.id == CLI_AGENT_ID and scope == "user":
                user = (user_config.get("mcpServers") or {}).get(NAME)
                if isinstance(user, dict):
                    found.append(Found(client, "user", path, user))
                local = (((user_config.get("projects") or {}).get(str(project)) or {}).get("mcpServers") or {}).get(NAME)
                if isinstance(local, dict):
                    found.append(Found(client, "local", path, local))
                continue
            if not client.servers_key:
                value = read_toml_entry(path)
            else:
                try:
                    value = (_read_json(path).get(client.servers_key) or {}).get(NAME)
                except (ValueError, OSError):
                    value = None
            if isinstance(value, dict):
                approval = _cli_agent_approval(project, home, user_config) if client.id == CLI_AGENT_ID else ""
                found.append(Found(client, scope, path, value, approval))
    return found


def port_of(url: str) -> int | None:
    try:
        parts = urlsplit(url)
        return parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
