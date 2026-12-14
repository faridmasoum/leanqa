"""Last resort for "where does this app run?": show a model a small, secret-free digest of the project.

Called only when the local analysis is unsure, or when the URL it chose turns out to be the wrong server.
The answer is validated before use: only local URLs, and only start commands from known launchers.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..ai.router import AiRouter
from .detect import SKIP_DIRS, read
from .runtime import COMPOSE_FILES, ENV_FILES, is_local_host

SECRET_KEY = re.compile(r"PASS|SECRET|KEY|TOKEN|PRIVATE|CREDENTIAL|DSN|AUTH", re.I)
SAFE_COMMAND = re.compile(
    r"^(?:cd [\w./-]+ && )?(?:docker compose|docker-compose|npm (?:run [\w:.-]+|start)|pnpm (?:run )?[\w:.-]+|"
    r"yarn (?:run )?[\w:.-]+|bun run [\w:.-]+|php artisan serve|symfony serve|python3? manage\.py runserver|"
    r"uvicorn |flask |bin/rails server|rails server|go run|cargo run|mix phx\.server|dotnet run|"
    r"\./mvnw spring-boot:run|\./gradlew bootRun|python3? -m http\.server)[\w\s:=./@-]*$"
)
MAX_DIGEST = 14000


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "\n…"


def _masked_env(text: str) -> str:
    lines = []
    for line in text.splitlines():
        match = re.match(r"^\s*([A-Za-z_]\w*)\s*=", line)
        if not match:
            continue
        lines.append(f"{match.group(1)}=***" if SECRET_KEY.search(match.group(1)) else line.strip())
    return "\n".join(lines)


def _masked_yaml(text: str) -> str:
    """Compose files may hold passwords: mask values of secret-looking keys."""
    return re.sub(rf"^(\s*-?\s*[\"']?\w*(?:{SECRET_KEY.pattern})\w*[\"']?\s*[:=]\s*).+$", r"\1***", text,
                  flags=re.M | re.I)


def digest(root: Path, analysis: dict[str, Any], problem: str = "") -> str:
    """A few KB that describe how the project is started and served. Secrets are masked."""
    parts: list[str] = []
    top = sorted(p.name + ("/" if p.is_dir() else "") for p in root.iterdir()
                 if p.name not in SKIP_DIRS and not p.name.startswith(".git"))[:80]
    parts.append("Top-level entries: " + " ".join(top))
    parts.append(f"Detected frameworks: {', '.join(analysis.get('frameworks') or []) or 'none'}")
    for cand in (analysis.get("start") or [])[:4]:
        parts.append(f"Local guess: {cand.get('base_url')} via `{cand.get('command') or '-'}` "
                     f"({'; '.join(cand.get('evidence') or [])})")
    if problem:
        parts.append(f"Problem: {problem}")
    for name in COMPOSE_FILES:
        if (root / name).is_file():
            parts.append(f"--- {name}\n{_clip(_masked_yaml(read(root / name)), 4000)}")
            break
    for name in ENV_FILES:
        text = _masked_env(read(root / name))
        if text:
            parts.append(f"--- {name} (secrets masked)\n{_clip(text, 1500)}")
    package = read(root / "package.json")
    if package:
        match = re.search(r'"scripts"\s*:\s*\{[^}]*\}', package, re.S)
        if match:
            parts.append(f"--- package.json scripts\n{_clip(match.group(0), 1200)}")
    makefile = read(root / "Makefile")
    if makefile:
        parts.append("--- Makefile targets\n" + " ".join(re.findall(r"^([\w.-]+):", makefile, re.M)[:40]))
    for name in ("README.md", "readme.md", "README"):
        text = read(root / name)
        if text:
            section = re.search(r"(?ims)^#+\s*(?:getting started|installation|setup|running|run|usage|local|"
                                r"development|docker)[^\n]*\n(.*?)(?=^#+\s|\Z)", text)
            parts.append(f"--- {name} (setup section)\n{_clip(section.group(0) if section else text, 2000)}")
            break
    for conf in list(root.glob("docker/**/*.conf"))[:2] + list(root.glob("nginx*.conf"))[:1]:
        servers = re.findall(r"(?:listen|server_name|root|proxy_pass)\s+[^;]+;", read(conf))
        if servers:
            parts.append(f"--- {conf.relative_to(root)}\n" + "\n".join(servers[:12]))
    routes = [r["path"] for r in analysis.get("routes") or [] if r.get("method") in ("PAGE", "GET")][:25]
    if routes:
        parts.append("Page routes found in the code: " + " ".join(routes))
    return _clip("\n\n".join(parts), MAX_DIGEST)


PROMPT = """You are helping a browser-testing tool find where a developer's web application runs on their machine.
Use only the project facts below. Answer with JSON only:
{{"base_url": "http://localhost:PORT[/path]", "start_command": "command that starts it from the project folder, or empty",
"base_path": "path prefix the UI lives under, or empty", "page_routes": ["up to 15 page paths, no API routes"],
"reason": "one sentence"}}
Rules: the base_url is where a person would open the UI in a browser (for Docker Compose: the host port of the web
server/proxy service, not a database, debugger, or a Vite/webpack asset server). Prefer `docker compose up -d` when the
project is meant to run in Docker.

{digest}
"""


def validate(answer: Any) -> dict[str, Any] | None:
    if not isinstance(answer, dict):
        return None
    url = str(answer.get("base_url") or "").strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or not is_local_host(url):
        return None
    command = re.sub(r"\s+", " ", str(answer.get("start_command") or "").strip())
    safe = bool(command) and bool(SAFE_COMMAND.match(command)) and not re.search(r"[;|&`$<>]", command.replace(" && ", " "))
    base_path = str(answer.get("base_path") or "").strip()
    base_path = "/" + base_path.strip("/") if base_path.strip("/") else ""
    routes = [r for r in answer.get("page_routes") or [] if isinstance(r, str) and r.startswith("/") and len(r) < 120]
    return {
        "base_url": url.replace("://0.0.0.0", "://localhost"), "start_command": command if safe else "",
        "suggested_command": command if command and not safe else "", "base_path": base_path,
        "page_routes": routes[:15], "reason": str(answer.get("reason") or "")[:300],
    }


async def resolve_with_ai(router: AiRouter, root: Path, analysis: dict[str, Any], *, problem: str = "",
                          run_id: str = "", project_id: str = "") -> dict[str, Any] | None:
    """Ask the model ladder (cheapest model first, then the coding agent). ``None`` when nobody could help."""
    if not router.can_ask_text(run_id):
        return None
    answer = await router.ask_json(
        "find_app_url", PROMPT.format(digest=digest(root, analysis, problem)), run_id=run_id, project_id=project_id,
        max_tokens=700, accept=lambda parsed: validate(parsed) is not None,
    )
    return validate(answer)
