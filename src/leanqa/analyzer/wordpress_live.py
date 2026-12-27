"""What a running WordPress site says about a plugin, to complete what the code shows.

The code is read for literal ``register_rest_route`` and ``add_*_page`` calls only: routes registered in a loop, from
a config array or by a framework inside the plugin are missed. A live site knows all of them:

* the REST index (``/wp-json/``, or ``/?rest_route=/`` without pretty permalinks) lists every route with its
  methods and arguments, whoever asks;
* the admin menu (``#adminmenu``) of a signed-in administrator lists the plugin's screens as WordPress registered
  them.

Each reader returns ``None`` (not an empty list) when the site did not answer, so callers can say which source they
used and fall back to the code.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

if TYPE_CHECKING:
    from playwright.async_api import Page

# Namespaces WordPress itself registers: never the plugin's.
CORE_NAMESPACES = {"", "wp/v2", "oembed/1.0", "wp-site-health/v1", "wp-block-editor/v1", "batch/v1", "wp-abilities/v1"}
READ_METHODS = ("GET",)
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
GROUP = re.compile(r"\(\?P<(\w+)>[^)]*\)")


def route_path(pattern: str) -> str:
    """``/myplugin/v1/items/(?P<id>[\\d]+)`` -> ``/wp-json/myplugin/v1/items/:id``."""
    return "/wp-json" + GROUP.sub(r":\1", pattern.rstrip("/") or "/")


def namespace_of(path: str) -> str:
    """``/wp-json/myplugin/v1/items`` -> ``myplugin/v1``."""
    parts = [p for p in path.removeprefix("/wp-json").split("/") if p]
    return "/".join(parts[:2])


def code_namespaces(analysis: dict[str, Any]) -> set[str]:
    """The REST namespaces the plugin's code registers."""
    return {namespace_of(r["path"]) for r in analysis.get("routes") or []
            if isinstance(r, dict) and r.get("method") == "REST" and str(r.get("path", "")).startswith("/wp-json/")}


def _index_urls(base_url: str) -> list[str]:
    base = base_url.rstrip("/") + "/"
    return [urljoin(base, "wp-json/"), urljoin(base, "?rest_route=/")]


def parse_index(data: Any) -> list[dict[str, Any]]:
    """Routes of a REST index answer: path, pattern, namespace, methods and the required arguments per method."""
    out: list[dict[str, Any]] = []
    routes = data.get("routes") if isinstance(data, dict) else None
    if not isinstance(routes, dict):
        return out
    for pattern, info in routes.items():
        if not isinstance(info, dict):
            continue
        namespace = str(info.get("namespace") or "")
        if pattern.rstrip("/") == "/" + namespace.strip("/"):
            continue  # the namespace's own index
        methods: list[str] = []
        required: dict[str, list[str]] = {}
        for endpoint in info.get("endpoints") or []:
            if not isinstance(endpoint, dict):
                continue
            args = endpoint.get("args") if isinstance(endpoint.get("args"), dict) else {}
            needed = [name for name, arg in args.items() if isinstance(arg, dict) and arg.get("required")]
            for method in endpoint.get("methods") or []:
                method = str(method).upper()
                if method not in methods:
                    methods.append(method)
                required.setdefault(method, needed)
        if not methods:
            methods = [str(m).upper() for m in info.get("methods") or []]
        out.append({"path": route_path(pattern), "pattern": pattern, "namespace": namespace, "methods": methods,
                    "required": required, "params": GROUP.findall(pattern)})
    return out


def read_index(base_url: str, *, cookies: dict[str, str] | None = None, nonce: str = "",
               timeout: float = 10.0, tries: int = 3, why: list[str] | None = None) -> list[dict[str, Any]] | None:
    """Every route the site's REST index lists, or None when no index answered. A tunnel or proxy in front of the
    site sometimes answers with an error page or a cut-off body: each address is tried ``tries`` times. ``why``
    collects what each failed try got."""
    import time

    headers = {"Accept": "application/json", **({"X-WP-Nonce": nonce} if nonce else {})}
    refused = False
    for attempt in range(max(1, tries)):
        if attempt and refused:  # nothing listens there: waiting will not change that
            break
        if attempt:
            time.sleep(1.5 * attempt)
        refused = False
        for url in _index_urls(base_url):
            try:
                response = httpx.get(url, headers=headers, cookies=cookies or {}, timeout=timeout,
                                     follow_redirects=True)
            except httpx.HTTPError as exc:
                if why is not None:
                    why.append(f"{url}: {type(exc).__name__}")
                refused = isinstance(exc, httpx.ConnectError)
                continue
            refused = False  # something answered: a later try may get the index
            try:
                data = response.json()
            except ValueError:
                if why is not None:
                    kind = response.headers.get("content-type", "").split(";")[0] or "no content type"
                    why.append(f"{url}: HTTP {response.status_code}, {kind}, not JSON")
                continue
            if isinstance(data, dict) and isinstance(data.get("routes"), dict):
                return parse_index(data)
            if why is not None:
                why.append(f"{url}: HTTP {response.status_code}, JSON without routes")
    return None


