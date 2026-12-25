"""Keeping test data on this machine: the browser sends nothing to hosts outside an allow-list.

Submitting hostile values into forms is only safe when nothing leaves the machine. The guard aborts every browser
request to another host (payment scripts, analytics, fonts, maps) and remembers what it blocked, so the report can
list it. What the server itself sends (mail, SMS, payment calls) is outside the browser: the project points those at
local drivers in the project file's ``app.env``.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any
from urllib.parse import urlsplit

from ..projectfile import LOCAL_HOSTS, host_allowed

ALWAYS = ("data:", "blob:", "about:", "chrome-extension:", "chrome:", "devtools:")
BLOCKED_REASON = "blockedbyclient"
# What a page's code may depend on: a blocked image or font never makes a script throw.
CODE_TYPES = ("script", "xhr", "fetch", "other", "websocket", "eventsource", "")
RECENT_S = 60  # a block on the page this long before an error may explain it


def why_blocked(source: str) -> str:
    """Why outside hosts are blocked in a run whose declaration came from ``source`` (ProjectFile.source)."""
    if "leanqa.y" in (source or "") or source.endswith((".yml", ".yaml")):
        return "the project file blocks outside hosts (network.block_external)"
    return ("outside hosts are blocked by default in this run (no leanqa.yml declares otherwise), so test data "
            "never leaves the machine")


def how_to_allow(hosts: list[str]) -> str:
    example = ", ".join(f'"{h}"' for h in hosts[:3]) or '"cdn.example.com"'
    return (f'allow them with settings={{"network": {{"allow": [{example}]}}}} on the call, or network.allow in '
            "leanqa.yml")


class NetworkGuard:
    """Blocks requests to hosts outside the allow list and, while the run's own exploring click is in flight and
    side effects were not approved, writes that click starts (round 18, see ``sidefx``). ``hosts=False`` is the same
    guard without the host filter: a run that lets outside hosts through still holds writes back."""

    def __init__(self, base_url: str, allow: list[str] | None = None, *, hosts: bool = True):
        own = (urlsplit(base_url).hostname or "").lower()
        self.hosts = hosts
        self.ctx: Any = None  # the run's context, for the write filter (set by ``watch``)
        self.patterns = [h for h in [own, *LOCAL_HOSTS, *(allow or [])] if h]
        self.blocked: dict[str, dict[str, Any]] = {}  # host -> count, resource types, first address
        # Each block with its time and the page that asked for it, so a later error can name what it may lack.
        self.recent: deque[dict[str, Any]] = deque(maxlen=300)
        self.related: set[str] = set()  # hosts named as a possible cause of an error or a failed step
        self._installed: list[tuple[Any, Any]] = []

    def watch(self, ctx: Any) -> None:
        """Give the guard the run's context: the write filter reads what click is in flight and whether side
        effects were approved."""
        self.ctx = ctx

    def allows(self, url: str) -> bool:
        if not self.hosts or not url or url.startswith(ALWAYS):
            return True
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https", "ws", "wss"):
            return True
        return host_allowed(parts.hostname or "", self.patterns)

    def note(self, url: str, resource_type: str = "", page_url: str = "") -> None:
        host = (urlsplit(url).hostname or url)[:200]
        item = self.blocked.setdefault(host, {"host": host, "count": 0, "types": [], "example": url[:300]})
        item["count"] += 1
        if resource_type and resource_type not in item["types"]:
            item["types"].append(resource_type)
        self.recent.append({"at": time.time(), "host": host, "url": url[:300], "type": resource_type,
                            "page": _page_key(page_url)})

    def blocked_on(self, page_url: str, within_s: float = RECENT_S) -> list[dict[str, Any]]:
        """Requests for code or data that were blocked on this page in the last ``within_s`` seconds, newest
        first: what an error on that page may be missing."""
        since, page = time.time() - within_s, _page_key(page_url)
        return [b for b in reversed(self.recent) if b["at"] >= since and b["type"] in CODE_TYPES
                and (not b["page"] or b["page"] == page)]

    def cause_note(self, page_url: str) -> str:
        """'Possibly caused by the blocked request to host (address)', or '' when nothing was blocked there."""
        blocked = self.blocked_on(page_url)
        if not blocked:
            return ""
        hosts = list(dict.fromkeys(b["host"] for b in blocked))
        self.related.update(hosts)
        return (f"possibly caused by the blocked request to {', '.join(hosts[:3])} ({blocked[0]['url'][:150]}); "
                + how_to_allow(hosts))

    def is_blocked_failure(self, url: str, reason: str) -> bool:
        """A request that failed because this guard stopped it (not a defect of the app)."""
        return "BLOCKED_BY_CLIENT" in (reason or "").upper() and not self.allows(url)

    def holds_back(self, request: Any) -> bool:
        """Is this a write that one of LeanQA's own exploring clicks started on a run where side effects were not
        approved? Then it is stopped here and listed in ``ctx.blocked_writes``. Not held: a read, a sign-in or an
        analytics beacon, and a write the page sends by itself (a read done with POST)."""
        from . import sidefx
        from .checks.monitor import WRITE_METHODS, write_kind

        ctx = self.ctx
        if ctx is None or not ctx.exploring_click or request.method not in WRITE_METHODS:
            return False
        if sidefx.approved(ctx) or not ctx.same_origin(request.url):
            return False
        path = urlsplit(request.url).path
        signin, beacon = write_kind(ctx, request.url, request.resource_type)
        if signin or beacon or (request.method, path) in ctx.own_writes:
            return False
        if len(ctx.blocked_writes) < 500:
            ctx.blocked_writes.append({"method": request.method, "path": path, "control": ctx.exploring_click})
        ctx.held_requests.add(f"{request.method} {request.url}")
        ctx.log(f"held back {request.method} {path}: it came from LeanQA's click on {ctx.exploring_click}, and "
                f"{sidefx.NOT_APPROVED}")
        return True

    async def _handle(self, route: Any) -> None:
        request = route.request
        if self.holds_back(request):
            try:
                await route.abort(BLOCKED_REASON)
            except Exception:
                pass
            return
        if self.allows(request.url):
            await route.fallback()
            return
        try:
            page_url = request.frame.url
        except Exception:  # a service worker's request has no frame
            page_url = ""
        self.note(request.url, request.resource_type, page_url)
        try:
            await route.abort(BLOCKED_REASON)
        except Exception:
            pass

    async def install(self, context: Any) -> None:
        if any(c is context for c, _ in self._installed):
            return
        handler = self._handle
        await context.route("**/*", handler)
        self._installed.append((context, handler))

    async def remove(self) -> None:
        """The shared browser window outlives the run: take the route away again."""
        for context, handler in self._installed:
            try:
                await context.unroute("**/*", handler)
            except Exception:
                pass
        self._installed.clear()

    def summary(self, limit: int = 20) -> list[dict[str, Any]]:
        """Blocked hosts, most requests first; ``related`` when one was named as a possible cause of an error."""
        items = [{**b, **({"related": True} if b["host"] in self.related else {})} for b in self.blocked.values()]
        return sorted(items, key=lambda b: (not b.get("related"), -b["count"]))[:limit]


def _page_key(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.netloc}{parts.path.rstrip('/') or '/'}" if parts.netloc else ""
