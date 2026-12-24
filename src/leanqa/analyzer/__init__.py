"""Static analysis of a project folder: stack, routes, existing tests and a code outline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .data_hints import find_data
from .detect import detect, language_of, walk
from .routes import find_routes
from .tests_import import find_tests
from .treesitter import outline


def analyze_project(path: str | Path, *, with_outline: bool = True) -> dict[str, Any]:
    """Describe a project without running it. Safe on any folder; never raises for odd content."""
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"not a folder: {root}")
    files = list(walk(root))
    analysis = detect(root, files)
    analysis["files"] = len(files)
    notes: dict[str, Any] = {}
    analysis["routes"] = find_routes(root, files, analysis["frameworks"], notes)
    if notes.get("unread_rest_routes") and isinstance(analysis.get("wordpress"), dict):
        analysis["wordpress"]["unread_rest_routes"] = notes["unread_rest_routes"]
    analysis["tests"] = find_tests(root, files)
    analysis["data"] = find_data(root, files)
    analysis["outline"] = outline(root, files) if with_outline else {"available": False, "files": 0, "symbols": []}
    analysis["code_changed_at"] = _newest(files)
    return analysis


def _newest(files: list[Path]) -> float:
    """When the newest source file changed (logs, uploads and caches are not code, so they do not count)."""
    newest = 0.0
    for path in files:
        if language_of(path) is None:
            continue
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return round(newest, 3)


def code_changed_at(path: str | Path) -> float:
    """When the newest source file of a folder changed; 0 when the folder cannot be read."""
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        return 0.0
    return _newest(list(walk(root)))


__all__ = ["analyze_project", "code_changed_at"]
