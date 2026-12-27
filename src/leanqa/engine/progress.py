"""How far a run is, and how long it will still take. Pure Python, no AI: an agent reads it instead of guessing.

The unit of work is a step. Smart steps (crawl, fuzz_forms, ...) weigh more, and a crawl reports progress inside
itself page by page. Starting the app and signing in take a small fixed share at the start, so the percentage begins
at zero and only ever goes up.

The time left is built step by step: a step of a kind already finished in this run (a crawl, a goto) is expected to
take as long as those did on average; a scenario none of whose kinds were measured yet takes as long as it did in
earlier runs of the project, scaled by how much faster or slower this run's finished scenarios went than they did
before (a slower site, a busier machine); anything else uses this run's pace per unit of weight. So the estimate
shrinks as work finishes, instead of growing whenever one long crawl skews the average, and an earlier run on a
faster machine does not make it promise too little. Time spent waiting for a person or the agent is left out.
"""

from __future__ import annotations

import time
from typing import Any

STEP_WEIGHT = {
    "crawl": 8, "fuzz_forms": 6, "audit": 2, "keyboard_nav": 2, "slow_network": 2, "nav_resilience": 2,
    "not_found": 1, "ask_vision": 2, "ask_agent": 1, "offline": 3, "unused_code": 2, "memory": 4, "inspect": 1,
    "expect_download": 3, "mailbox": 2,  # a click and a file saved; polling a mailbox
    "expect_image_text": 2,  # a picture, then reading it (the first read starts the OCR engine)
}
SETUP_SHARE = 5.0  # percent for starting the app and signing in
PHASES = {"queued": 0.0, "starting": 1.0, "signing in": 3.0, "scenarios": SETUP_SHARE}
DEFAULT_UNIT_S = 3.0  # a step's duration before anything has been measured


def step_weight(action: str) -> float:
    return float(STEP_WEIGHT.get(action, 1))