def plugin_routes(routes: list[dict[str, Any]], namespaces: set[str]) -> list[dict[str, Any]]:
    """The routes of the plugin's namespaces and the ones below them; without namespaces from the code, every non-core
    namespace."""
    if namespaces:
        # A plugin often registers siblings below its namespace (chatomatic/v1/admin): those are its routes too.
        return [r for r in routes if r["namespace"] not in CORE_NAMESPACES and any(
            r["namespace"] == n or r["namespace"].startswith(n + "/") for n in namespaces)]
    return [r for r in routes if r["namespace"] not in CORE_NAMESPACES]


def rest_routes(base_url: str, analysis: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """The plugin's REST routes and where they came from ("the live REST index" or "the code")."""
    namespaces = code_namespaces(analysis)
    why: list[str] = []
    live = read_index(base_url, why=why) if base_url else None
    index = urljoin(base_url.rstrip('/') + '/', 'wp-json/') if base_url else ""
    if live is not None:
        found = plugin_routes(live, namespaces)
        if found or not namespaces:
            return found, f"the live REST index ({index})"
        unused = f"the live REST index ({index}) lists none of the code's namespaces ({', '.join(sorted(namespaces))})"
    else:
        unused = (f"the live REST index ({index}) could not be read ({'; '.join(dict.fromkeys(why))[:300]})"
                  if base_url else "")
    public = {r["path"] for r in analysis.get("routes") or [] if isinstance(r, dict) and r.get("public")}
    code = [{"path": r["path"], "namespace": namespace_of(r["path"]), "methods": list(r.get("methods") or ["GET"]),
             "required": {}, "params": re.findall(r":(\w+)", r["path"]), "pattern": "",
             **({"public": True} if r["path"] in public else {})}
            for r in analysis.get("routes") or [] if isinstance(r, dict) and r.get("method") == "REST"]
    found_in = ("the code (register_rest_route calls; computed namespaces and routes in loops over anything but a "
                "literal list are missed)")
    return code, found_in + (f"; {unused}" if unused else "")


ADMIN_MENU_JS = """() => [...document.querySelectorAll('#adminmenu a[href]')].map(a => ({
  href: a.href, text: (a.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 80)}))"""


def menu_pages(links: list[dict[str, str]], slugs: set[str], base_url: str) -> list[str]:
    """The plugin's admin screens among the menu's links: ``page=`` equal to, or starting with, one of its slugs."""
    out: list[str] = []
    origin = urlsplit(base_url)
    for link in links:
        parts = urlsplit(link.get("href") or "")
        if parts.netloc and parts.netloc != origin.netloc:
            continue
        page = (parse_qs(parts.query).get("page") or [""])[0]
        if not page or not any(page == s or page.startswith(s + "-") or page.startswith(s + "_") for s in slugs):
            continue
        path = parts.path + "?" + parts.query
        if path not in out:
            out.append(path)
    return out


async def read_admin_menu(page: Page, slugs: set[str], base_url: str) -> list[str] | None:
    """The plugin's screens in the admin menu of the signed-in page, or None when the page shows no admin menu."""
    try:
        links = await page.evaluate(ADMIN_MENU_JS)
    except Exception:
        return None
    if not links:
        return None
    return menu_pages(links, slugs, base_url)


def plugin_slugs(analysis: dict[str, Any]) -> set[str]:
    """The ``page=`` slugs the code registers, and the plugin's folder name."""
    slugs = {str(r["slug"]) for r in analysis.get("routes") or []
             if isinstance(r, dict) and r.get("framework") == "WordPress admin" and r.get("slug")}
    wp = analysis.get("wordpress") or {}
    if wp.get("slug"):
        slugs.add(str(wp["slug"]))
    return {s for s in slugs if s and not s.endswith(".php")}
