"""Which build of the app a run tested, so its results can be tied to a version.

A run against an old checkout reports defects that were fixed long ago; without knowing what was tested nobody can
tell. The build is read once, while the start page is open, from the first source that answers:

1. ``app.version_url`` in the project file: a text or JSON answer (a version, a commit, a build number);
2. ``app.version_command``: run in the project folder, its first line of output;
3. git: the commit (short hash, date, and "dirty" when files are changed) of the folder that serves the address
   (found from the process listening on a local port), else of the project folder when the run was bound to it
   by folder; a run bound only by its address whose server cannot be traced shows no commit, never another
   checkout's;
4. always, as well: a hash of the start page's own scripts and stylesheets (their addresses carry the bundler's
   content hashes) and its ``<meta name="version">`` / ``generator``.

The result goes into the run (``runs.build`` and ``summary.build``) and the first line of every report.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from playwright.async_api import Page

if TYPE_CHECKING:
    from .context import RunContext

ASSETS_JS = r"""() => {
  const same = (u) => { try { return new URL(u, location.href).origin === location.origin; } catch (e) { return false; } };
  const assets = [...document.querySelectorAll('script[src], link[rel=stylesheet][href], link[rel=modulepreload][href]')]
    .map((el) => el.getAttribute('src') || el.getAttribute('href')).filter(same).sort();
  const meta = (name) => (document.querySelector(`meta[name="${name}" i]`) || {}).content || '';
  return { assets, version: meta('version') || meta('app-version') || meta('build') || '', generator: meta('generator') };
}"""
VERSION_KEYS = ("version", "app_version", "appVersion", "build", "commit", "sha", "git_sha", "revision", "release")


def _git(folder: str, *args: str) -> str:
    try:
        done = subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0", "[::1]")


def _run(args: list[str]) -> str:
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def served_folder(url: str) -> str:
    """The git checkout that serves a local address: the working folder of the process listening on its port,
    up to its repository's top. "" when it cannot be told (a remote host, Docker, a server started outside any
    checkout, no permission). Never raises."""
    import os
    import sys
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return ""
    if host not in LOCAL_HOSTS:
        return ""
    pids = [p for p in _run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]).split() if p.isdigit()]
    for pid in dict.fromkeys(pids):
        if int(pid) == os.getpid():
            continue  # LeanQA itself
        cwd = ""
        if sys.platform.startswith("linux"):
            try:
                cwd = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                cwd = ""
        if not cwd:
            for line in _run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"]).splitlines():
                if line.startswith("n"):
                    cwd = line[1:]
        if cwd and cwd != "/" and Path(cwd).is_dir():
            top = _git(cwd, "rev-parse", "--show-toplevel")
            if top:
                return str(Path(top).resolve())
    return ""


def _same_folder(a: str, b: str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return a == b


def git_build(folder: str) -> dict[str, Any]:
    """The commit a project folder is on: short hash, commit date, branch and whether files are changed."""
    if not folder or not Path(folder).is_dir():
        return {}
    commit = _git(folder, "rev-parse", "--short=10", "HEAD")
    if not commit:
        return {}
    return {"commit": commit, "date": _git(folder, "log", "-1", "--format=%cs"),
            "branch": _git(folder, "rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(_git(folder, "status", "--porcelain", "--untracked-files=no"))}


def _version_from(text: str) -> str:
    """A version out of an answer: a JSON field named like one, else the first line of text."""
    text = (text or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        return text.splitlines()[0][:80] if text else ""
    if isinstance(data, dict):
        for key in VERSION_KEYS:
            if data.get(key):
                return str(data[key])[:80]
        for value in data.values():
            if isinstance(value, dict):
                found = _version_from(json.dumps(value))
                if found:
                    return found
    return str(data)[:80] if isinstance(data, (str, int, float)) else ""


async def _command(command: str, folder: str) -> str:
    def run() -> str:
        try:
            done = subprocess.run(command, shell=True, cwd=folder or None, capture_output=True, text=True,
                                  timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            return ""
        return done.stdout.strip().splitlines()[0][:80] if done.returncode == 0 and done.stdout.strip() else ""
    return await asyncio.to_thread(run)


async def detect(ctx: RunContext, page: Page) -> dict[str, Any]:
    """The build under test (see the module's docstring). ``label`` is the one line the reports show."""
    app = ctx.spec.app if ctx.spec is not None else None
    folder = str((ctx.project or {}).get("path") or "")
    build: dict[str, Any] = {}
    if app is not None and app.version_url:
        try:
            text = await page.evaluate("async (u) => { try { const r = await fetch(u, {credentials: 'include'}); "
                                       "return r.ok ? (await r.text()).slice(0, 4000) : ''; } catch (e) { return ''; } }",
                                       ctx.resolve(app.version_url))
        except Exception:
            text = ""
        if _version_from(text):
            build.update(version=_version_from(text), source="version_url")
    if not build and app is not None and app.version_command:
        out = await _command(app.version_command, folder)
        if out:
            build.update(version=out, source="version_command")
    # Which checkout's commit: the one serving the address wins; a run bound only by its address (several
    # checkouts take turns on a port) never borrows the project folder's commit.
    served = await asyncio.to_thread(served_folder, ctx.base_url)
    project_top = await asyncio.to_thread(_git, folder, "rev-parse", "--show-toplevel") if folder else ""
    git_folder = folder
    if served:
        git_folder = served
        if project_top and not _same_folder(served, project_top):
            build["served_from"] = served
            ctx.notice("served-elsewhere", "The address is served from another checkout than the project's folder",
                       f"{ctx.base_url} is served from {served}, not from the project folder {folder}: the build "
                       "shown is the served one. Pass project_path with that folder so its runs, history and "
                       "settings are its own.")
            ctx.log(f"build: {ctx.base_url} is served from {served}, not from the project folder {folder}",
                    "warning")
    elif (ctx.options or {}).get("bound_by") == "address" and folder:
        git_folder = ""
        build["unconfirmed"] = True
        ctx.log(f"build: could not tell which folder serves {ctx.base_url} and the run was bound by its address "
                f"only: the commit of {folder} is not shown")
    git = await asyncio.to_thread(git_build, git_folder) if git_folder else {}
    if git:
        build.update({f"git_{k}": v for k, v in git.items()})
        build.setdefault("source", "git")
    try:
        page_info = await page.evaluate(ASSETS_JS)
    except Exception:
        page_info = {"assets": [], "version": "", "generator": ""}
    if page_info.get("assets"):
        build["assets"] = hashlib.sha1("\n".join(page_info["assets"]).encode()).hexdigest()[:10]
    if page_info.get("version") and "version" not in build:
        build.update(version=page_info["version"][:80], source=build.get("source") or "meta")
    if page_info.get("generator"):
        build["generator"] = page_info["generator"][:80]
    build.setdefault("source", "assets" if build.get("assets") else "unknown")
    build["label"] = label(build)
    return build


def label(build: dict[str, Any]) -> str:
    """One line: "v2.4.1 · commit 3f9c2a1b7e (2026-12-01, uncommitted changes) · assets 1a2b3c4d5e"."""
    parts = []
    if build.get("version"):
        parts.append(str(build["version"]))
    if build.get("git_commit"):
        extra = ", ".join(filter(None, [build.get("git_date"), build.get("git_branch"),
                                        "uncommitted changes" if build.get("git_dirty") else "",
                                        f"served from {build['served_from']}" if build.get("served_from") else ""]))
        parts.append(f"commit {build['git_commit']}" + (f" ({extra})" if extra else ""))
    if build.get("assets"):
        parts.append(f"assets {build['assets']}")
    if build.get("unconfirmed"):
        why = ("commit not shown: which folder serves this address could not be confirmed, and the run named no "
               "folder; pass project_path")
        return " · ".join(parts) + f" ({why})" if parts else f"unknown ({why})"
    return " · ".join(parts) or "unknown (set app.version_url or app.version_command in leanqa.yml)"


def same_build(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two runs tested the same build: the same version/commit, or (without either) the same assets."""
    if not a or not b:
        return False
    for key in ("version", "git_commit"):
        if a.get(key) or b.get(key):
            return a.get(key) == b.get(key) and a.get("git_dirty") == b.get("git_dirty")
    return bool(a.get("assets")) and a.get("assets") == b.get("assets")


__all__ = ["detect", "git_build", "label", "same_build", "served_folder"]
