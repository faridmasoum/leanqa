"""Find the URLs a project serves, from file conventions and route declarations, in any language."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .detect import read
from .laravel import artisan_routes, is_laravel

Route = dict[str, Any]

# (file suffixes, pattern, group with the HTTP method or None, group with the path, label)
DECLARATIONS: list[tuple[tuple[str, ...], re.Pattern[str], int | None, int, str]] = [
    ((".js", ".ts", ".mjs", ".cjs"),
     re.compile(r"\b(?:app|router|server|api|route[rs]?)\.(get|post|put|patch|delete|all)\(\s*['\"`](/[^'\"`]*)['\"`]"), 1, 2, "Node"),
    ((".ts",), re.compile(r"@(Get|Post|Put|Patch|Delete)\(\s*['\"`]([^'\"`]*)['\"`]?\s*\)"), 1, 2, "NestJS"),
    ((".js", ".jsx", ".ts", ".tsx", ".vue"),
     re.compile(r"(?:<Route[^>]*?\bpath=|\bpath\s*:\s*)['\"`{]+(/?[\w\-/:.*\[\]]*)['\"`}]"), None, 1, "Router"),
    ((".py",), re.compile(r"@\w+(?:\.\w+)?\.(route|get|post|put|patch|delete)\(\s*['\"]([^'\"]*)['\"]"), 1, 2, "Python"),
    ((".py",), re.compile(r"\b(?:path|re_path|url)\(\s*r?['\"]([^'\"]*)['\"]\s*,"), None, 1, "Django"),
    ((".php",), re.compile(r"Route::(get|post|put|patch|delete|any|view|inertia|resource|apiResource)\(\s*['\"]([^'\"]+)['\"]"),
     1, 2, "Laravel"),
    ((".php",), re.compile(r"#\[Route\(\s*['\"]([^'\"]+)['\"]"), None, 1, "Symfony"),
    ((".rb",), re.compile(r"^\s*(get|post|put|patch|delete|root)\s+['\"]([^'\"]+)['\"]", re.M), 1, 2, "Ruby"),
    ((".rb",), re.compile(r"^\s*resources?\s+:(\w+)", re.M), None, 1, "Rails resources"),
    ((".java", ".kt"),
     re.compile(r"@(Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:value\s*=\s*|path\s*=\s*)?\{?\s*\"([^\"]*)\""), 1, 2, "Spring"),
    ((".cs",), re.compile(r"\[Http(Get|Post|Put|Patch|Delete)\(\s*\"([^\"]*)\""), 1, 2, "ASP.NET"),
    ((".cs",), re.compile(r"\.Map(Get|Post|Put|Patch|Delete)\(\s*\"([^\"]*)\""), 1, 2, "ASP.NET"),
    ((".go",), re.compile(r"\.(GET|POST|PUT|PATCH|DELETE|Get|Post|Put|Patch|Delete|HandleFunc|Handle)\(\s*\"(?:[A-Z]+ )?(/[^\"]*)\""), 1, 2, "Go"),
    ((".rs",), re.compile(r"\.route\(\s*\"(/[^\"]*)\""), None, 1, "Rust"),
    ((".rs",), re.compile(r"#\[(get|post|put|patch|delete)\(\s*\"(/[^\"]*)\""), 1, 2, "Rust"),
    ((".ex", ".exs"), re.compile(r"^\s*(get|post|put|patch|delete|live)\s+\"(/[^\"]*)\"", re.M), 1, 2, "Phoenix"),
]
PAGE_METHODS = {"get", "route", "all", "any", "view", "inertia", "root", "request", "handlefunc", "handle", "live",
                "resource"}
PAGE_FILE = re.compile(r"\.(tsx|jsx|js|ts|vue|svelte|astro|mdx?)$")
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|__mocks__|spec|e2e|cypress|fixtures?|mocks?|migrations?|stories)/"
                       r"|\.(test|spec|stories|story)\.")
# Frameworks whose router really is "a file under pages/ is a URL". Elsewhere a pages/ folder is just components.
PAGES_DIR_FRAMEWORKS = {"Next.js", "Nuxt", "Astro", "Gatsby", "Docusaurus"}
_ARG = r"(?:'[^'\n]*'|\"[^\"\n]*\"|\[[^\]]*\]|[^;{}'\"])*?"
_CLOSURE = r"\s*(?:static\s+)?function\s*\([^)]*\)\s*(?:use\s*\([^)]*\)\s*)?\{"
# ``Route::prefix('x')->middleware(...)->group(function () {`` and every other chain ending in a closure group.
LARAVEL_CHAIN_GROUP = re.compile(r"Route::((?:\w+\(" + _ARG + r"\)->)+)group\(" + _CLOSURE)
# ``Route::group(['prefix' => 'x', 'middleware' => [...]], function () {``
LARAVEL_ARRAY_GROUP = re.compile(r"Route::group\(\s*\[((?:[^\[\]]|\[[^\]]*\])*)\]\s*," + _CLOSURE)
# A route file registered with its own prefix (bootstrap/app.php ``then:``, a RouteServiceProvider):
# ``Route::middleware('web')->prefix('agency')->group(base_path('routes/agency.php'))``
LARAVEL_FILE_GROUP = re.compile(
    r"Route::((?:\w+\(" + _ARG + r"\)->)*)group\(\s*(?:base_path\(\s*['\"]|__DIR__\s*\.\s*['\"])"
    r"([^'\"]+\.php)['\"]"
)
_CHAIN_PREFIX = re.compile(r"(?:^|->)prefix\(\s*['\"]([^'\"]*)['\"]")
_CHAIN_DOMAIN = re.compile(r"(?:^|->)domain\(")
_ARRAY_PREFIX = re.compile(r"['\"]prefix['\"]\s*=>\s*['\"]([^'\"]*)['\"]")
_ARRAY_DOMAIN = re.compile(r"['\"]domain['\"]\s*=>")


LARAVEL_MIDDLEWARE_GROUP = re.compile(
    r"Route::(?:middleware\(\s*\[?([^)\]]*)\]?\s*\)(?:->\w+\((?:[^;{}]|\[[^\]]*\])*?\))*?->group\(|"
    r"group\(\s*\[[^\]]*['\"]middleware['\"]\s*=>\s*\[?([^\]]*?)\]?\s*[,\]][^{]*?)"
    r"\s*(?:static\s+)?function\s*\([^)]*\)\s*(?:use\s*\([^)]*\)\s*)?\{"
)
LARAVEL_TARGET = re.compile(r"\[\s*\\?(?:[\w\\]*\\)?(\w+)::class|['\"](?:[\w\\]*\\)?(\w+)@\w+['\"]|"
                            r"^\s*,\s*['\"]([\w.\-/]+)['\"]")
AUTH_MIDDLEWARE = re.compile(r"['\"](auth|auth:[\w,]+|verified|can:[^'\"]+|role:[^'\"]+)['\"]")


def _laravel_auth_spans(text: str) -> list[tuple[int, int]]:
    """Bodies of ``Route::middleware('auth')->group(...)`` (and ``Route::group(['middleware' => 'auth'], ...)``)."""
    spans = []
    for match in LARAVEL_MIDDLEWARE_GROUP.finditer(text):
        names = match.group(1) or match.group(2) or ""
        if AUTH_MIDDLEWARE.search(names):
            open_at = match.end() - 1
            spans.append((open_at, _block_end(text, open_at)))
    return spans


def _laravel_extra(text: str, match: re.Match[str], method: str, auth_spans: list[tuple[int, int]]) -> dict[str, Any]:
    """What a Laravel route points at (controller or view) and whether it needs a signed-in user."""
    end = text.find(";", match.end())
    tail = text[match.end(): end if end != -1 else match.end() + 400][:600]
    extra: dict[str, Any] = {}
    target = LARAVEL_TARGET.search(tail)
    if target:
        if target.group(1) or target.group(2):
            extra["controller"] = target.group(1) or target.group(2)
        elif method in ("view", "inertia") and target.group(3):
            extra["view" if method == "view" else "component"] = target.group(3)
    inline = re.search(r"\b(view|inertia|Inertia::render)\(\s*['\"]([\w.\-/]+)['\"]", tail)
    if inline and "controller" not in extra:
        extra["view" if inline.group(1) == "view" else "component"] = inline.group(2)
    if re.search(r"->middleware\(", tail) and AUTH_MIDDLEWARE.search(tail.split("->middleware(", 1)[1]):
        extra["auth"] = True
    elif any(a < match.start() < b for a, b in auth_spans):
        extra["auth"] = True
    return extra


def is_test_path(rel: str) -> bool:
    return bool(TEST_PATH.search(rel))


def _block_end(text: str, open_at: int) -> int:
    """Index of the brace closing the one at ``open_at`` (strings and comments are skipped roughly)."""
    depth, i, quote = 0, open_at, ""
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif text.startswith("//", i) or ch == "#":
            newline = text.find("\n", i)
            i = len(text) if newline == -1 else newline
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i)
            i = len(text) if end == -1 else end + 2
            continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(text)


def _laravel_prefixes(text: str) -> list[tuple[int, int, str]]:
    """Group bodies with a prefix (``Route::prefix('x')->group(function () { ... })`` or
    ``Route::group(['prefix' => 'x'], function () { ... })``) as (start, end, prefix)."""
    spans = []
    for match in LARAVEL_CHAIN_GROUP.finditer(text):
        prefix = _CHAIN_PREFIX.search(match.group(1))
        if prefix:
            open_at = match.end() - 1
            spans.append((open_at, _block_end(text, open_at), prefix.group(1).strip("/")))
    for match in LARAVEL_ARRAY_GROUP.finditer(text):
        prefix = _ARRAY_PREFIX.search(match.group(1))
        if prefix:
            open_at = match.end() - 1
            spans.append((open_at, _block_end(text, open_at), prefix.group(1).strip("/")))
    return spans


def _laravel_domains(text: str) -> list[tuple[int, int]]:
    """Group bodies served on another (sub)domain: not pages of this origin."""
    spans = []
    for match in LARAVEL_CHAIN_GROUP.finditer(text):
        if _CHAIN_DOMAIN.search(match.group(1)):
            open_at = match.end() - 1
            spans.append((open_at, _block_end(text, open_at)))
    for match in LARAVEL_ARRAY_GROUP.finditer(text):
        if _ARRAY_DOMAIN.search(match.group(1)):
            open_at = match.end() - 1
            spans.append((open_at, _block_end(text, open_at)))
    return spans


def laravel_file_groups(root: Path, files: list[Path]) -> dict[str, dict[str, Any]]:
    """Route files registered with a prefix, middleware or domain, from ``bootstrap/app.php`` and service
    providers: ``routes/agency.php`` -> {"prefix": "agency", "auth": True, "domain": False}."""
    out: dict[str, dict[str, Any]] = {}
    for path in files:
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() != ".php" or not (rel.startswith(("bootstrap/", "app/Providers/")) or
                                                 rel.endswith("RouteServiceProvider.php")):
            continue
        text = read(path)
        if not text or "group(" not in text:
            continue
        for match in LARAVEL_FILE_GROUP.finditer(text):
            chain, target = match.group(1), match.group(2)
            name = "routes/" + target.split("routes/", 1)[1] if "routes/" in target else target.lstrip("./")
            prefix = _CHAIN_PREFIX.search(chain)
            out[name] = {"prefix": prefix.group(1).strip("/") if prefix else "",
                         "auth": bool(AUTH_MIDDLEWARE.search(chain)), "domain": bool(_CHAIN_DOMAIN.search(chain))}
    return out


def _resource_routes(text: str, match: re.Match[str], base: str, api: bool) -> list[tuple[str, str]]:
    """The page routes of ``Route::resource('photos', ...)``: (path, action), honouring only()/except()."""
    end = text.find(";", match.end())
    tail = text[match.end(): end if end != -1 else match.end() + 400]
    actions = ["index", "show"] if api else ["index", "create", "show", "edit"]
    only = re.search(r"->only\(\s*\[?([^)\]]*)", tail)
    if only:
        actions = [a for a in actions if re.search(rf"['\"]{a}['\"]", only.group(1))]
    excluded = re.search(r"->except\(\s*\[?([^)\]]*)", tail)
    if excluded:
        actions = [a for a in actions if not re.search(rf"['\"]{a}['\"]", excluded.group(1))]
    last = base.strip("/").split("/")[-1].split(".")[-1] or "item"
    param = re.sub(r"ies$", "y", last) if last.endswith("ies") else re.sub(r"s$", "", last)
    param = re.sub(r"\W", "_", param) or "id"
    base = "/" + base.strip("/").replace(".", f"/{{{param}}}/")  # nested: photos.comments
    paths = {"index": base, "create": f"{base}/create", "show": f"{base}/{{{param}}}",
             "edit": f"{base}/{{{param}}}/edit"}
    return [(paths[a], a) for a in actions]


def _clean(path: str) -> str | None:
    path = path.strip()
    if path in ("", "*", "**"):
        return None
    path = re.sub(r"^\^|\$$", "", path)
    if not path.startswith("/"):
        path = "/" + path
    path = re.sub(r"<(?:\w+:)?(\w+)>", r":\1", path)  # Flask/Django converters
    path = re.sub(r"\{(\w+)[^}]*\}", r":\1", path)     # Spring, FastAPI, Laravel, ASP.NET
    path = re.sub(r"\[\.{3}(\w+)\]|\[\[\.{3}(\w+)\]\]", r"*", path)
    path = re.sub(r"\[(\w+)\]", r":\1", path)           # Next.js, SvelteKit, Nuxt
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
    return path if len(path) <= 120 and " " not in path else None


def _file_routes(root: Path, files: list[Path], frameworks: set[str] | None = None) -> list[Route]:
    """Routes defined by where a file lives (Next.js, Nuxt, SvelteKit, Astro, Remix, plain HTML)."""
    out: list[Route] = []
    every = frameworks is None
    frameworks = frameworks or set()
    pages_dir = every or bool(frameworks & PAGES_DIR_FRAMEWORKS)
    for path in files:
        rel = path.relative_to(root).as_posix()
        if is_test_path(rel):
            continue
        route: str | None = None
        label = ""
        match = re.search(r"(?:^|/)(?:src/)?app/(.*?)/?page\.(?:tsx|jsx|js|ts|mdx)$", rel)
        if match is not None and (every or "Next.js" in frameworks):
            route, label = "/" + re.sub(r"\([^)]*\)/?|@\w+/?", "", match.group(1)), "Next.js app router"
        elif pages_dir and (match := re.search(r"(?:^|/)(?:src/)?pages/(.+)\.(?:tsx|jsx|js|ts|vue|astro|mdx?)$", rel)):
            name = match.group(1)
            if name.split("/")[0] == "api" or name.split("/")[-1].startswith("_"):
                continue
            route, label = "/" + re.sub(r"(^|/)index$", "", name), "pages directory"
        elif (match := re.search(r"(?:^|/)src/routes/(.*?)/?\+page\.svelte$", rel)):
            route, label = "/" + re.sub(r"\([^)]*\)/?", "", match.group(1)), "SvelteKit"
        elif (every or "Remix" in frameworks) and (match := re.search(r"(?:^|/)app/routes/(.+)\.(?:tsx|jsx)$", rel)):
            name = re.sub(r"\$(\w+)", r":\1", match.group(1).replace(".", "/"))
            route, label = "/" + re.sub(r"(^|/)_index$", "", name), "Remix"
        elif rel.endswith((".html", ".htm")) and not re.search(
                r"(^|/)(templates?|partials?|components?|layouts?|emails?|resources|views|docs?|coverage|storage|"
                r"graphify-out|reports?)/", rel):
            name = re.sub(r"^(public|static|www|dist|site)/", "", rel)
            route, label = "/" + re.sub(r"(^|/)index\.html?$", "", name), "static file"
        if route is None:
            continue
        cleaned = _clean(route)
        if cleaned:
            out.append({"path": cleaned, "method": "PAGE", "file": rel, "framework": label})
    return out


def find_routes(root: Path, files: list[Path], frameworks: list[str] | None = None,
                notes: dict[str, Any] | None = None) -> list[Route]:
    """``frameworks`` (from detection) limits file-based routing to the frameworks that use it. ``notes`` gets
    what the reading could not settle (``unread_rest_routes``: register_rest_route calls with a computed part)."""
    if frameworks is not None and any(f.startswith("WordPress ") for f in frameworks):
        return _wordpress_routes(root, files, notes)
    routes: dict[tuple[str, str], Route] = {}
    catch_alls: set[str] = set()

    def add(route: Route) -> None:
        routes.setdefault((route["method"], route["path"]), route)

    # Laravel: the framework's own route list is the truth when it can be read; the files are the fallback.
    listed = artisan_routes(root) if is_laravel(root) else None
    file_groups = laravel_file_groups(root, files) if listed is None else {}

    for route in _file_routes(root, files, set(frameworks) if frameworks is not None else None):
        add(route)

    for path in files:
        suffix = path.suffix.lower()
        patterns = [d for d in DECLARATIONS if suffix in d[0]]
        if not patterns:
            continue
        rel = path.relative_to(root).as_posix()
        if is_test_path(rel):
            continue
        text = read(path)
        if not text:
            continue
        prefix = ""
        class_mapping_at = -1
        groups: list[tuple[int, int, str]] = []
        auth_spans: list[tuple[int, int]] = []
        domain_spans: list[tuple[int, int]] = []
        if suffix == ".php":
            groups = _laravel_prefixes(text)
            auth_spans = _laravel_auth_spans(text)
            domain_spans = _laravel_domains(text)
            registered = next((v for k, v in file_groups.items() if rel == k or rel.endswith("/" + k)), None)
            if registered is not None:
                if registered["domain"]:
                    continue  # the whole file is served on another domain
                if registered["prefix"]:
                    groups.append((-1, len(text) + 1, registered["prefix"]))
                if registered["auth"]:
                    auth_spans.append((-1, len(text) + 1))
            elif re.search(r"(^|/)routes/api\.php$", rel):
                groups.append((0, len(text), "api"))  # Laravel serves routes/api.php under /api
        if suffix == ".ts":
            controller = re.search(r"@Controller\(\s*['\"`]([^'\"`]*)['\"`]", text)
            prefix = controller.group(1).strip("/") if controller else ""
        elif suffix in (".java", ".kt"):
            mapping = re.search(r"@RequestMapping\(\s*(?:value\s*=\s*)?\"([^\"]*)\"\s*\)\s*(?:public\s+)?(?:class|interface)", text)
            prefix = mapping.group(1).strip("/") if mapping else ""
            class_mapping_at = mapping.start() if mapping else -1
        elif suffix == ".cs":
            mapping = re.search(r"\[Route\(\s*\"([^\"]*)\"", text)
            if mapping:
                controller_name = re.search(r"class\s+(\w+?)Controller", text)
                prefix = mapping.group(1).replace("[controller]", controller_name.group(1).lower() if controller_name else "")
                prefix = prefix.strip("/")
        for _suffixes, pattern, method_group, path_group, label in patterns:
            if label == "Laravel" and listed is not None:
                continue
            if label == "Router" and not re.search(r"route|router|createBrowserRouter|Routes", text, re.I):
                continue
            if label == "Django" and "urlpatterns" not in text:
                continue
            for match in pattern.finditer(text):
                if match.start() == class_mapping_at:
                    continue  # the class-level prefix is not a route of its own
                raw = match.group(path_group)
                method = (match.group(method_group) if method_group else "get").lower()
                if label == "Rails resources":
                    raw, method = "/" + raw, "get"
                if label in ("NestJS", "Spring", "ASP.NET") and prefix:
                    raw = f"/{prefix}/{raw.lstrip('/')}"
                if label == "Laravel" and any(a < match.start() < b for a, b in domain_spans):
                    continue
                if label == "Laravel" and groups:
                    outer = [g[2] for g in sorted(groups) if g[0] < match.start() < g[1] and g[2]]
                    if outer:
                        raw = "/" + "/".join([*outer, raw.strip("/")]).strip("/")
                if label == "Laravel" and method in ("resource", "apiresource"):
                    extra = _laravel_extra(text, match, "get", auth_spans)
                    for resource_path, action in _resource_routes(text, match, raw, method == "apiresource"):
                        cleaned = _clean(resource_path)
                        if cleaned:
                            api = method == "apiresource" or cleaned.startswith("/api")
                            add({"path": cleaned, "method": "API" if api else "GET", "file": rel,
                                 "framework": label, "action": action, **extra})
                    continue
                if label == "Laravel" and re.search(r"\{\w+\?\}$", raw) and method in ("view", "get", "any"):
                    catch_alls.add(_clean(re.sub(r"/?\{\w+\?\}$", "", raw)) or "/")
                cleaned = _clean(raw)
                if not cleaned:
                    continue
                is_page = method in PAGE_METHODS
                api = cleaned.startswith(("/api", "/graphql", "/webhook", "/_")) or bool(re.match(r"/v\d+(/|$)", cleaned))
                if label == "Router":
                    kind = "PAGE"
                elif is_page:
                    kind = "API" if api else "GET"
                else:
                    kind = method.upper()
                route = {"path": cleaned, "method": kind, "file": rel, "framework": label}
                if label == "Laravel":
                    route.update(_laravel_extra(text, match, method, auth_spans))
                add(route)
    for route in listed or []:
        routes[(route["method"], route["path"])] = route
    mount = _spa_mount(catch_alls, routes)
    if mount:
        for key, route in list(routes.items()):
            if route["framework"] == "Router" and not route["path"].startswith(mount + "/"):
                del routes[key]
                moved = {**route, "path": _clean(mount + "/" + route["path"].lstrip("/")) or mount}
                routes.setdefault((moved["method"], moved["path"]), moved)
    ordered = sorted(routes.values(), key=lambda r: (r["method"] not in ("PAGE", "GET"), r["path"]))
    return ordered[:400]


def _wordpress_routes(root: Path, files: list[Path], notes: dict[str, Any] | None = None) -> list[Route]:
    """A WordPress plugin or theme: its pages are the admin screens it registers; its scripts' client-side
    paths (``apiFetch({path: '/my-plugin/v1/...'})``, a React router inside one admin screen) are not pages."""
    from . import wordpress

    info = wordpress.detect(root, files) or {"kind": "site"}
    found, shortcodes = wordpress.routes(root, files, info)
    if notes is not None and info.get("unread_rest_routes"):
        notes["unread_rest_routes"] = info["unread_rest_routes"]
    if shortcodes:
        found.append({"path": "/", "method": "SHORTCODES", "file": "", "framework": "WordPress",
                      "shortcodes": shortcodes[:40]})
    return found


def _spa_mount(catch_alls: set[str], routes: dict[tuple[str, str], Route]) -> str:
    """A client-side router mounted under one server catch-all (``Route::view('/pwa/{path?}', ...)``) lives there."""
    mounts = {m for m in catch_alls if m and m != "/"}
    has_router = any(r["framework"] == "Router" for r in routes.values())
    return next(iter(mounts)) if len(mounts) == 1 and has_router else ""
