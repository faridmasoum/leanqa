"""Simulated visitors: each one an asyncio task with its own HTTP client (and cookie jar) that picks a target, sends
the request, records the answer and pauses for a moment, like a person between clicks.

The plan (``model.LoadSpec.plan``) says how many visitors there should be at each moment; a scheduler adds and
removes visitors to match it every few hundred milliseconds. Everything a coding agent can change while it runs goes
through :class:`Controls`: a fixed number of visitors, a request-rate cap, more time, the next stage. A paused run
has no visitors and its clock stands still.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

import httpx

from .metrics import Metrics
from .model import LoadSpec, Stage, Target

TICK_S = 0.2
ABORT_WINDOW_S = 10
ABORT_MIN_REQUESTS = 20
PROBE_EVERY_S = 10.0


@dataclass
class Controls:
    """What the agent changed during the test (adjust_load)."""

    users: int | None = None  # a fixed number of visitors, instead of the plan's
    rps: float | None = None  # requests per second for all visitors together
    extend_s: float = 0.0  # added to the stage in progress
    extended_total_s: float = 0.0  # every extension granted so far; unlike extend_s it is not reset by a new stage
    skip: int = 0  # stages to skip ("next_stage")
    changes: list[dict[str, Any]] = field(default_factory=list)

    def apply(self, *, users: int | None = None, rps: float | None = None, extend_s: float | None = None,
              next_stage: bool = False, max_users: int = 10**6, max_total_s: float | None = None,
              planned_s: float = 0.0) -> dict[str, Any]:
        """``max_total_s`` is the server's limit on a whole test (planned time plus every extension); ``planned_s``
        is what the plan already uses of it. An extension past the limit is cut to what is left."""
        change: dict[str, Any] = {"at": time.time()}
        if users is not None:
            self.users = None if users < 0 else min(users, max_users)
            change["users"] = "plan" if self.users is None else self.users
        if rps is not None:
            self.rps = None if rps <= 0 else rps
            change["rps"] = self.rps or "no limit"
        if extend_s:
            asked = max(0.0, float(extend_s))
            granted = asked
            if max_total_s is not None:
                # the limit covers the plan and all extensions together, so a stage reset does not give time back
                granted = min(asked, max(0.0, max_total_s - planned_s - self.extended_total_s))
            self.extend_s += granted
            self.extended_total_s += granted
            change["extend_s"] = round(granted, 3) if granted != asked else extend_s
            if granted < asked:
                change["extend_s_asked"] = extend_s
                change["extend_note"] = (f"cut to {round(granted)} s: a load test may run {round(max_total_s or 0)} s "
                                         "in total (the server's load_max_duration_s)")
        if next_stage:
            self.skip += 1
            change["next_stage"] = True
        self.changes.append(change)
        return change


class Pacer:
    """A shared cap on requests per second (``rps``): each request waits for its slot."""

    def __init__(self) -> None:
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self, rps: float | None) -> None:
        if not rps:
            return
        async with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_at)
            self.next_at = slot + 1.0 / rps
        if slot > now:
            await asyncio.sleep(slot - now)


class LoadTest:
    def __init__(self, spec: LoadSpec, base_url: str, stages: list[Stage], *, targets: list[Target],
                 cookies: list[dict[str, Any]] | None = None, verify: bool = False, max_users: int = 200,
                 is_paused: Callable[[], bool] = lambda: False, cancelled: asyncio.Event | None = None,
                 on_tick: Callable[[dict[str, Any]], None] | None = None,
                 probe: Callable[[], Awaitable[dict[str, Any] | None]] | None = None,
                 user_agent: str = "LeanQA load test"):
        self.spec = spec
        self.base_url = base_url.rstrip("/") + "/"
        self.stages = stages
        self.targets = targets
        self.weights = [t.weight for t in targets]
        self.cookies = cookies or []
        self.verify = verify
        self.client_header = ""  # network.client_address: each visitor's own address in this header
        self.client_pool: Any = None
        self.visitors = 0
        self.max_users = max_users
        self.is_paused = is_paused
        self.cancelled = cancelled or asyncio.Event()
        self.on_tick = on_tick
        self.probe = probe
        self.user_agent = user_agent
        self.controls = Controls()
        self.metrics = Metrics()
        self.pacer = Pacer()
        self.workers: list[tuple[asyncio.Task[None], asyncio.Event]] = []
        self.stage_index = 0
        self.stage_began = 0.0  # unpaused seconds when the stage in progress began
        self.stage_from = 0  # visitors at its start (it ramps from there to its own count)
        self.stage_marks: list[dict[str, Any]] = []  # per stage: index, users, start_s, end_s (metrics seconds)
        self.aborted = ""
        self.broke: dict[str, Any] | None = None
        self.probes: list[dict[str, Any]] = []
        self.paused_s = 0.0
        self.running = False
        self.rng = random.Random()

    # --- the plan -------------------------------------------------------------------------------------------------
    def advance(self, active_s: float) -> tuple[int, int, bool]:
        """Move along the plan to ``active_s`` seconds of unpaused time. Returns (visitors wanted now, stage index,
        finished). A stage ramps from the previous stage's count to its own over its duration."""
        while self.stage_index < len(self.stages) and self.broke is None:
            stage = self.stages[self.stage_index]
            if self.controls.skip > 0:
                self.controls.skip -= 1
                self._next_stage(active_s, self._planned(active_s))
                continue
            length = stage.duration_s + self.controls.extend_s
            if active_s - self.stage_began < length:
                break
            self._next_stage(self.stage_began + length, stage.users)
        if self.stage_index >= len(self.stages):
            return 0, len(self.stages) - 1, True
        users = self._planned(active_s) if self.controls.users is None else self.controls.users
        return min(users, self.max_users), self.stage_index, False

    def _planned(self, active_s: float) -> int:
        stage = self.stages[self.stage_index]
        length = stage.duration_s + self.controls.extend_s
        share = min(1.0, (active_s - self.stage_began) / length) if length else 1.0
        return round(self.stage_from + (stage.users - self.stage_from) * share)

    def _next_stage(self, at_s: float, from_users: int) -> None:
        if self.spec.kind == "stress" and self.broke is None and self._holding():
            # A step that held its level is judged on the whole of it when it ends.
            mark = self.stage_marks[-1]
            self._judge(self.metrics.window(mark["start_s"], max(mark["start_s"], self.metrics.second() - 1)), mark)
            if self.broke is not None:
                return
        self.stage_index += 1
        self.stage_began = at_s
        self.stage_from = from_users
        self.controls.extend_s = 0.0
        if self.stage_index < len(self.stages):
            self._enter_stage(self.stage_index)

    def users(self) -> int:
        return sum(1 for task, stop in self.workers if not task.done() and not stop.is_set())

    # --- visitors -----------------------------------------------------------------------------------------------
    def _client(self) -> httpx.AsyncClient:
        jar = httpx.Cookies()
        for cookie in self.cookies:
            try:
                jar.set(cookie["name"], cookie["value"], domain=cookie.get("domain", "").lstrip("."),
                        path=cookie.get("path") or "/")
            except Exception:
                continue
        client = httpx.AsyncClient(cookies=jar, verify=self.verify, follow_redirects=False,
                                   timeout=self.spec.timeout_s, headers={"User-Agent": self.user_agent},
                                   limits=httpx.Limits(max_connections=2, max_keepalive_connections=1))
        if self.client_pool is not None:
            client.leanqa_address = self.client_pool.at(self.visitors)  # type: ignore[attr-defined]
        self.visitors += 1
        return client

    def _pick(self) -> Target:
        return self.rng.choices(self.targets, weights=self.weights, k=1)[0]

    async def send(self, client: httpx.AsyncClient, target: Target) -> tuple[int, httpx.Headers | None]:
        url = urljoin(self.base_url, target.path.lstrip("/")) if not target.path.startswith("http") else target.path
        body: dict[str, Any] = {}
        if target.body is not None:
            body = {"content": target.body} if isinstance(target.body, str) else {"json": target.body}
        began = time.perf_counter()
        status, error, headers = 0, "", None
        try:
            headers = dict(target.headers)
            address = getattr(client, "leanqa_address", "")
            if address and url.startswith(self.base_url.rstrip("/")):
                headers.setdefault(self.client_header, address)
            response = await client.request(target.method, url, headers=headers or None, **body)
            await response.aread()
            status, headers = response.status_code, response.headers
        except httpx.TimeoutException:
            error = f"timeout after {self.spec.timeout_s:.0f}s"
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {str(exc)[:80]}"
        self.metrics.record((time.perf_counter() - began) * 1000, status, error,
                            dict(headers) if status == 429 and headers is not None else None)
        return status, headers

    async def _visitor(self, stop: asyncio.Event) -> None:
        async with self._client() as client:
            while not stop.is_set() and self.running:
                if self.is_paused():
                    await asyncio.sleep(TICK_S)
                    continue
                await self.pacer.wait(self.controls.rps or self.spec.rps)
                if stop.is_set() or not self.running:
                    break
                await self.send(client, self._pick())
                pause = self.spec.think_ms * (0.5 + self.rng.random()) / 1000
                if pause:
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=pause)
                    except TimeoutError:
                        pass

    def _resize(self, wanted: int) -> None:
        self.workers = [(t, s) for t, s in self.workers if not t.done()]
        live = [(t, s) for t, s in self.workers if not s.is_set()]
        if len(live) < wanted:
            for _ in range(wanted - len(live)):
                stop = asyncio.Event()
                self.workers.append((asyncio.create_task(self._visitor(stop)), stop))
        elif len(live) > wanted:
            for _task, stop in live[wanted:]:
                stop.set()

    # --- running --------------------------------------------------------------------------------------------------
    async def run(self) -> dict[str, Any]:
        if self.spec.kind == "burst":
            return await self._burst()
        self.running = True
        clock = time.monotonic
        began = clock()
        paused_since: float | None = None
        last_probe = 0.0
        probe_task: asyncio.Task[Any] | None = None
        try:
            while True:
                if self.cancelled.is_set():
                    self.aborted = self.aborted or "stopped"
                    break
                now = clock()
                if self.is_paused():
                    if paused_since is None:
                        paused_since = now
                    self._resize(0)
                    self._tick(0)
                    await asyncio.sleep(TICK_S)
                    continue
                if paused_since is not None:
                    self.paused_s += now - paused_since
                    paused_since = None
                active = now - began - self.paused_s
                if not self.stage_marks:
                    self._enter_stage(0)
                wanted, index, done = self.advance(active)
                if done or self.broke is not None:
                    break
                self._resize(wanted)
                self.metrics.mark(self.users(), index)
                self._tick(wanted)
                problem = self._should_abort()
                if problem:
                    self.aborted = problem
                    break
                if self.spec.kind == "stress" and self._stress_broke():
                    break
                if self.probe is not None and now - last_probe >= PROBE_EVERY_S and (
                        probe_task is None or probe_task.done()):
                    last_probe = now
                    probe_task = asyncio.create_task(self._probe())
                await asyncio.sleep(TICK_S)
        finally:
            self.running = False
            for _task, stop in self.workers:
                stop.set()
            if self.workers:
                await asyncio.wait([t for t, _ in self.workers], timeout=self.spec.timeout_s + 2)
            if probe_task is not None and not probe_task.done():
                probe_task.cancel()
            self._close_stage()
        return self.result()

    def _enter_stage(self, index: int) -> None:
        self._close_stage()
        stage = self.stages[index] if index < len(self.stages) else Stage(users=0, duration_s=1)
        self.stage_marks.append({"index": index + 1, "users": stage.users, "start_s": self.metrics.second(),
                                 "end_s": None})

    def _close_stage(self) -> None:
        if self.stage_marks and self.stage_marks[-1]["end_s"] is None:
            self.stage_marks[-1]["end_s"] = max(self.stage_marks[-1]["start_s"], self.metrics.second() - 1)

    def _should_abort(self) -> str:
        recent = self.metrics.last(ABORT_WINDOW_S)
        if recent["requests"] >= ABORT_MIN_REQUESTS and recent["error_rate"] >= self.spec.thresholds.abort_error_rate:
            return (f"stopped early: {recent['error_rate']:.0%} of requests failed over the last {ABORT_WINDOW_S}s "
                    f"(abort_error_rate {self.spec.thresholds.abort_error_rate:.0%})")
        return ""

    def _breaks(self, window: dict[str, Any]) -> str:
        limits = self.spec.thresholds
        if window["requests"] < 5:
            return ""
        if window["error_rate"] > limits.error_rate:
            return f"{window['error_rate']:.1%} of requests failed (limit {limits.error_rate:.1%})"
        if limits.p95_ms and window["p95_ms"] is not None and window["p95_ms"] > limits.p95_ms:
            return f"p95 {window['p95_ms']:.0f}ms (limit {limits.p95_ms:.0f}ms)"
        return ""

    def _holding(self) -> bool:
        """The stage in progress keeps the level the previous one reached (it does not ramp)."""
        if not self.stage_marks or self.stage_index >= len(self.stages):
            return False
        before = self.stages[self.stage_index - 1].users if self.stage_index > 0 else 0
        return self.stages[self.stage_index].users == before

    def _judge(self, window: dict[str, Any], mark: dict[str, Any]) -> None:
        why = self._breaks(window)
        if why:
            self.broke = {"stage": mark["index"], "users": mark["users"], "why": why, "at_s": self.metrics.second(),
                          **{k: window[k] for k in ("rps", "p95_ms", "error_rate")}}

    def _stress_broke(self) -> bool:
        """Stress: a step that holds its level and breaks a threshold over its last 5 seconds ends the test."""
        if self.broke is not None or not self._holding():
            return self.broke is not None
        mark = self.stage_marks[-1]
        if self.metrics.second() - mark["start_s"] >= 6:
            self._judge(self.metrics.window(self.metrics.second() - 5, self.metrics.second() - 1), mark)
        return self.broke is not None

    async def _probe(self) -> None:
        try:
            found = await self.probe() if self.probe is not None else None
        except Exception:
            found = None
        if found:
            self.probes.append({"t": self.metrics.second(), "users": self.users(), **found})

    def _tick(self, wanted: int) -> None:
        if self.on_tick is not None:
            try:
                self.on_tick(self.live(wanted))
            except Exception:
                pass

    def live(self, wanted: int | None = None, seconds: int = 10) -> dict[str, Any]:
        """The numbers an agent sees while it runs (get_load_stats)."""
        recent = self.metrics.last(seconds)
        done_s = max(0, self.metrics.second() - 1)  # the last full second: the current one is still counting
        now = self.metrics.window(done_s, done_s)
        stage = self.stages[self.stage_index] if self.stage_index < len(self.stages) else None
        total = sum(s.duration_s for s in self.stages) + self.controls.extend_s
        # the stage in progress from its own start: its status codes tell a 409 from a 503 while it runs
        mark = self.stage_marks[-1] if self.stage_marks else None
        this_stage = {"index": mark["index"], "users": mark["users"],
                      **self.metrics.window(mark["start_s"], max(mark["start_s"], self.metrics.second()))} \
            if mark is not None and mark["end_s"] is None else None
        return {
            "kind": self.spec.kind, "stage": self.stage_index + 1, "stages": len(self.stages),
            "stage_users": stage.users if stage else 0, "users": self.users(),
            "wanted": wanted if wanted is not None else self.users(), "elapsed_s": self.metrics.second(),
            "planned_s": round(total), "paused": self.is_paused(),
            "manual_users": self.controls.users, "rps_cap": self.controls.rps or self.spec.rps,
            f"last_{seconds}s": recent, "total": self.metrics.total(), "this_stage": this_stage,
            "broke": self.broke,
            # the last full second, as one row of the timeline (for live charts)
            "point": {"t": done_s, "users": now["users"], "rps": now["rps"], "p95_ms": now["p95_ms"],
                      "error_rate": now["error_rate"], "limited": now["limited"]},
        }

    # --- burst ----------------------------------------------------------------------------------------------------
    async def _burst(self) -> dict[str, Any]:
        """The same request from ``users`` clients released at the same instant, ``rounds`` times."""
        self.running = True
        rounds = []
        target = self.targets[0]
        count = min(self.spec.peak(), self.max_users)
        self._enter_stage(0)
        try:
            for number in range(1, self.spec.rounds + 1):
                if self.cancelled.is_set():
                    self.aborted = "stopped"
                    break
                while self.is_paused() and not self.cancelled.is_set():
                    await asyncio.sleep(TICK_S)
                gate = asyncio.Event()
                clients = [self._client() for _ in range(count)]

                async def one(client: httpx.AsyncClient, gate: asyncio.Event = gate) -> int:
                    await gate.wait()
                    status, _headers = await self.send(client, target)
                    return status

                tasks = [asyncio.create_task(one(c)) for c in clients]
                await asyncio.sleep(0.05)  # every client is waiting at the gate
                gate.set()
                statuses = await asyncio.gather(*tasks)
                for client in clients:
                    await client.aclose()
                accepted = sum(1 for s in statuses if 200 <= s < 300)
                rounds.append({"round": number, "sent": count, "accepted": accepted,
                               "statuses": {str(s): statuses.count(s) for s in sorted(set(statuses))}})
                self._tick(count)
                await asyncio.sleep(0.5)
        finally:
            self.running = False
            self._close_stage()
        result = self.result()
        result["burst"] = {"target": f"{target.method} {target.path}", "rounds": rounds}
        return result

    # --- the outcome ----------------------------------------------------------------------------------------------
    def result(self) -> dict[str, Any]:
        stages = []
        for mark in self.stage_marks:
            end = mark["end_s"] if mark["end_s"] is not None else self.metrics.second()
            stages.append({**mark, **self.metrics.window(mark["start_s"], end)})
        return {
            "kind": self.spec.kind,
            "plan": [s.model_dump() for s in self.stages],
            "targets": [f"{t.method} {t.path}" for t in self.targets],
            "stages": stages,
            "total": self.metrics.total(),
            "timeline": self.metrics.timeline(),
            "broke": self.broke,
            "rate_limited": self._rate_limit(),
            "aborted": self.aborted,
            "paused_s": round(self.paused_s, 1),
            "changes": self.controls.changes,
            "browser": self.probes,
        }

    def _rate_limit(self) -> dict[str, Any] | None:
        first = self.metrics.first_limited
        if first is None:
            return None
        second = first["second"]
        before = self.metrics.window(max(0, second - 5), max(0, second - 1)) if second else self.metrics.window(0, 0)
        bucket = self.metrics.buckets.get(second)
        return {"at_s": second, "users": bucket.users if bucket else 0, "rps_before": before["rps"],
                "headers": {k.lower(): v for k, v in (first.get("headers") or {}).items()
                            if k.lower() in ("server", "via", "cf-ray", "retry-after", "x-ratelimit-limit",
                                             "x-ratelimit-remaining", "ratelimit-limit")}}
