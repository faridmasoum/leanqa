from __future__ import annotations

from leanqa.engine.progress import SETUP_SHARE, Progress
from leanqa.mcp import protocol


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float) -> None:
        self.now += seconds


def two_scenarios(clock: Clock, history: dict[str, float] | None = None) -> Progress:
    return Progress([("Sign up", ["goto", "fill", "click"]), ("Explore", ["crawl"])], history=history, clock=clock)


def test_percent_starts_at_zero_only_goes_up_and_ends_at_100():
    clock = Clock()
    progress = two_scenarios(clock)
    seen = [progress.percent()]
    for phase in ("starting", "signing in"):
        progress.set_phase(phase)
        seen.append(progress.percent())
    progress.scenario_started(1)
    seen.append(progress.percent())
    for _ in range(3):
        progress.step_done()
        seen.append(progress.percent())
    progress.scenario_ended(1)
    progress.scenario_started(2)
    seen.append(progress.percent())
    for part in (0.25, 0.5, 0.75, 0.1):  # a crawl that found more pages: its fraction may shrink
        progress.step_part(part)
        seen.append(progress.percent())
    progress.scenario_ended(2)
    seen.append(progress.percent())
    progress.finish()
    seen.append(progress.percent())

    assert seen[0] == 0 and seen[-1] == 100
    assert seen == sorted(seen), seen
    assert all(0 <= value <= 100 for value in seen)
    assert seen[-2] == 99  # finished every scenario, but the run is not over until it says so
    assert progress.snapshot()["phase"] == "done"
    # the crawl weighs 8 steps against 3 plain ones: after the first scenario about a quarter is done
    assert SETUP_SHARE + 95 * 3 / 11 - 1 <= seen[6] <= SETUP_SHARE + 95 * 3 / 11 + 1


def test_time_left_uses_earlier_runs_then_this_runs_pace():
    clock = Clock()
    progress = two_scenarios(clock, history={"Sign up": 20.0, "Explore": 100.0})
    progress.set_phase("starting")
    assert progress.eta() == 120.0  # before anything ran: what the same scenarios took last time
    progress.scenario_started(1)
    progress.step_done()
    clock.tick(5)
    assert round(progress.eta()) == round(20 * 2 / 3 + 100)

    fresh = two_scenarios(clock)
    fresh.set_phase("starting")
    assert fresh.eta() is None  # nothing to base it on yet: say so instead of guessing
    fresh.scenario_started(1)
    clock.tick(6)
    fresh.step_done()  # 1 unit in 6 seconds
    assert round(fresh.eta()) == 6 * (2 + 8)


def test_waiting_for_someone_is_not_counted_as_work():
    clock = Clock()
    progress = two_scenarios(clock)
    progress.scenario_started(1)
    clock.tick(4)
    progress.pause()  # waiting for the agent
    clock.tick(300)
    progress.resume()
    clock.tick(2)
    progress.step_done()
    assert progress.active() == 6
    assert round(progress.eta()) == 6 * (2 + 8)


def test_protocol_lines():
    snapshot = {"percent": 42, "phase": "scenarios", "scenario": "Checkout", "scenario_index": 3,
                "scenario_total": 7, "step_index": 5, "step_total": 12, "elapsed_s": 35, "eta_s": 80}
    line = protocol.progress_line(snapshot, 2)
    assert line == "PROGRESS: 42% (scenario 3/7 “Checkout”, step 5/12), 2 issues so far, about 80s left, 35s elapsed"
    assert protocol.suggest_wait(None, 300) == 60
    assert protocol.suggest_wait(2, 300) == 15
    assert protocol.suggest_wait(1000, 300) == 300
    assert [protocol.state_of(s) for s in ("running", "waiting_agent", "waiting_signin", "failed")] == \
        ["running", "needs_agent", "needs_user", "done"]
    assert protocol.clean_capabilities("DB_query, seed ,teleport") == ["db_query", "seed"]
    assert protocol.allowed("question", []) and not protocol.allowed("db_query", ["read_code"])
    assert protocol.allowed("test_account", ["seed"]) and not protocol.allowed("warp", ["seed"])
