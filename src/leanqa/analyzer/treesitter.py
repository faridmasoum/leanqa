"""Language-agnostic code outline using tree-sitter grammars (300+ languages).

The outline is optional context: it makes the project summary richer for the planner and the
panel. Grammars are fetched on first use, so every failure here is swallowed.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from .detect import MARKUP, language_of, read

logger = logging.getLogger(__name__)

MAX_FILES = 120
TIME_BUDGET_S = 12.0


def outline(root: Path, files: list[Path]) -> dict[str, Any]:
    try:
        import tree_sitter_language_pack as pack
    except Exception:
        return {"available": False, "files": 0, "symbols": []}

    sources = [p for p in files if (language_of(p) or "") not in MARKUP and language_of(p)]
    sizes: dict[Path, int] = {}
    for path in sources:
        try:
            sizes[path] = path.stat().st_size
        except OSError:  # listed, then deleted (or a link to nothing): left out, the rest is still outlined
            logger.info("outline: %s is listed but cannot be read; it is left out", path)
    sources = sorted(sizes, key=lambda p: (len(p.parts), -sizes[p]))
    started = time.monotonic()
    symbols: list[dict[str, str]] = []
    parsed = 0
    for path in sources[:MAX_FILES]:
        if time.monotonic() - started > TIME_BUDGET_S:
            break
        try:
            language = pack.detect_language(str(path))
            if not language:
                continue
            result = pack.process(read(path), pack.ProcessConfig(language=language))
        except Exception:
            continue
        parsed += 1
        rel = path.relative_to(root).as_posix()
        for item in (result.structure or [])[:25]:
            name = getattr(item, "name", None)
            if name:
                symbols.append({"name": str(name), "kind": str(getattr(item, "kind", "")).split(".")[-1].lower(), "file": rel})
    return {"available": True, "files": parsed, "symbols": symbols[:600]}
