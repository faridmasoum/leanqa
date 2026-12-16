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
    def __init__(self, base_url: str, allow: list[str] | None = None):
        own = (urlsplit(base_url).hostname or "").lower()
        self.patterns = [h for h in [own, *LOCAL_HOSTS, *(allow or [])] if h]
        self.blocked: dict[str, dict[str, Any]] = {}  # host -> count, resource types, first address
        # Each block with its time and the page that asked for it, so a later error can name what it may lack.
        self.recent: deque[dict[str, Any]] = deque(maxlen=300)
        self.related: set[str] = set()  # hosts named as a possible cause of an error or a failed step
        self._installed: list[tuple[Any, Any]] = []

    def allows(self, url: str) -> bool:
        if not url or url.startswith(ALWAYS):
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

    async def _handle(self, route: Any) -> None:
        request = route.request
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
