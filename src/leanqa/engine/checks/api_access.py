"""Who may call each REST route of the project: an access matrix, over HTTP only (no browser).

Routes come from the site's live REST index (``/wp-json/``), filtered to the project's namespaces, or from the code
when the site has no index. Each route and method is called as every identity below its owner:

* signed out (no cookies);
* each other declared role, with its own session and nonce;
* the owner's session without a nonce, and with a wrong one (WordPress treats both as signed out: a route that
  still answers does not check rights).

An answer other than 401/403 is an issue, one per route, listing the whole matrix. A 400 is often the check of a
missing argument, made before the rights check: the call is repeated once with dummy values. 404/405 and a 400
that stays are not counted (the route was not reached), and are listed in the details.

The owner's own call (with a valid nonce) is made for read methods only, to know the route works at all. Write
methods (POST, PUT, PATCH, DELETE) are sent only with ``audits.api_access.methods: all``, and never with the
owner's valid rights: a route that is wrongly open may change data, so only on a throwaway site.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

import httpx

from ...analyzer import wordpress_live
from ...projectfile import ApiAccessAudit, path_matches

if TYPE_CHECKING:
    from ..context import RunContext

WRONG_NONCE = "0000000000"
DENIED = {401, 403}
NOT_REACHED = {400, 404, 405}
MAX_ROUTES = 150
SIGNED_OUT = "signed out"


def settings(ctx: RunContext) -> ApiAccessAudit:
    return ctx.spec.audits.api_access_spec() if ctx.spec is not None else ApiAccessAudit()


def wanted(ctx: RunContext) -> bool:
    """Asked for by name, or by default on a project with REST routes in its code (a WordPress plugin)."""
    if not settings(ctx).enabled or not ctx.wants("api_access"):
        return False
    if "api_access" in (ctx.scope.get("checks") or []):
        return True
    analysis = ctx.project.get("analysis") or {}
    return bool(analysis.get("wordpress")) or bool(wordpress_live.code_namespaces(analysis))


def _cookie_jar(cookies: list[dict[str, Any]]) -> dict[str, str]:
    return {c["name"]: c["value"] for c in cookies if c.get("name")}


def _cookie_header(jar: dict[str, str]) -> dict[str, str]:
    """Cookies as a header: the client keeps none between identities."""
    return {"Cookie": "; ".join(f"{k}={v}" for k, v in jar.items())} if jar else {}


def _fill(path: str, params: list[str]) -> str:
    """Route parameters get a value that exists in most sites (1)."""
    for name in params:
        path = path.replace(":" + name, "1")
    return re.sub(r":(\w+)", "1", path)


def _dummy(names: list[str]) -> dict[str, str]:
    return {name: "1" for name in names}


async def _nonce(client: httpx.AsyncClient, ctx: RunContext, role: str, jar: dict[str, str]) -> str:
    known = ctx.nonces.get(role)
    if known:
        return known
    try:
        response = await client.get(ctx.resolve("/wp-admin/admin-ajax.php?action=rest-nonce"),
                                    headers=_cookie_header(jar))
        text = response.text.strip()
    except httpx.HTTPError:
        return ""
    if response.status_code == 200 and re.fullmatch(r"[0-9a-f]{6,16}", text):
        ctx.nonces[role] = text
        ctx.add_secret(text)
        return text
    return ""


async def _call(client: httpx.AsyncClient, ctx: RunContext, method: str, route: dict[str, Any],
                identity: dict[str, Any]) -> tuple[int, bool]:
    """One call; a 400 is repeated once with dummy values for the required arguments. Returns (status, retried)."""
    url = ctx.resolve(_fill(route["path"], route.get("params") or []))
    headers = {"Accept": "application/json", **_cookie_header(identity["cookies"]),
               **({"X-WP-Nonce": identity["nonce"]} if identity.get("nonce") else {})}
    retried = False
    status = 0
    for attempt in range(2):
        args = _dummy(route.get("required", {}).get(method) or []) if attempt else {}
        try:
            if method == "GET":
                response = await client.request(method, url, params=args or None, headers=headers)
            else:
                response = await client.request(method, url, json=args, headers=headers)
        except httpx.HTTPError:
            return 0, retried
        status = response.status_code
        if status != 400 or attempt:
            break
        retried = True
    return status, retried


async def run(ctx: RunContext) -> dict[str, Any]:
    """The matrix for every route; issues for routes that answer an identity below the owner. Returns a summary."""
    spec = settings(ctx)
    analysis = ctx.project.get("analysis") or {}
    routes, source = await asyncio.to_thread(wordpress_live.rest_routes, ctx.base_url, analysis)
    if "could not be read" in source or "lists none of the code's namespaces" in source:
        ctx.notice("rest-index-unread", "The REST index was not used: only routes found in the code were checked",
                   f"api_access looked in {source}.", url=ctx.resolve("/wp-json/"))
    unread = list(((analysis.get("wordpress") or {}).get("unread_rest_routes")) or [])
    if unread and "live REST index" not in source:
        # Routes the code builds from a method call or a value LeanQA does not follow: not checked, and said so,
        # so "no open route" is not read as "every route is closed".
        ctx.log(f"api_access: {len(unread)} register_rest_route call(s) not read from the code: {unread[0]}",
                "warning")
        ctx.notice("rest-routes-unread", "Some REST routes in the code were not read, so they were not checked",
                   f"{len(unread)} register_rest_route call(s) build their namespace or route at run time "
                   f"({'; '.join(unread[:3])}). With the REST index readable they are found there; otherwise list "
                   "them in audits.api_access or test them with request steps.", url=ctx.resolve("/wp-json/"))
    extra = {"unread": unread} if unread and "live REST index" not in source else {}
    found_count = len(routes)
    by_file = [r for r in routes if public(spec.public, r["path"])]
    routes = [r for r in routes if not public(spec.public, r["path"])]
    # Public by the code's own word (permission_callback __return_true) or because the page called it signed out
    # (a guest cart, a chat session): not a leak, so not called as one. The project file's list still wins.
    by_code = {r["path"] for r in analysis.get("routes") or [] if isinstance(r, dict) and r.get("public")}
    by_visitor = {r["path"] for r in routes if any(path_matches(r["path"], p) for p in ctx.called_signed_out)}
    public_found = {r["path"]: ("public (by code)" if r["path"] in by_code or r.get("public")
                                else "public (called by the visitor page)")
                    for r in routes if r["path"] in by_code or r.get("public") or r["path"] in by_visitor}
    for path, why in public_found.items():
        ctx.log(f"api_access: {path} is {why}: not checked as a leak")
    routes = [r for r in routes if r["path"] not in public_found][:MAX_ROUTES]
    ctx.log(f"api_access: {found_count} route(s) from {source}; {len(by_file)} listed as public in the project file; "
            f"{len(public_found)} public by the code or the visitor page; {len(routes)} checked")
    if spec.public:
        ctx.log(f"api_access: {len(spec.public)} public route patterns from {ctx.spec.source if ctx.spec else '?'}")
    if not routes:
        if found_count:
            what = (f"all {found_count} REST routes are public: {len(by_file)} by the project file, "
                    f"{len(public_found)} by the code")
        else:
            names = sorted(wordpress_live.code_namespaces(analysis))
            what = (f"no REST routes of the project were found (looked in {source}; the code's namespaces: "
                    f"{', '.join(names) if names else 'none'})")
        ctx.log(f"api_access: {what}")
        ctx.mark_untested("/wp-json/", f"api_access: {what}")
        return {"routes": 0, "source": source, **({"public": public_found} if public_found else {}), **extra}
    jars = {role: _cookie_jar(cookies) for role, cookies in ctx.role_cookies.items()}
    roles = list(ctx.spec.signin.roles) if ctx.spec is not None else []
    owner = spec.owner or (roles[0] if roles else next(iter(jars), ""))
    methods = wordpress_live.READ_METHODS + (wordpress_live.WRITE_METHODS if spec.methods == "all" else ())
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        identities: list[dict[str, Any]] = [{"name": SIGNED_OUT, "cookies": {}, "nonce": "", "severity": "high"}]
        for role, jar in jars.items():
            if role == owner or not jar:
                continue
            identities.append({"name": f"role {role}", "cookies": jar, "nonce": await _nonce(client, ctx, role, jar),
                               "severity": "medium"})
        owner_identity = None
        if owner in jars:
            jar = jars[owner]
            owner_identity = {"name": f"{owner}", "cookies": jar, "nonce": await _nonce(client, ctx, owner, jar)}
            identities += [{"name": f"{owner} without a nonce", "cookies": jar, "nonce": "", "severity": "high"},
                           {"name": f"{owner} with a wrong nonce", "cookies": jar, "nonce": WRONG_NONCE,
                            "severity": "high"}]
        elif owner:
            ctx.log(f"api_access: no session of the owner role “{owner}” (it did not sign in); only signed-out "
                    "calls are checked", "warning")
        open_routes = to_review = 0
        for route in routes:
            if not [m for m in methods if m in route["methods"]]:
                ctx.mark_untested(route["path"], f"api_access: it takes {', '.join(route['methods'])} only, and "
                                                 "audits.api_access.methods is read (methods: all also sends writes)")
                continue
            matrix: list[dict[str, Any]] = []
            for method in [m for m in methods if m in route["methods"]]:
                if owner_identity is not None and method in wordpress_live.READ_METHODS:
                    status, _ = await _call(client, ctx, method, route, owner_identity)
                    matrix.append({"method": method, "identity": owner_identity["name"] + " (owner)",
                                   "status": status, "open": None})
                    if status in DENIED:
                        continue  # the owner cannot call it either: nothing to compare with
                for identity in identities:
                    status, retried = await _call(client, ctx, method, route, identity)
                    is_open = bool(status) and status not in DENIED and status not in NOT_REACHED
                    matrix.append({"method": method, "identity": identity["name"], "status": status,
                                   "open": is_open, "retried_with_dummy_values": retried,
                                   "severity": identity["severity"]})
            opened = [m for m in matrix if m["open"]]
            if opened:
                open_routes += 1
                if await _report(ctx, route, matrix, opened, owner, source):
                    to_review += 1
    ctx.log(f"api_access: {len(routes)} REST routes × {len(identities)} identities from {source}; "
            f"{open_routes} answer an identity below the owner ({to_review} of them only signed out with no public "
            "list: to review)")
    return {"routes": len(routes), "open": open_routes, "review": to_review, "identities": [i["name"] for i in identities],
            "source": source, **({"public": public_found} if public_found else {}), **extra}


def public(patterns: list[str], path: str) -> bool:
    """Is a route listed as public? Patterns may leave out the /wp-json prefix (/chatomatic/v1/cart)."""
    for pattern in patterns:
        if path_matches(pattern, path):
            return True
        if not pattern.startswith("/wp-json") and path.startswith("/wp-json/") and path_matches(
                "/wp-json/" + pattern.lstrip("/"), path):
            return True
    return False


async def _report(ctx: RunContext, route: dict[str, Any], matrix: list[dict[str, Any]], opened: list[dict[str, Any]],
                  owner: str, source: str) -> bool:
    """Report one route that answered below its owner. Returns whether it only needs review (see below)."""
    severity = "high" if any(m["severity"] == "high" for m in opened) else "medium"
    # Nobody said which routes are public: an anonymous answer may be a shop's cart, not a leak. It needs a person's
    # look, and does not block the run.
    review = not settings(ctx).public and all(m["identity"] == SIGNED_OUT for m in opened)
    if review:
        severity = "medium"
        ctx.log(f"api_access: {route['path']} answers signed out and no public list is set: needs review, medium")
    who = sorted({f"{m['method']} as {m['identity']} → {m['status']}" for m in opened})
    lines = [f"{m['method']:6} {m['identity']:<32} {m['status'] or 'no answer'}"
             + (" (after a retry with dummy arguments)" if m.get("retried_with_dummy_values") else "")
             for m in matrix]
    await ctx.add_issue(
        "api", severity, f"REST route answers callers below its owner: {route['path']}",
        (f"{route['path']} belongs to “{owner}”, yet it answered " if owner else
         f"{route['path']} is not listed as public, yet it answered ")
        + "; ".join(who[:6]) + ". Only 401 or 403 is expected. If the route is meant to be public, list it under "
        "audits.api_access.public."
        + (" Needs review: the public list (audits.api_access.public) was empty in this run, so LeanQA cannot tell "
           "a public route from a leak; it does not block the run." if review else "")
        + "\n\nAccess matrix:\n" + "\n".join(lines),
        url=ctx.resolve(route["path"]),
        details={"route": route["path"], "methods": route["methods"], "owner": owner, "matrix": matrix,
                 "source": source, **({"needs_review": True, "public_list": "empty"} if review else {})},
        fingerprint=f"api_access|{route['path']}", rule="REST route answers callers below its owner",
    )
    return review
