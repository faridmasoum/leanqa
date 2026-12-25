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


def test_time_left_follows_this_runs_pace_not_an_older_faster_run():
    """Earlier runs took 10 s per scenario; this one takes 30 s: after two, four are left, at the measured pace."""
    clock = Clock()
    names = [f"S{i}" for i in range(1, 7)]
    progress = Progress([(n, ["goto", "click"]) for n in names], history={n: 10.0 for n in names}, clock=clock)
    progress.set_phase("scenarios")
    for number in (1, 2):
        progress.scenario_started(number)
        for _ in range(2):
            clock.tick(15)
            progress.step_measured("goto" if not progress.step else "click", 15)
            progress.step_done()
        progress.scenario_ended(number)
    assert progress.history_pace() == 3.0
    assert 110 <= progress.eta() <= 130  # 4 scenarios x 10 s x 3, not 40 s


def test_scenarios_without_history_use_the_measured_step_times():
    clock = Clock()
    progress = Progress([("A", ["goto", "crawl"]), ("B", ["goto", "crawl"])], clock=clock)
    progress.set_phase("scenarios")
    progress.scenario_started(1)
    clock.tick(2)
    progress.step_measured("goto", 2)
    progress.step_done()
    clock.tick(40)
    progress.step_measured("crawl", 40)
    progress.step_done()
    progress.scenario_ended(1)
    assert 40 <= progress.eta() <= 44  # B: one goto (2 s) and one crawl (40 s), as measured


def test_a_wait_is_told_apart_from_testing_in_the_snapshot():
    clock = Clock()
    progress = two_scenarios(clock)
    progress.scenario_started(1)
    clock.tick(10)
    assert progress.snapshot()["waited_s"] == 0 and progress.snapshot()["waiting_for"] == ""
    progress.pause("sign-in")
    clock.tick(80)
    during = progress.snapshot()
    assert (during["elapsed_s"], during["waited_s"], during["waiting_for"]) == (10, 80, "sign-in")
    assert progress.resume() == (80, "sign-in")
    clock.tick(5)
    after = progress.snapshot()
    assert (after["elapsed_s"], after["waited_s"], after["waiting_for"]) == (15, 80, "")
    progress.pause("permission")
    clock.tick(20)
    assert progress.resume() == (20, "permission")
    assert progress.resume() is None  # nothing was waited for
    assert progress.snapshot()["waited_s"] == 100


def test_the_wait_a_run_is_in_is_the_one_named():
    clock = Clock()
    progress = two_scenarios(clock)
    progress.pause("sign-in")
    clock.tick(3)
    progress.pause("paused")  # a person pauses the run while it waits for a sign-in
    assert progress.snapshot()["waiting_for"] == "paused"
    assert progress.resume() == (3, "paused")


def test_the_timing_of_a_run_carries_what_it_waited():
    clock = Clock()
    progress = two_scenarios(clock)
    assert "waited_s" not in progress.timing()  # nothing waited: the summary's timing stays as it was
    progress.scenario_started(1)
    progress.pause("the coding agent")
    clock.tick(42)
    assert progress.timing()["waited_s"] == 42  # a wait still in progress counts
    progress.resume()
    clock.tick(1)
    assert progress.timing()["waited_s"] == 42


def test_the_progress_line_tells_waiting_from_testing():
    base = {"percent": 42, "phase": "scenarios", "scenario": "Checkout", "scenario_index": 3,
            "scenario_total": 7, "step_index": 5, "step_total": 12, "eta_s": 80}
    start = "PROGRESS: 42% (scenario 3/7 “Checkout”, step 5/12), 2 issues so far, about 80s left, "
    line = protocol.progress_line({**base, "elapsed_s": 35, "waited_s": 0, "waiting_for": ""}, 2)
    assert line == start + "35s elapsed"
    assert protocol.progress_line({**base, "elapsed_s": 190, "waited_s": 125, "waiting_for": ""}, 2) == \
        start + "3m10s testing, 2m05s waiting"
    assert protocol.progress_line({**base, "elapsed_s": 190, "waited_s": 125, "waiting_for": "sign-in"}, 2) == \
        start + "3m10s testing, 2m05s waiting (waiting for sign-in)"
