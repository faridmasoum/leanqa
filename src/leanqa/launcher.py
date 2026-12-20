"""Knowing whether the application under test is really up, and bringing a Docker Compose project up.

Two questions are kept apart on purpose:

* does *something* answer at the URL, and
* is that something *this project* (and not Vite's asset server, another project's container, or a 404)?

Only the second one makes a test run meaningful.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .analyzer.runtime import looks_like_asset_server

Runner = Callable[[list[str], str, float], Awaitable[tuple[int, str]]]  # (argv, cwd, timeout) -> (code, output)


async def run_command(argv: list[str], cwd: str, timeout: float = 60) -> tuple[int, str]:
    """Run a program without a shell and return its exit code and combined output."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd or None, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
        )
    except (FileNotFoundError, PermissionError) as exc:
        return 127, str(exc)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        return 124, f"{argv[0]} did not finish within {int(timeout)} s"
    return process.returncode or 0, out.decode("utf-8", "ignore")


# --- probing ---------------------------------------------------------------------------
@dataclass
class Probe:
    url: str
    answered: bool = False
    status: int = 0
    is_app: bool = False
    reason: str = ""
    retry: bool = False  # e.g. 502 from a proxy whose upstream is still booting

    def describe(self) -> str:
        return self.reason or (f"HTTP {self.status}" if self.answered else "nothing answers")


async def probe(url: str, *, root_expected: bool = False, transport: httpx.AsyncBaseTransport | None = None) -> Probe:
    """Does ``url`` answer, and does it look like the project rather than a stand-in?"""
    result = Probe(url)
    try:
        async with httpx.AsyncClient(timeout=6, verify=False, follow_redirects=True, transport=transport) as client:
            response = await client.get(url, headers={"Accept": "text/html,*/*"})
    except Exception as exc:
        result.reason = f"nothing answers at {url} ({exc.__class__.__name__})"
        return result
    result.answered, result.status = True, response.status_code
    body = response.text[:20000] if "text" in response.headers.get("content-type", "") or not response.headers.get(
        "content-type") else ""
    if looks_like_asset_server(body):
        result.reason = (f"{url} is Vite's asset server (it shows the “Laravel + Vite” placeholder), "
                         "not the application")
        return result
    if response.status_code in (502, 503, 504) or 520 <= response.status_code <= 530:
        # 52x: a tunnel or CDN (Cloudflare) that could not reach the server behind it, as 502 for a proxy
        result.reason, result.retry = f"{url} answers {response.status_code}: the server behind it is not ready", True
        return result
    if response.status_code == 404 and root_expected:
        result.reason = f"{url} answers 404 although the project's code serves “/”: another server owns this port"
        return result
    result.is_app = True
    return result


# --- docker -----------------------------------------------------------------------------
@dataclass
class Container:
    name: str
    ports: list[int]
    project_dir: str = ""
    project: str = ""
    service: str = ""
    state: str = "running"


@dataclass
class Docker:
    runner: Runner = run_command
    _available: tuple[bool, str] | None = field(default=None, repr=False)

    async def available(self) -> tuple[bool, str]:
        if self._available is None:
            if self.runner is run_command and shutil.which("docker") is None:
                self._available = (False, "the docker command is not installed")
            else:
                code, out = await self.runner(["docker", "info", "--format", "{{.ServerVersion}}"], "", 20)
                if code == 0:
                    self._available = (True, out.strip())
                else:  # not cached: Docker may be started while LeanQA keeps running
                    reason = out.strip().splitlines()[-1] if out.strip() else f"exit code {code}"
                    return False, f"Docker is not running ({reason[:200]}). Start Docker Desktop first"
        return self._available

    async def running(self) -> list[Container]:
        code, out = await self.runner(["docker", "ps", "--format", "{{json .}}"], "", 20)
        if code != 0:
            return []
        containers = []
        for line in out.splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            labels = dict(item.split("=", 1) for item in str(row.get("Labels", "")).split(",") if "=" in item)
            containers.append(Container(
                name=str(row.get("Names", "")),
                ports=sorted({int(p) for p in re.findall(r":(\d+)->", str(row.get("Ports", "")))}),
                project_dir=labels.get("com.docker.compose.project.working_dir", ""),
                project=labels.get("com.docker.compose.project", ""),
                service=labels.get("com.docker.compose.service", ""),
            ))
        return containers

    async def compose_ps(self, path: str, files: list[str]) -> list[dict[str, Any]]:
        """Services of this compose project, running or not (``State``, ``Service``, ``Name``)."""
        code, out = await self.runner(["docker", "compose", *_file_args(files), "ps", "--all", "--format", "json"],
                                      path, 30)
        if code != 0:
            return []
        out = out.strip()
        if out.startswith("["):  # older compose prints one array
            try:
                rows = json.loads(out)
                return rows if isinstance(rows, list) else []
            except json.JSONDecodeError:
                return []
        rows = []
        for line in out.splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows

    async def logs(self, path: str, files: list[str], service: str = "", lines: int = 30) -> str:
        argv = ["docker", "compose", *_file_args(files), "logs", "--no-color", "--tail", str(lines)]
        code, out = await self.runner([*argv, service] if service else argv, path, 30)
        return out.strip() if code == 0 else ""

    async def port_owner(self, port: int, project_dir: str) -> Container | None:
        """A running container from *another* project that publishes ``port`` on the host."""
        for container in await self.running():
            # Containers without compose labels are unknown, not foreign: they may well be this project.
            if port in container.ports and container.project_dir and not _same_dir(container.project_dir, project_dir):
                return container
        return None


def _file_args(files: list[str]) -> list[str]:
    """Default files need no ``-f``; anything else (e.g. ``docker-compose.dev.yml``) must be named."""
    from .analyzer.runtime import COMPOSE_FILES, OVERRIDE_FILES

    if not files or all(f in COMPOSE_FILES or f in OVERRIDE_FILES for f in files):
        return []
    return [arg for f in files for arg in ("-f", f)]


def _same_dir(a: str, b: str) -> bool:
    """Same folder, or one inside the other (a monorepo's compose file usually sits above the app)."""
    if not a or not b:
        return False
    try:
        pa, pb = Path(a).resolve(), Path(b).resolve()
    except OSError:
        return a.rstrip("/") == b.rstrip("/")
    return pa == pb or pa in pb.parents or pb in pa.parents


def is_compose_command(command: str) -> bool:
    return bool(re.match(r"^\s*(docker\s+compose|docker-compose)\b", command or ""))


def compose_files_in(command: str) -> list[str]:
    return re.findall(r"(?:-f|--file)[= ]\s*(\S+)", command or "")


def published_ports(analysis: dict[str, Any]) -> list[tuple[str, int]]:
    """(service, host port) for every port the project's compose file publishes."""
    compose = (analysis.get("runtime") or {}).get("compose") or {}
    out = []
    for service in compose.get("services") or []:
        for mapping in service.get("ports") or []:
            try:
                out.append((service["name"], int(str(mapping).split(":")[0])))
            except ValueError:
                continue
    return out


def url_port(url: str) -> int:
    parts = urlsplit(url)
    return parts.port or (443 if parts.scheme == "https" else 80)


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"