class Progress:
    def __init__(self, scenarios: list[tuple[str, list[str]]] | None = None,
                 history: dict[str, float] | None = None, clock: Any = time.monotonic,
                 overhead: dict[str, float] | None = None):
        """``scenarios``: (name, [step actions]) in run order. ``history``: name -> seconds it took before.
        ``overhead``: {"before_s", "after_s"}: how long earlier runs took to start (open the app, sign in) and to
        finish after their last scenario (the report), without waiting for anyone."""
        self.overhead = overhead or {}
        self.clock = clock
        self.names = [name for name, _ in scenarios or []]
        self.weights = [[step_weight(action) for action in actions] or [1.0] for _, actions in scenarios or []]
        self.actions = [list(actions) or ["step"] for _, actions in scenarios or []]
        self.measured: dict[str, list[float]] = {}  # step kind -> seconds each finished one took in this run
        self.units = [sum(w) for w in self.weights]
        self.total_units = sum(self.units) or 1.0
        self.history = history or {}
        self.started = clock()
        self.phase = "queued"
        self.index = 0  # 1-based scenario in progress; 0 before the first
        self.step = 0  # steps finished in the current scenario
        self.sub = 0.0  # fraction of the current step done (a crawl reports it)
        self.ended = 0  # scenarios finished, counted from the start
        self.done_units = 0.0  # units of finished scenarios
        self.finished = False
        self._waited = 0.0
        self._wait_since: float | None = None
        self._wait_reason = ""  # what the run waits for now ("sign-in", "permission", ...), for the people reading it
        self._work_started: float | None = None  # active clock when the scenarios began
        self._best = 0.0
        self._step_started: float | None = None
        self._scenario_started: float | None = None
        self.took: dict[int, float] = {}  # scenario number -> seconds it took in this run
        self._last_ended: float | None = None  # active clock when the last scenario ended

    # --- updates from the runner --------------------------------------------
    def set_phase(self, phase: str) -> None:
        self.phase = phase
        if phase == "scenarios" and self._work_started is None:
            self._work_started = self.active()

    def scenario_started(self, index: int) -> None:
        self.set_phase("scenarios")
        self.index, self.step, self.sub = index, 0, 0.0
        self._step_started = self.active()
        self._scenario_started = self._step_started

    def step_done(self) -> None:
        self.step += 1
        self.sub = 0.0
        self._step_started = self.active()

    def step_measured(self, action: str, seconds: float) -> None:
        """A step of this kind finished and took ``seconds`` (waiting for someone excluded by the caller)."""
        self.measured.setdefault(action, []).append(max(0.0, seconds))

    def step_part(self, fraction: float) -> None:
        self.sub = min(max(fraction, 0.0), 0.99)

    def scenario_ended(self, index: int) -> None:
        if self._scenario_started is not None and index == self.index:
            self.took[index] = max(0.0, self.active() - self._scenario_started)
            self._scenario_started = None
        self.ended = max(self.ended, min(index, len(self.units)))
        self.done_units = sum(self.units[: self.ended])
        self._last_ended = self.active()
        self.step, self.sub = 0, 0.0

    def finish(self) -> None:
        self.finished = True
        self.resume()

    # --- waiting for someone does not count --------------------------------------
    def pause(self, reason: str = "") -> None:
        if self._wait_since is None:
            self._wait_since = self.clock()
        if reason:  # a run can go from one wait to another: the one it waits for now is the one named
            self._wait_reason = reason

    def resume(self) -> tuple[float, str] | None:
        """End a wait in progress; returns how long it lasted and what it was for (None if nothing was waited)."""
        if self._wait_since is None:
            return None
        seconds = self.clock() - self._wait_since
        reason = self._wait_reason
        self._waited += seconds
        self._wait_since = None
        self._wait_reason = ""
        return seconds, reason

    def waited(self) -> float:
        """Seconds spent waiting for a person or the agent so far, a wait still in progress included."""
        return self._waited + (self.clock() - self._wait_since if self._wait_since is not None else 0.0)

    def active(self) -> float:
        """Seconds of work so far, without the time spent waiting for a person or the agent."""
        return max(0.0, self.clock() - self.started - self.waited())

    # --- reading -----------------------------------------------------------------
    def _current_units(self) -> float:
        """Units done inside the scenario in progress (0 once it has ended)."""
        if not (1 <= self.index <= len(self.weights)) or self.index <= self.ended:
            return 0.0
        weights = self.weights[self.index - 1]
        done = sum(weights[: self.step])
        if self.step < len(weights):
            done += weights[self.step] * self.sub
        return min(done, self.units[self.index - 1])

    def units_done(self) -> float:
        return min(self.done_units + self._current_units(), self.total_units)

    def percent(self) -> int:
        if self.finished:
            return 100
        if self.phase != "scenarios":
            value = PHASES.get(self.phase, 0.0)
        else:
            value = SETUP_SHARE + (100.0 - SETUP_SHARE) * self.units_done() / self.total_units
        self._best = max(self._best, min(value, 99.0))
        return int(self._best)

    def eta(self) -> float | None:
        """Seconds of work left, or ``None`` before there is anything to base it on."""
        if self.finished:
            return 0.0
        if not self.names:
            return None
        remaining = list(enumerate(zip(self.names, self.units, strict=False), 1))[self.ended:]
        if self.phase != "scenarios" and not all(name in self.history for _, (name, _u) in remaining):
            return None  # still starting, and no earlier run says how long the scenarios take
        rate = self._unit_rate()
        pace = self.history_pace()
        # Starting (the app, signing in) and finishing (the report) take time too, as long as they did before.
        left = float(self.overhead.get("after_s") or 0.0)
        if self.phase != "scenarios":
            left += max(float(self.overhead.get("before_s") or 0.0) - self.active(), 0.0)
        for number, (name, units) in remaining:
            actions = self.actions[number - 1] if number - 1 < len(self.actions) else ["step"]
            weights = self.weights[number - 1] if number - 1 < len(self.weights) else [units]
            current = number == self.index and self.index > self.ended
            first = self.step if current else 0
            if name in self.history and (pace is not None or not any(a in self.measured for a in actions)):
                # As long as it took before, times how this run's finished scenarios compare with their history.
                share = 1 - self._current_units() / units if current and units else 1.0
                left += self.history[name] * (pace or 1.0) * share
                continue
            for i in range(first, len(actions)):
                expected = self._step_seconds(actions[i], weights[i], rate)
                if current and i == self.step:
                    spent = self.active() - (self._step_started if self._step_started is not None
                                             else (self._work_started or 0.0))
                    by_part = expected * (1 - self.sub)
                    expected = max(min(by_part, expected - spent), expected * 0.05)
                left += expected
        return max(left, 1.0)

    def timing(self) -> dict[str, float]:
        """How long this run took to start and to finish after its last scenario (waiting for someone left out),
        kept in the summary so the next run's estimate includes them."""
        out: dict[str, float] = {}
        if self._work_started is not None:
            out["before_s"] = round(self._work_started, 1)
        if self._last_ended is not None:
            out["after_s"] = round(max(self.active() - self._last_ended, 0.0), 1)
        if self.waited() > 0:
            out["waited_s"] = round(self.waited(), 1)  # shown apart from the testing time; not part of the estimate
        return out

    def history_pace(self) -> float | None:
        """This run's time over the earlier time, for the finished scenarios that have one (None before any)."""
        now = then = 0.0
        for number, seconds in self.took.items():
            name = self.names[number - 1] if 1 <= number <= len(self.names) else ""
            if self.history.get(name):
                now += seconds
                then += self.history[name]
        if then <= 0:
            return None
        return min(max(now / then, 0.2), 10.0)

    def _step_seconds(self, action: str, weight: float, rate: float) -> float:
        seen = self.measured.get(action)
        if seen:
            return sum(seen) / len(seen)
        return weight * rate

    def _unit_rate(self) -> float:
        """Seconds per unit of weight, from the steps finished in this run (DEFAULT_UNIT_S before any)."""
        seconds = sum(sum(v) for v in self.measured.values())
        units = sum(step_weight(a) * len(v) for a, v in self.measured.items())
        if units > 0 and seconds > 0:
            return seconds / units
        done = self.units_done()
        if self._work_started is not None and done > 0:
            return (self.active() - self._work_started) / done
        return DEFAULT_UNIT_S

    def snapshot(self) -> dict[str, Any]:
        index = self.index
        steps = len(self.weights[index - 1]) if 1 <= index <= len(self.weights) else 0
        eta = self.eta()
        return {
            "percent": self.percent(),
            "phase": "done" if self.finished else self.phase,
            "scenario": self.names[index - 1] if 1 <= index <= len(self.names) else "",
            "scenario_index": index,
            "scenario_total": len(self.names),
            "step_index": min(self.step + 1, steps) if steps and not self.finished else 0,
            "step_total": steps if not self.finished else 0,
            "elapsed_s": round(self.active(), 1),  # testing time: what the run spent waiting is in waited_s
            "waited_s": round(self.waited(), 1),
            "waiting_for": self._wait_reason if self._wait_since is not None else "",
            "eta_s": None if eta is None else round(eta, 1),
        }
