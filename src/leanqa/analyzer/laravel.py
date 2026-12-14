"""Laravel routes from the framework itself: ``php artisan route:list --json``.

Reading ``routes/*.php`` with patterns misses whatever the framework adds at boot time (prefixes from
``bootstrap/app.php`` or a ``RouteServiceProvider``, ``Route::resource``, package routes, domains). When PHP and
the project's ``vendor/`` folder are there, the route list is the truth: full URIs, methods, middleware, names
and the controller of each route. Routes read this way carry ``verified: True``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

SOURCE = "php artisan route:list"
TIMEOUT_S = 40
# Middleware that does not stand between a visitor and the page.
PUBLIC_MIDDLEWARE = re.compile(
    r"^(web|api|guest|throttle(:.*)?|signed|precognitive|cache\.headers(:.*)?|bindings|"
    r"Illuminate\\(?!Auth\\Middleware\\(Authenticate|EnsureEmailIsVerified|Authorize|RequirePassword))[\w\\]+|"
    r"Laravel\\(Sanctum\\Http\\Middleware\\EnsureFrontendRequestsAreStateful|Jetstream\\Http\\Middleware\\"
    r"ShareInertiaData)|Inertia\\.*|"
    r"App\\Http\\Middleware\\(HandleInertiaRequests|TrustProxies|TrustHosts|PreventRequestsDuringMaintenance|"
    r"TrimStrings|EncryptCookies|VerifyCsrfToken|SetLocale|Localization|\w*Locale\w*|\w*Cors\w*|"
    r"AddLinkHeadersForPreloadedAssets|\w*Header\w*))$"
)
# Internal endpoints of packages, never pages of the app.
SKIP_URI = re.compile(r"^(_ignition|_debugbar|telescope|horizon|livewire|sanctum/csrf-cookie|storage/\{|"
                      r"pulse|log-viewer|__clockwork|clockwork)", re.I)

Runner = Callable[[list[str], Path, dict[str, str]], tuple[int, str]]


def _run(argv: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=TIMEOUT_S,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, str(exc)
    return done.returncode, done.stdout or done.stderr or ""


def is_laravel(root: Path) -> bool:
    return (root / "artisan").is_file()


def artisan_routes(root: Path, runner: Runner | None = None) -> list[dict[str, Any]] | None:
    """The app's routes as LeanQA routes, or ``None`` when the route list cannot be read here (no PHP, no
    ``vendor/``, the app fails to boot). ``None`` means: fall back to reading the route files."""
    if not is_laravel(root):
        return None
    if runner is None:
        if not shutil.which("php") or not (root / "vendor" / "autoload.php").is_file():
            return None
        runner = _run
    # Boot without touching a real cache store or database: listing routes needs neither.
    env = {**os.environ, "CACHE_STORE": "array", "CACHE_DRIVER": "array", "SESSION_DRIVER": "array",
           "LOG_CHANNEL": "stderr"}
    code, output = runner(["php", "artisan", "route:list", "--json"], root, env)
    if code != 0:
        return None
    return parse(output)


def parse(output: str) -> list[dict[str, Any]] | None:
    start = output.find("[")
    if start == -1:
        return None
    try:
        entries = json.loads(output[start:])
    except ValueError:
        return None
    if not isinstance(entries, list):
        return None
    from .routes import _clean  # (routes imports this module)

    routes: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        uri = str(entry.get("uri") or "").strip("/")
        if SKIP_URI.search(uri) or entry.get("domain"):
            continue  # package internals; routes of another (sub)domain are not this origin
        path = _clean("/" + uri)
        if not path:
            continue
        methods = [m for m in re.split(r"[|,\s]+", str(entry.get("method") or "GET").upper()) if m and m != "HEAD"]
        middleware = entry.get("middleware") or []
        if isinstance(middleware, str):
            middleware = [m for m in re.split(r"[\n,]+", middleware) if m.strip()]
        middleware = [str(m).strip() for m in middleware]
        guarded = [m for m in middleware if not PUBLIC_MIDDLEWARE.match(m)]
        api = path.startswith(("/api", "/webhook")) or "api" in middleware
        method = "GET" if "GET" in methods else (methods[0] if methods else "GET")
        kind = ("API" if api else "GET") if method == "GET" else method
        route: dict[str, Any] = {"path": path, "method": kind, "file": "", "framework": "Laravel",
                                 "verified": True, "source": SOURCE}
        if entry.get("name"):
            route["name"] = str(entry["name"])
        action = str(entry.get("action") or "")
        controller = re.search(r"(?:^|\\)(\w+)(?:@\w+)?$", action)
        if controller and action != "Closure":
            route["controller"] = controller.group(1)
        if guarded:
            route["auth"] = True
            route["middleware"] = guarded[:6]
        routes.setdefault((kind, path), route)
    return list(routes.values())
