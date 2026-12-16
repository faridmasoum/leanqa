"""Keeping test data on this machine: the browser sends nothing to hosts outside an allow-list.

Submitting hostile values into forms is only safe when nothing leaves the machine. The guard aborts every browser
request to another host (payment scripts, analytics, fonts, maps) and remembers what it blocked, so the report can
list it. What the server itself sends (mail, SMS, payment calls) is outside the browser: the project points those at
local drivers in the project file's ``app.env``.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ..projectfile import LOCAL_HOSTS, host_allowed

ALWAYS = ("data:", "blob:", "about:", "chrome-extension:", "chrome:", "devtools:")
BLOCKED_REASON = "blockedbyclient"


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
        self._installed: list[tuple[Any, Any]] = []

    def allows(self, url: str) -> bool:
        if not url or url.startswith(ALWAYS):
            return True
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https", "ws", "wss"):
            return True
        return host_allowed(parts.hostname or "", self.patterns)

    def note(self, url: str, resource_type: str = "") -> None:
        host = (urlsplit(url).hostname or url)[:200]
        item = self.blocked.setdefault(host, {"host": host, "count": 0, "types": [], "example": url[:300]})
        item["count"] += 1
        if resource_type and resource_type not in item["types"]:
            item["types"].append(resource_type)

    def is_blocked_failure(self, url: str, reason: str) -> bool:
        """A request that failed because this guard stopped it (not a defect of the app)."""
        return "BLOCKED_BY_CLIENT" in (reason or "").upper() and not self.allows(url)

    async def _handle(self, route: Any) -> None:
        request = route.request
        if self.allows(request.url):
            await route.fallback()
            return
        self.note(request.url, request.resource_type)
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
        return sorted(self.blocked.values(), key=lambda b: -b["count"])[:limit]
