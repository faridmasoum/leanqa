"""Reading what a run saved: the text of an inspection, the list of a run's files, and one file in parts.

A client reads a run's artifacts through these instead of through the file system, so it also works when LeanQA runs
in a container or on another machine. Only files directly inside the run's own artifact folder are ever read.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..core import LeanQA

log = logging.getLogger("leanqa.mcp")

IMAGE_TYPES = {".jpg": "jpeg", ".jpeg": "jpeg", ".png": "png", ".webp": "webp"}
LINE_FILES = (".jsonl", ".txt", ".yml", ".yaml", ".log", ".csv")  # read line by line; the rest by characters
TEXT_FILES = (*LINE_FILES, ".html", ".json", ".har", ".xml", ".md")
DEFAULT_LINES, MAX_LINES = 80, 400
DEFAULT_CHARS, MAX_CHARS = 12_000, 40_000
REPLY_MAX = 40_000  # characters of one reply, whatever was asked
SNIPPETS, AROUND = 20, 150  # a search in a file read by characters: this many places, this much text around each

KINDS = {"network.jsonl": "every request of the run, one JSON object per line",
         "network.har": "the requests as a HAR 1.2 file (capture_network: full)",
         "console.jsonl": "console messages and uncaught errors, one JSON object per line"}


class ArtifactError(ValueError):
    """The file asked for cannot be given; ``code`` is the failure code of the reply."""

    def __init__(self, message: str, code: str = "invalid_argument"):
        super().__init__(message)
        self.code = code


def run_folder(core: LeanQA, run_id: str) -> Path:
    core.run(run_id)  # NotFound for an unknown run
    return core.settings.artifacts_dir / run_id


def _files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((f for f in folder.iterdir() if f.is_file() and not f.name.startswith(".")),
                  key=lambda f: (f.stat().st_mtime, f.name))


def _size(count: int) -> str:
    return f"{count} B" if count < 1024 else f"{count / 1024:.0f} KB" if count < 1024 * 1024 else \
        f"{count / 1024 / 1024:.1f} MB"


def _what(file: Path) -> str:
    name = file.name
    if name in KINDS:
        return KINDS[name]
    if file.suffix.lower() in IMAGE_TYPES:
        return "screenshot (returned as an image)"
    if name.startswith("inspect-"):
        return {".json": "an inspection: page facts, speed, cookies, storage", ".txt": "the page's visible text",
                ".yml": "the page's accessibility outline", ".html": "the page's markup"}.get(file.suffix, "inspection")
    if file.suffix == ".html":
        return "the page's markup when a step failed or an issue was filed"
    return {".zip": "browser trace", ".webm": "video"}.get(file.suffix, "file")


def artifact_list(core: LeanQA, run_id: str) -> str:
    """One line per file the run saved, oldest first, with its size and what it holds."""
    files = _files(run_folder(core, run_id))
    if not files:
        return f"Run {run_id} saved no files."
    lines = [f"Run {run_id} saved {len(files)} file(s). Read one with get_artifact(run_id='{run_id}', name='NAME'):"]
    lines += [f"- {f.name} ({_size(f.stat().st_size)}): {_what(f)}" for f in files[:120]]
    if len(files) > 120:
        lines.append(f"({len(files) - 120} more not listed)")
    return "\n".join(lines)


def find_file(core: LeanQA, run_id: str, name: str) -> Path:
    """The file ``name`` of the run. A name is a plain file name (the ``RUN_ID/`` in front of a path a report shows
    is accepted): nothing above or outside the run's folder can be named."""
    folder = run_folder(core, run_id).resolve()
    wanted = str(name).strip().replace("\\", "/")
    if wanted.startswith(f"{run_id}/"):
        wanted = wanted[len(run_id) + 1:]
    if not wanted or "/" in wanted or wanted in (".", "..") or wanted.startswith("."):
        log.info("get_artifact: refused the name %r for run %s", str(name)[:80], run_id)
        raise ArtifactError(f"“{str(name)[:80]}” is not a file name of this run: give the name as get_artifact lists it.")
    target = (folder / wanted).resolve()
    if target.parent != folder or not target.is_file():
        raise ArtifactError(f"Run {run_id} has no file named “{wanted}”.", "not_found")
    return target


