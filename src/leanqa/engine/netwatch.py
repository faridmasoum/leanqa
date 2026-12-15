"""What the page is asking its server right now: the xhr/fetch requests in flight on one tab.

Playwright's ``networkidle`` returns at once when the page is already idle, so it cannot see a request that typing is
about to start (a search field waits for a pause in typing before it asks). ``NetWatch`` counts every request as it
starts and ends, so an action can be bracketed: ``mark()`` before it, ``settle(mark)`` after it waits a short grace
period for a request to start, then for every request in flight to finish.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections import deque
from dataclasses import dataclass, field

from playwright.async_api import Page, Request

KINDS = ("xhr", "fetch")
# A request open longer than this is a long poll or a stream: it is not waited for, or nothing would ever settle.
LONG_S = 10.0


@dataclass
class Activity:
    """What happened on the network between a mark and the end of a settle."""
    started: int = 0  # requests started since the mark
    urls: list[str] = field(default_factory=list)  # "METHOD url", "(failed)" or "(pending)" appended
    failed: int = 0
    timed_out: bool = False  # still busy when the time ran out

    def __bool__(self) -> bool:
        return self.started > 0


class NetWatch:
    """One per tab, attached once (``NetWatch.of(page)``) and kept as long as the tab lives."""

    _all: weakref.WeakKeyDictionary[Page, NetWatch] = weakref.WeakKeyDictionary()

    @classmethod
    def of(cls, page: Page) -> NetWatch:
        watch = cls._all.get(page)
        if watch is None:
            watch = cls(page)
            cls._all[page] = watch
        return watch

    def __init__(self, page: Page):
        self.seq = 0
        self.inflight: dict[Request, tuple[int, float]] = {}
        self.done: deque[tuple[int, str, bool]] = deque(maxlen=200)  # (seq, "METHOD url status", failed)
        self._started: dict[Request, str] = {}
        page.on("request", self._on_request)
        page.on("requestfinished", self._on_finished)
        page.on("requestfailed", self._on_failed)

    # --- events -----------------------------------------------------------------------------------------------
    def _on_request(self, request: Request) -> None:
        if request.resource_type not in KINDS:
            return
        self.seq += 1
        self.inflight[request] = (self.seq, time.monotonic())
        self._started[request] = f"{request.method} {request.url[:200]}"

    def _end(self, request: Request, failed: bool) -> None:
        began = self.inflight.pop(request, None)
        text = self._started.pop(request, None)
        if began is None or text is None:
            return
        self.done.append((began[0], text + (" (failed)" if failed else ""), failed))

    def _on_finished(self, request: Request) -> None:
        self._end(request, False)

    def _on_failed(self, request: Request) -> None:
        self._end(request, True)

    # --- queries ----------------------------------------------------------------------------------------------
    def mark(self) -> int:
        return self.seq

    def busy(self) -> int:
        """Requests in flight that are worth waiting for (a long poll is not)."""
        now = time.monotonic()
        return sum(1 for _seq, at in self.inflight.values() if now - at < LONG_S)

    def since(self, mark: int) -> Activity:
        started = self.seq - mark
        ended = [(text, failed) for seq, text, failed in self.done if seq > mark]
        open_ = [self._started.get(r, "") for r, (seq, _at) in self.inflight.items() if seq > mark]
        return Activity(started=started, urls=[t for t, _ in ended] + [t + " (pending)" for t in open_ if t],
                        failed=sum(1 for _, failed in ended if failed))

    async def settle(self, mark: int, *, grace_ms: int = 350, idle_ms: int = 250, timeout_ms: int = 5000) -> Activity:
        """Wait for what an action started: up to ``grace_ms`` for a first request (a search field debounces), then
        until nothing is in flight for ``idle_ms`` (an answer often starts the next request), at most ``timeout_ms``.
        Returns at once after the grace period when nothing started and nothing is in flight."""
        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + timeout_ms / 1000
        while self.seq == mark and not self.busy():
            if loop.time() - start >= grace_ms / 1000:
                return self.since(mark)
            await asyncio.sleep(0.03)
        quiet_since: float | None = None
        while True:
            now = loop.time()
            if now >= deadline:
                activity = self.since(mark)
                activity.timed_out = self.busy() > 0
                return activity
            if self.busy():
                quiet_since = None
            elif quiet_since is None:
                quiet_since = now
            elif now - quiet_since >= idle_ms / 1000:
                return self.since(mark)
            await asyncio.sleep(0.03)

    async def idle(self, timeout_ms: int = 5000) -> Activity:
        """Wait for the requests already in flight (nothing new is expected)."""
        return await self.settle(self.seq, grace_ms=0, idle_ms=150, timeout_ms=timeout_ms)


def describe(activity: Activity, limit: int = 3) -> str:
    shown = ", ".join(activity.urls[:limit])
    more = f" and {len(activity.urls) - limit} more" if len(activity.urls) > limit else ""
    return f"{shown}{more}" if shown else ""


__all__ = ["NetWatch", "Activity", "describe", "KINDS"]
