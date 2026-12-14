"""Which pages a change can affect: changed files (``git diff --name-only``) mapped to routes.

A run after a small change then tests those pages first, or only them. The mapping is read from the code without
running it: a route's own file, a Laravel controller or view, an Inertia page, a file-based route. A file that maps
to no page (a layout, a stylesheet, a config file) is returned as unmapped: it can affect every page.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .detect import read

VIEW_CALL = r"(?:view|View::make|response\(\)->view)\(\s*['\"]{name}['\"]"
COMPONENT_CALL = r"(?:Inertia::render|inertia|Route::inertia\([^,]+,)\s*\(?\s*['\"]{name}['\"]"


def _page_routes(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in analysis.get("routes") or []
            if isinstance(r, dict) and r.get("method") in ("GET", "PAGE", "ANY")]


def _blade_name(rel: str) -> str:
    match = re.search(r"resources/views/(.+)\.blade\.php$", rel)
    return match.group(1).replace("/", ".") if match else ""


def _component_name(rel: str) -> str:
    match = re.search(r"resources/js/(?:Pages|pages)/(.+)\.(vue|tsx|jsx|svelte|ts|js)$", rel)
    return match.group(1) if match else ""


def _controllers_using(root: Path, pattern: str) -> set[str]:
    """Controller class names whose file contains ``pattern``."""
    found: set[str] = set()
    folder = root / "app" / "Http" / "Controllers"
    if not folder.is_dir():
        return found
    regex = re.compile(pattern)
    for path in folder.rglob("*.php"):
        if regex.search(read(path)):
            found.add(path.stem)
    return found


def routes_for_files(project_path: str, analysis: dict[str, Any], changed: list[str]) -> tuple[list[str], list[str]]:
    """``(paths, unmapped)``: the route paths the changed files lead to, and the files that lead to none."""
    routes = _page_routes(analysis)
    root = Path(project_path).expanduser() if project_path else None
    paths: list[str] = []
    unmapped: list[str] = []
    for raw in changed:
        rel = raw.strip().lstrip("./").replace("\\", "/")
        if not rel:
            continue
        hits = [r["path"] for r in routes if r.get("file") == rel and r.get("framework") not in ("Laravel", "Router")]
        stem = Path(rel).stem
        if not hits and rel.endswith(".php") and "/Controllers/" in rel:
            hits = [r["path"] for r in routes if r.get("controller") == stem]
        blade = _blade_name(rel)
        if not hits and blade:
            hits = [r["path"] for r in routes if r.get("view") == blade]
            if root is not None:
                users = _controllers_using(root, VIEW_CALL.format(name=re.escape(blade)))
                hits += [r["path"] for r in routes if r.get("controller") in users]
        component = _component_name(rel)
        if not hits and component:
            hits = [r["path"] for r in routes if r.get("component") == component]
            if root is not None:
                users = _controllers_using(root, COMPONENT_CALL.format(name=re.escape(component)))
                hits += [r["path"] for r in routes if r.get("controller") in users]
        if not hits and re.search(r"(^|/)routes/[\w-]+\.php$", rel):
            hits = [r["path"] for r in routes if r.get("file") == rel]
        if hits:
            paths += hits
        elif not re.search(r"(^|/)(tests?|spec|docs?|database/(migrations|factories))/|\.(md|txt)$", rel):
            unmapped.append(rel)  # may change every page (or something LeanQA cannot see): test everything
    return list(dict.fromkeys(paths)), unmapped
