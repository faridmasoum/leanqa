"""What a load test asks for. Each kind is a preset that turns ``users`` and ``duration_s`` into stages.

A stage ramps the number of simulated visitors linearly from the previous stage's count to its own over its
duration (a stage with the same count holds it). This module imports nothing from LeanQA so the project file can
use it.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

KINDS = ("smoke", "load", "stress", "spike", "soak", "burst")
Kind = Literal["smoke", "load", "stress", "spike", "soak", "burst"]
SAFE_METHODS = ("GET", "HEAD")
KIND_HELP = {
    "smoke": "a handful of visitors for a short time: does the app answer correctly at all under parallel use",
    "load": "ramp up to the expected number of visitors, hold, ramp down: is it fast enough at normal peak",
    "stress": "raise the visitors step by step until a threshold breaks: where is the breaking point",
    "spike": "a sudden jump from few to many visitors and back: does it survive and how fast does it recover",
    "soak": "a steady number of visitors for a long time: does it slow down or start failing over time",
    "burst": "the same request sent many times at the same instant: races, double submissions, locks",
}
DEFAULT_USERS = {"smoke": 2, "load": 20, "stress": 100, "spike": 100, "soak": 20, "burst": 20}
DEFAULT_DURATION = {"smoke": 30, "load": 120, "stress": 300, "spike": 180, "soak": 1800, "burst": 0}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Target(_Strict):
    path: str  # a path on the app (or a full URL on the same host)
    method: Literal["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    body: Any = None  # JSON body for a write; a string is sent as it is
    headers: dict[str, str] = Field(default_factory=dict)
    weight: float = Field(default=1.0, gt=0)  # how often it is picked relative to the others


class Stage(_Strict):
    users: int = Field(ge=0)
    duration_s: float = Field(gt=0)


class Thresholds(_Strict):
    p95_ms: float | None = Field(default=None, gt=0)  # slower than this (95th percentile) breaks the test
    error_rate: float = Field(default=0.05, ge=0, le=1)  # share of failed requests that breaks it
    abort_error_rate: float = Field(default=0.5, gt=0, le=1)  # stop at once when this many fail for 10 seconds


class LoadSpec(_Strict):
    kind: Kind = "load"
    targets: list[Target] = Field(default_factory=list)  # empty: the app's own pages
    users: int = Field(default=0, ge=0)  # peak simulated visitors (0: the kind's default)
    duration_s: float = Field(default=0, ge=0)  # total time (0: the kind's default)
    stages: list[Stage] = Field(default_factory=list)  # explicit plan; replaces the kind's preset
    think_ms: int = Field(default=500, ge=0, le=60000)  # pause of a visitor between requests (±50%)
    rps: float | None = Field(default=None, gt=0)  # never more requests per second than this, all visitors together
    role: str = ""  # sign in as this role of signin.roles first; every visitor uses that session
    timeout_s: float = Field(default=10, gt=0, le=120)  # a request slower than this counts as failed
    thresholds: Thresholds = Field(default_factory=Thresholds)
    rounds: int = Field(default=3, ge=1, le=50)  # burst: how many times the volley is fired
    browser_probe: bool = False  # also open a target in the real browser every few seconds and time it
    paths: list[str] = Field(default_factory=list)  # short for GET targets

    @model_validator(mode="after")
    def _paths_to_targets(self) -> LoadSpec:
        if self.paths:
            known = {t.path for t in self.targets}
            self.targets = [*self.targets, *(Target(path=p) for p in self.paths if p not in known)]
            self.paths = []
        return self

    def peak(self) -> int:
        return self.users or DEFAULT_USERS[self.kind]

    def plan(self, max_users: int, max_duration_s: float) -> list[Stage]:
        """The stages this test will go through, within the server's limits."""
        if self.stages:
            stages = [Stage(users=min(s.users, max_users), duration_s=s.duration_s) for s in self.stages]
            return _cap(stages, max_duration_s)
        peak = min(self.peak(), max_users)
        total = min(self.duration_s or DEFAULT_DURATION[self.kind], max_duration_s)
        if self.kind == "burst":
            return [Stage(users=peak, duration_s=1)]
        if self.kind == "smoke":
            return [Stage(users=peak, duration_s=max(1.0, total * 0.1)), Stage(users=peak, duration_s=total * 0.9)]
        if self.kind == "soak":
            ramp = min(60.0, total * 0.1)
            return [Stage(users=peak, duration_s=ramp), Stage(users=peak, duration_s=total - ramp)]
        if self.kind == "load":
            return [Stage(users=peak, duration_s=total * 0.2), Stage(users=peak, duration_s=total * 0.7),
                    Stage(users=0, duration_s=total * 0.1)]
        if self.kind == "spike":
            base = max(1, peak // 10)
            return [Stage(users=base, duration_s=total * 0.1), Stage(users=base, duration_s=total * 0.2),
                    Stage(users=peak, duration_s=max(1.0, total * 0.05)), Stage(users=peak, duration_s=total * 0.15),
                    Stage(users=base, duration_s=max(1.0, total * 0.05)), Stage(users=base, duration_s=total * 0.45)]
        # stress: equal steps, each a short ramp and a hold, so every level is measured on its own
        steps = 5 if peak >= 5 else peak
        stages = []
        per = total / steps
        for n in range(1, steps + 1):
            level = math.ceil(peak * n / steps)
            stages += [Stage(users=level, duration_s=per * 0.2), Stage(users=level, duration_s=per * 0.8)]
        return stages

    def writes(self) -> list[Target]:
        return [t for t in self.targets if t.method not in SAFE_METHODS]


def _cap(stages: list[Stage], max_duration_s: float) -> list[Stage]:
    out, left = [], max_duration_s
    for stage in stages:
        if left <= 0:
            break
        out.append(Stage(users=stage.users, duration_s=min(stage.duration_s, left)))
        left -= stage.duration_s
    return out


class LoadSection(_Strict):
    """``load:`` in leanqa.yml: where a load test may run, and named tests to start by name."""
    # Hosts other than this machine and private networks that may receive a load test ("*.staging.example.com").
    allow_hosts: list[str] = Field(default_factory=list)
    profiles: dict[str, LoadSpec] = Field(default_factory=dict)


def describe_plan(stages: list[Stage]) -> str:
    parts, before = [], 0
    for stage in stages:
        verb = "hold" if stage.users == before else ("ramp to" if stage.users > before else "down to")
        parts.append(f"{verb} {stage.users} for {stage.duration_s:.0f}s")
        before = stage.users
    return ", ".join(parts)
