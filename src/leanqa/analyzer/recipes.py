"""Start recipes: can a proposed start command run on this machine, and a suggested project file.

``analyze_project`` proposes how to start an app from its files. A proposal is only worth presenting when it can
actually run here, so each one is checked first (the program exists, dependencies are installed, Docker Compose has
every variable it needs). The suggested ``leanqa.yml`` starts the app on a throwaway database where the framework
makes that possible (Laravel: SQLite in a temporary folder), so a run never touches the developer's own data.
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from .runtime import read_env


def _run(argv: list[str], cwd: Path, timeout: float = 20) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


def check_start(root: Path, candidate: dict[str, Any]) -> list[str]:
    """Why ``candidate`` (a start proposal from the analysis) cannot run here; empty when nothing stops it."""
    command = candidate.get("command") or ""
    if not command:
        return []
    try:
        argv = shlex.split(command)
    except ValueError:
        return ["the command cannot be parsed"]
    problems: list[str] = []
    program = argv[0]
    if candidate.get("kind") == "compose" or program in ("docker", "docker-compose"):
        if shutil.which("docker") is None:
            return ["Docker is not installed"]
        files = [a for i, a in enumerate(argv) if i and argv[i - 1] in ("-f", "--file")]
        code, out = _run(["docker", "compose", *[x for f in files for x in ("-f", f)], "config", "-q"], root)
        if code != 0:
            last = [line for line in out.splitlines() if line.strip()][-1:] or [f"exit code {code}"]
            problems.append(f"`docker compose config` fails: {last[0][:240]}")
        return problems
    if shutil.which(program) is None and not (root / program).exists():
        problems.append(f"`{program}` is not installed")
    if "artisan" in argv:
        if not (root / "vendor").is_dir():
            problems.append("vendor/ is missing (run `composer install`)")
        env = read_env(root)
        if not (root / ".env").is_file():
            problems.append("there is no .env (copy .env.example), or start it from a project file with app.env")
        elif not env.get("APP_KEY"):
            problems.append("APP_KEY is empty in .env (run `php artisan key:generate`)")
    if re.search(r"\b(npm|pnpm|yarn|bun)\b", command) and not (root / "node_modules").is_dir():
        problems.append("node_modules/ is missing (run `npm install`)")
    return problems


def verify_starts(project_path: str, analysis: dict[str, Any], limit: int = 4) -> list[dict[str, Any]]:
    """The analysis's start proposals, best first, each with the problems that would stop it here."""
    root = Path(project_path).expanduser()
    out = []
    for candidate in (analysis.get("start") or [])[:limit]:
        out.append({"command": candidate.get("command") or "", "base_url": candidate.get("base_url") or "",
                    "problems": check_start(root, candidate) if root.is_dir() else []})
    return out


def _php_has(module: str) -> bool | None:
    if shutil.which("php") is None:
        return None
    code, out = _run(["php", "-m"], Path.cwd(), 10)
    return code == 0 and module.lower() in out.lower()


def _with_port(command: str) -> str:
    command = re.sub(r"--port[= ]\d+", "--port={port}", command)
    command = re.sub(r"(\s-p\s+)\d+", r"\g<1>{port}", command)
    command = re.sub(r"(http\.server\s+)\d+", r"\g<1>{port}", command)
    return command


def _roles(analysis: dict[str, Any]) -> dict[str, dict[str, str]]:
    roles: dict[str, dict[str, str]] = {}
    for account in ((analysis.get("data") or {}).get("accounts") or [])[:4]:
        role = re.sub(r"[^a-z0-9_]", "_", str(account.get("role") or "user").lower()).strip("_") or "user"
        if role in roles:
            continue
        key = role.upper()
        roles[role] = {"identifier_env": f"QA_{key}_USER", "password_env": f"QA_{key}_PASSWORD",
                       "login_url": "/login"}
    return roles


def laravel_app(root: Path) -> tuple[dict[str, Any], list[str]]:
    """A Laravel app on SQLite in a temporary folder: migrated, seeded, mail written to the log."""
    notes: list[str] = []
    env = read_env(root)
    app_env = {
        "APP_ENV": "local", "APP_DEBUG": "true", "APP_URL": "http://127.0.0.1:{port}",
        "DB_CONNECTION": "sqlite", "DB_DATABASE": "{tmp}/app.sqlite", "DB_URL": "",
        "MAIL_MAILER": "log", "QUEUE_CONNECTION": "sync", "BROADCAST_CONNECTION": "log",
        "CACHE_STORE": "file", "SESSION_DRIVER": "file",
    }
    if not env.get("APP_KEY"):
        app_env["APP_KEY"] = "base64:" + base64.b64encode(secrets.token_bytes(32)).decode()
        notes.append("APP_KEY is a key made only for the throwaway test app")
    setup = ["php artisan config:clear", "php -r \"touch('{tmp}/app.sqlite');\""]
    seeder = (root / "database" / "seeders" / "DatabaseSeeder.php").is_file()
    setup.append("php artisan migrate --force" + (" --seed" if seeder else ""))
    package = root / "package.json"
    if package.is_file() and not (root / "public" / "build" / "manifest.json").is_file():
        try:
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}
        except (OSError, ValueError):
            scripts = {}
        if "build" in scripts:
            setup.append("npm run build")
            notes.append("npm run build makes the pages' scripts; drop it when public/build is up to date")
    if _php_has("pdo_sqlite") is False:
        notes.append("PHP has no pdo_sqlite module here: install it, or point app.env at another throwaway database")
    app = {"manage": True, "database": "disposable", "port": "auto", "env": app_env, "setup": setup,
           "start": "php artisan serve --host=127.0.0.1 --port={port}", "ready_url": "http://127.0.0.1:{port}/",
           "timeout_s": 180}
    return app, notes