def read_text_file(target: Path, run_id: str, query: str = "", offset: int = 0, limit: int = 0) -> str:
    """A part of a text file: lines for line files, characters for the rest. ``query`` keeps the lines (or shows the
    places) that contain it, whatever the case. The first line says what part this is and how to read the next."""
    suffix = target.suffix.lower()
    if suffix not in TEXT_FILES:
        raise ArtifactError(f"{target.name} is not a text file or an image; open it from the run's folder: {target}",
                            "not_available")
    text = target.read_text(encoding="utf-8", errors="replace")
    offset = max(0, int(offset or 0))
    needle = str(query or "").strip().lower()
    call = f"get_artifact(run_id='{run_id}', name='{target.name}'" + (f", query='{query}'" if needle else "")
    if suffix in LINE_FILES:
        rows = text.splitlines()
        kept = [row for row in rows if needle in row.lower()] if needle else rows
        count = min(MAX_LINES, int(limit) if limit and limit > 0 else DEFAULT_LINES)
        part = kept[offset:offset + count]
        body = "\n".join(part)
        while len(body) > REPLY_MAX and len(part) > 1:  # long lines: fewer of them, never a cut line
            part = part[:len(part) // 2]
            body = "\n".join(part)
        end = offset + len(part)
        head = (f"{target.name}: lines {offset + 1}-{end} of {len(kept)}"
                + (f" that contain “{query}” (of {len(rows)} lines)" if needle else "") if part
                else f"{target.name}: no line" + (f" contains “{query}”" if needle else f" at offset {offset}")
                + f" ({len(rows)} lines)")
        more = f"\nNEXT: {call}, offset={end}) for the next lines." if end < len(kept) else ""
        return f"{head}\n{body[:REPLY_MAX]}{more}" if part else head
    count = min(MAX_CHARS, int(limit) if limit and limit > 0 else DEFAULT_CHARS)
    if needle:
        low, places, at = text.lower(), [], 0
        while len(places) < offset + SNIPPETS and (at := low.find(needle, at)) != -1:
            places.append(at)
            at += len(needle)
        total = low.count(needle)
        shown = places[offset:offset + SNIPPETS]
        if not shown:
            return f"{target.name}: “{query}” is not in the file ({len(text)} characters)." if not total else \
                f"{target.name}: no more places ({total} in all)."
        parts = [f"[at {p}] {text[max(0, p - AROUND):p + len(needle) + AROUND]}" for p in shown]
        more = (f"\nNEXT: {call}, offset={offset + len(shown)}) for more places; "
                f"get_artifact(run_id='{run_id}', name='{target.name}', offset=<at>) reads from one."
                if offset + len(shown) < total else "")
        return (f"{target.name}: places {offset + 1}-{offset + len(shown)} of {total} that contain “{query}”\n"
                + "\n".join(parts)[:REPLY_MAX] + more)
    part = text[offset:offset + count]
    end = offset + len(part)
    more = f"\nNEXT: {call}, offset={end}) for the next part." if end < len(text) else ""
    return f"{target.name}: characters {offset}-{end} of {len(text)}\n{part}{more}"


def _console_counts(folder: Path) -> tuple[dict[str, int], str]:
    """How many console records of each level the run has, and the first error's text."""
    counts: dict[str, int] = {}
    first = ""
    path = folder / "console.jsonl"
    if not path.is_file():
        return counts, first
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        level = str(row.get("level") or "")
        counts[level] = counts.get(level, 0) + 1
        if not first and level in ("error", "pageerror"):
            first = str(row.get("text") or "")[:200]
    return counts, first


def _latest_inspection(folder: Path) -> dict[str, Any] | None:
    found = [f for f in _files(folder) if f.name.startswith("inspect-") and f.suffix == ".json"]
    for file in reversed(found):
        try:
            return {**json.loads(file.read_text(encoding="utf-8")), "file": file.name}
        except ValueError:
            continue
    return None


def inspection_text(core: LeanQA, run_id: str) -> str:
    """What the run's (last) inspect step found, in a few lines, and the files that hold the rest. "" when the run
    has no inspection."""
    folder = run_folder(core, run_id)
    found = _latest_inspection(folder)
    if found is None:
        return ""
    lines = [f"INSPECTED {found.get('url', '')} ({found.get('viewport', '')})",
             f"TITLE: “{found.get('title', '')}” · lang {found.get('lang') or 'not set'} · "
             f"{found.get('charset') or 'no charset'} · doctype {found.get('doctype') or 'missing'}"]
    counts = found.get("counts") or {}
    if counts:
        lines.append("PAGE: " + ", ".join(f"{counts[k]} {k}" for k in counts))
    headings = found.get("headings") or []
    if headings:
        lines.append("HEADINGS: " + "; ".join(f"h{h['level']} “{h['text']}”" for h in headings[:6])
                     + (f" (+{len(headings) - 6})" if len(headings) > 6 else ""))
    perf = found.get("perf") or {}
    if perf:
        lines.append(f"SPEED: first byte {perf.get('ttfb', 0)} ms, largest paint {perf.get('lcp', 0)} ms, layout "
                     f"shift {perf.get('cls', 0)}, load {perf.get('load', 0)} ms, {perf.get('requests', 0)} requests, "
                     f"{perf.get('transfer_kb', 0)} KB")
    network = ((core.run_detail(run_id).get("summary") or {}).get("network")) or {}
    if network:
        page = next((p for p in network.get("per_page") or [] if p.get("path") == found.get("path")), None)
        slow = "; slowest: " + ", ".join(f"{s.get('path', '')} {s.get('ms') or 0:.0f} ms"
                                         for s in (network.get("slowest") or [])[:3]) if network.get("slowest") else ""
        lines.append(f"NETWORK (whole run): {network.get('requests', 0)} requests, {network.get('failed', 0)} failed, "
                     f"{_size(int(network.get('transfer_bytes') or 0))}"
                     + (f"; this page: {page.get('requests', 0)} requests, {_size(int(page.get('bytes') or 0))}"
                        if page else "") + slow)
    levels, first = _console_counts(folder)
    if levels:
        lines.append("CONSOLE: " + ", ".join(f"{count} {level}" for level, count in sorted(levels.items()))
                     + (f"; first error: {first}" if first else ""))
    else:
        lines.append("CONSOLE: nothing was written")
    cookies = found.get("cookies")
    if cookies is not None:
        def flags(cookie: dict[str, Any]) -> str:
            marks = [m for m, on in (("HttpOnly", cookie.get("http_only")), ("Secure", cookie.get("secure"))) if on]
            if cookie.get("same_site"):
                marks.append(f"SameSite={cookie['same_site']}")
            return f"{cookie.get('name', '')} ({', '.join(marks) or 'no flags'})"
        lines.append("COOKIES (names and flags, never values): " + (", ".join(flags(c) for c in cookies[:12]) or "none")
                     + (f" (+{len(cookies) - 12})" if len(cookies) > 12 else ""))
        for label, key in (("LOCAL STORAGE", "local_storage"), ("SESSION STORAGE", "session_storage")):
            rows = found.get(key) or []
            if rows:
                lines.append(f"{label}: " + ", ".join(f"{r['key']} ({r['chars']} chars)" for r in rows[:12]))
    if found.get("service_worker"):
        lines.append("SERVICE WORKER: one controls this page")
    missing = found.get("missing") or {}
    if missing:
        lines.append("NOT READ: " + "; ".join(f"{k} ({v})" for k, v in missing.items()))
    files = [f for f in _files(folder)]
    lines.append(f"FILES, read with get_artifact(run_id='{run_id}', name='NAME'): "
                 + ", ".join(f"{f.name} ({_size(f.stat().st_size)})" for f in files[:20]))
    return "\n".join(lines)
