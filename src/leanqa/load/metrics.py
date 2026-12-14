"""What a load test measured, second by second, and what it means.

Each request is recorded once: when it ended, how long it took, its status (0 when no answer came) and the error.
Per-second buckets keep the numbers small for a long soak; latencies are kept per second up to a cap (a uniform
sample beyond it), enough for percentiles.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Any

SAMPLE_PER_SECOND = 400


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(share * (len(ordered) - 1)))))
    return ordered[index]


@dataclass
class Bucket:
    requests: int = 0
    failed: int = 0  # no answer, a timeout, a 5xx, or a 4xx other than 429
    limited: int = 0  # 429: the app (or a proxy) refused because of the rate
    statuses: dict[int, int] = field(default_factory=dict)
    errors: dict[str, int] = field(default_factory=dict)
    latencies: list[float] = field(default_factory=list)  # milliseconds, sampled
    seen: int = 0  # latencies offered, for the uniform sample
    users: int = 0  # simulated visitors at the end of this second
    stage: int = 0


def failed(status: int) -> bool:
    return status == 0 or status >= 500 or (400 <= status < 500 and status != 429)


class Metrics:
    def __init__(self, clock: Any = time.monotonic):
        self.clock = clock
        self.started = clock()
        self.buckets: dict[int, Bucket] = {}
        self.limited_by: dict[str, str] = {}  # who answered the first 429: "server: cloudflare", ...
        self.first_limited: dict[str, Any] | None = None
        self._lock_free_rng = random.Random(7)

    def second(self) -> int:
        return int(self.clock() - self.started)

    def bucket(self, second: int | None = None) -> Bucket:
        second = self.second() if second is None else second
        found = self.buckets.get(second)
        if found is None:
            found = self.buckets[second] = Bucket()
        return found

    def record(self, latency_ms: float, status: int, error: str = "", headers: dict[str, str] | None = None) -> None:
        bucket = self.bucket()
        bucket.requests += 1
        bucket.statuses[status] = bucket.statuses.get(status, 0) + 1
        if status == 429:
            bucket.limited += 1
            if self.first_limited is None:
                self.first_limited = {"second": self.second(), "headers": dict(headers or {})}
        elif failed(status):
            bucket.failed += 1
        if error:
            key = error[:120]
            bucket.errors[key] = bucket.errors.get(key, 0) + 1
        bucket.seen += 1
        if len(bucket.latencies) < SAMPLE_PER_SECOND:
            bucket.latencies.append(latency_ms)
        else:
            slot = self._lock_free_rng.randrange(bucket.seen)
            if slot < SAMPLE_PER_SECOND:
                bucket.latencies[slot] = latency_ms

    def mark(self, users: int, stage: int) -> None:
        bucket = self.bucket()
        bucket.users, bucket.stage = users, stage

    # --- reading ------------------------------------------------------------------------------------------------
    def window(self, first: int, last: int) -> dict[str, Any]:
        """Totals for seconds ``first`` .. ``last`` (inclusive)."""
        picked = [b for s, b in self.buckets.items() if first <= s <= last]
        requests = sum(b.requests for b in picked)
        latencies = [x for b in picked for x in b.latencies]
        seconds = max(1, last - first + 1)
        statuses: dict[int, int] = {}
        errors: dict[str, int] = {}
        for b in picked:
            for k, v in b.statuses.items():
                statuses[k] = statuses.get(k, 0) + v
            for k, v in b.errors.items():
                errors[k] = errors.get(k, 0) + v
        failures = sum(b.failed for b in picked)
        return {
            "seconds": seconds, "requests": requests, "rps": round(requests / seconds, 1),
            "failed": failures, "limited": sum(b.limited for b in picked),
            "error_rate": round(failures / requests, 4) if requests else 0.0,
            "p50_ms": _round(percentile(latencies, 0.5)), "p95_ms": _round(percentile(latencies, 0.95)),
            "p99_ms": _round(percentile(latencies, 0.99)), "max_ms": _round(max(latencies) if latencies else None),
            "users": max((b.users for b in picked), default=0),
            "statuses": {str(k): v for k, v in sorted(statuses.items())},
            "errors": dict(sorted(errors.items(), key=lambda kv: -kv[1])[:5]),
        }

    def last(self, seconds: int) -> dict[str, Any]:
        now = self.second()
        return self.window(max(0, now - seconds + 1), now)

    def total(self) -> dict[str, Any]:
        return self.window(0, max(self.buckets, default=0))

    def timeline(self, limit: int = 600) -> list[dict[str, Any]]:
        """One row per second (or per group of seconds for long tests): for charts and the report."""
        if not self.buckets:
            return []
        end = max(self.buckets)
        step = max(1, (end + 1 + limit - 1) // limit)
        rows = []
        for start in range(0, end + 1, step):
            window = self.window(start, start + step - 1)
            rows.append({"t": start, "users": window["users"], "rps": window["rps"], "p95_ms": window["p95_ms"],
                         "error_rate": window["error_rate"], "limited": window["limited"]})
        return rows


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)
