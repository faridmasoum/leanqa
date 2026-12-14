"""Static analysis of a project folder: stack, routes, existing tests and a code outline."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .data_hints import find_data
from .detect import detect, walk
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
    analysis["routes"] = find_routes(root, files, analysis["frameworks"])
    analysis["tests"] = find_tests(root, files)
    analysis["data"] = find_data(root, files)
    analysis["outline"] = outline(root, files) if with_outline else {"available": False, "files": 0, "symbols": []}
    return analysis


__all__ = ["analyze_project"]