def suggest(project_path: str, base_url: str = "") -> tuple[dict[str, Any], list[str]]:
    from . import analyze_project

    root = Path(project_path).expanduser().resolve()
    analysis = analyze_project(root, with_outline=False)
    notes: list[str] = []
    data: dict[str, Any] = {"version": 1, "unattended": True}
    if analysis.get("wordpress"):
        return wordpress_file(analysis, base_url)
    if "Laravel" in analysis.get("frameworks", []) and (root / "artisan").is_file():
        data["app"], notes = laravel_app(root)
    else:
        start = next((s for s in analysis.get("start") or [] if s.get("kind") != "compose"), None)
        if start and start.get("command"):
            command = _with_port(start["command"])
            # PORT only for commands that do not take the port themselves (npm start of an Express app does not).
            env = {} if "{port}" in command else {"PORT": "{port}"}
            data["app"] = {"manage": True, "port": "auto", "env": env, "start": command,
                           "ready_url": "http://127.0.0.1:{port}/"}
            notes.append("add app.database: disposable and app.setup to prepare a throwaway database, if the app "
                         "needs one")
        else:
            notes.append("no start command was found: add app.start, or start the app yourself and drop `app`")
    data["forms"] = {"submit": True, "hosts": ["localhost", "127.0.0.1"]}
    roles = _roles(analysis)
    data["signin"] = {"on_missing": "skip", **({"roles": roles} if roles else {})}
    if roles:
        notes.append("set " + ", ".join(f"{r['identifier_env']}/{r['password_env']}" for r in roles.values())
                     + " to accounts the seeders create (in the shell or CI that runs LeanQA, not in this file)")
    data["network"] = {"block_external": True, "allow": []}
    data["report"] = {"min_severity": "medium"}
    return data, notes


MAX_INCLUDE = 100


def wordpress_file(analysis: dict[str, Any], base_url: str = "") -> tuple[dict[str, Any], list[str]]:
    """A WordPress plugin or theme: tested on a WordPress site that runs it (LeanQA does not start WordPress),
    signed in through the WordPress preset, with every admin screen it registers and only its own scripts in the
    default report. With ``base_url``, the REST routes come from the live site's index."""
    from .wordpress_live import rest_routes

    wp = analysis["wordpress"]
    pages = [r["path"] for r in analysis.get("routes") or [] if r.get("framework") == "WordPress admin"]
    rest_list, rest_source = rest_routes(base_url, analysis)
    data: dict[str, Any] = {"version": 1, "unattended": True}
    data["forms"] = {"submit": True, "hosts": ["localhost", "127.0.0.1"]}
    data["signin"] = {"preset": "wordpress", "env_file": ".leanqa.env", "on_missing": "skip",
                      "roles": {"admin": {"identifier_env": "QA_ADMIN_USER", "password_env": "QA_ADMIN_PASSWORD"}}}
    data["routes"] = {"include": pages[:MAX_INCLUDE] or ["/wp-admin/"],
                      "exclude": ["/wp-login.php?action=logout", "/wp-admin/plugins.php?action=deactivate"]}
    if wp.get("assets"):
        data["scope"] = {"scripts": [wp["assets"]]}
    data["network"] = {"block_external": True, "allow": []}
    data["report"] = {"min_severity": "medium"}
    rest = len(rest_list)
    if rest:
        data["audits"] = {"api_access": {"methods": "read", "owner": "admin", "public": []}}
    notes = [
        f"WordPress {wp['kind']} “{wp.get('name', '')}”: LeanQA tests it on a WordPress site that has it active; "
        "it does not start WordPress. For example `npx @wordpress/env start` (http://localhost:8888, account admin / "
        "password), or a Docker WordPress. Then set the project's base_url to that site.",
        "put QA_ADMIN_USER=... and QA_ADMIN_PASSWORD=... in .leanqa.env next to this file and add .leanqa.env to "
        ".gitignore; or pass them to run_project as secrets. They are never stored.",
    ]
    if pages:
        listed = min(len(pages), MAX_INCLUDE)
        notes.append(f"routes.include lists {listed} of the {len(pages)} admin screens the code registers "
                     "(add_menu_page / add_submenu_page); during a run the signed-in admin menu adds the ones "
                     "registered in loops")
    if rest:
        names = ", ".join(r["path"] for r in rest_list[:6]) + (" ..." if rest > 6 else "")
        notes.append(f"{rest} REST routes, read from {rest_source}: {names}")
        notes.append("audits.api_access calls each of them as every identity below its owner (signed out, other "
                     "roles, no or a wrong nonce): an answer other than 401/403 is an issue. List routes meant to be "
                     "open under public. `methods: all` also sends POST/PUT/PATCH/DELETE without valid rights: only "
                     "on a throwaway site. Add a lower role (e.g. subscriber) under signin.roles to test it too")
    elif not base_url:
        notes.append("no REST routes in the code; with base_url, LeanQA reads the live site's REST index instead")
    if wp.get("assets"):
        notes.append(f"scope.scripts keeps errors from other plugins and themes out of the default report "
                     f"(only scripts under {wp['assets']} count)")
    return data, notes


def suggest_file(project_path: str, base_url: str = "") -> str:
    data, notes = suggest(project_path, base_url)
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)
    return "".join(f"# {note}\n" for note in notes) + text
