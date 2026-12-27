"""Round 21: conditions (throttle, offline) and code weight (unused code, memory growth)."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest
from playwright.async_api import BrowserContext

from leanqa.core import LeanQA
from leanqa.engine.checks import flows, weight
from leanqa.scenarios import generator, scope
from leanqa.scenarios.export import to_pytest
from leanqa.scenarios.model import (
    ACTIONS,
    NETWORK_PRESETS,
    Scenario,
    ScenarioError,
    resolve_throttle,
)

FIXTURE = Path(__file__).parent / "fixtures" / "round21" / "conditions_server.py"
# Throttled loads take seconds: a step may wait much longer than the default of these tests.
QUIET = {"auto_audit": False, "step_timeout_ms": 30000}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round21_conditions_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(autouse=True)
def fresh_state(site):
    site[0].reset()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, *texts: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts], **options)
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


def messages(core: LeanQA, detail: dict) -> list[str]:
    return [e.get("message", "") for e in core.db.run_events(detail["id"]) if e.get("type") == "log"]


def found(detail: dict, title: str) -> list[dict]:
    return [i for i in detail["issues"] if title in i["title"]]


def coverage_of(detail: dict, path: str) -> dict:
    pages = [p for p in detail["summary"]["coverage"]["pages"] if p["url"].split("?")[0].endswith(path)]
    assert pages, f"{path} is not in the coverage"
    return pages[0]


# --- no browser ----------------------------------------------------------------------------------------------------
def test_the_four_steps_are_registered_everywhere():
    for name in ("throttle", "offline", "unused_code", "memory"):
        assert name in ACTIONS
    for name in ("offline", "unused_code", "memory"):
        assert name in scope.CHECKS and name in scope.STEP_CHECKS and name not in scope.DEFAULT_CHECKS
        assert name not in scope.PAGE_AUDITS
    assert "throttle" not in scope.CHECKS  # a condition, not a check
    from leanqa.engine import runner

    assert {"offline", "unused_code", "memory"} <= runner.WIDE_STEPS
    assert "throttle" not in runner.WIDE_STEPS


def test_presets_follow_the_developer_tools_values():
    assert NETWORK_PRESETS["slow-3g"] == {"latency_ms": 400, "down_kbps": 400, "up_kbps": 400}
    assert NETWORK_PRESETS["fast-3g"] == {"latency_ms": 150, "down_kbps": 1600, "up_kbps": 750}
    assert NETWORK_PRESETS["slow-4g"] == {"latency_ms": 60, "down_kbps": 4000, "up_kbps": 3000}
    assert NETWORK_PRESETS["offline"] == {"offline": True}


def test_preset_resolution():
    slow = resolve_throttle("Slow-3G")
    assert (slow["network"], slow["latency_ms"], slow["down_kbps"], slow["up_kbps"]) == ("slow-3g", 400, 400, 400)
    assert slow["offline"] is False and slow["cpu"] == 1
    assert resolve_throttle("offline")["offline"] is True
    plain = resolve_throttle("none")
    assert (plain["network"], plain["down_kbps"], plain["cpu"], plain["offline"]) == ("none", None, 1, False)
    mixed = resolve_throttle({"network": "slow-4g", "cpu": 4})
    assert (mixed["network"], mixed["down_kbps"], mixed["cpu"]) == ("slow-4g", 4000, 4)
    only_cpu = resolve_throttle({"cpu": 6})
    assert (only_cpu["network"], only_cpu["cpu"], only_cpu["down_kbps"]) == ("none", 6, None)
    custom = resolve_throttle({"latency_ms": 250, "down_kbps": 800, "up_kbps": 300, "cpu": 2})
    assert (custom["network"], custom["latency_ms"], custom["down_kbps"], custom["up_kbps"], custom["cpu"]) \
        == ("custom", 250, 800, 300, 2)


@pytest.mark.parametrize("value, message", [
    ("dialup", "not a preset"),
    ({"network": "slow-5g"}, "did you mean"),
    ({"cpu": 50}, "1 to 20"),
    ({"cpu": 0.5}, "at least 1"),
    ({"cpu": "fast"}, "needs a number"),
    ({"network": "slow-3g", "down_kbps": 100}, "not both"),
    ({"down_kbps": 0}, "above 0"),
    ({"speed": 3}, "does not know"),
    ({}, "needs a preset"),
    (None, "needs a preset"),
])
def test_throttle_refuses_what_it_cannot_apply(value, message):
    with pytest.raises(ScenarioError) as raised:
        Scenario.from_dict({"name": "t", "steps": [{"throttle": value}]})
    assert message in str(raised.value)


def test_throttle_accepts_every_documented_form_and_round_trips():
    text = ("name: t\nsteps:\n  - throttle: slow-3g\n  - throttle: {network: fast-3g, cpu: 4}\n"
            "  - throttle: {latency_ms: 100, down_kbps: 500, up_kbps: 200, cpu: 20}\n  - throttle: {cpu: 1}\n"
            "  - throttle: none\n  - goto: /\n")
    scenario = Scenario.from_yaml(text)
    assert Scenario.from_yaml(scenario.to_yaml()).to_dict() == scenario.to_dict()


def test_step_values_of_the_flow_checks_are_checked():
    parsed = Scenario.from_yaml("name: s\nsteps:\n  - offline: {}\n  - offline: [/a, /b]\n  - unused_code: /a\n"
                                "  - unused_code:\n  - memory: {}\n  - memory: {path: /x, rounds: 10, mode: spa}\n")
    assert [s.value for s in parsed.steps] == [[], ["/a", "/b"], ["/a"], [], {}, {"path": "/x", "rounds": 10, "mode": "spa"}]
    for bad, message in (("memory: {rounds: 11}", "1 to 10"), ("memory: {rounds: 2.5}", "whole number"),
                         ("memory: {mode: tab}", "navigate"), ("memory: {depth: 3}", "does not know"),
                         ("offline: 5", "list of paths"), ("unused_code: [nothing]", "list of paths")):
        with pytest.raises(ScenarioError) as raised:
            Scenario.from_yaml(f"name: s\nsteps:\n  - {bad}\n")
        assert message in str(raised.value), bad


def test_used_bytes_from_nested_ranges():
    # the whole script ran once; a function inside it never ran
    assert weight.used_bytes([(0, 100, 1), (20, 60, 0)], 100) == 60
    # a function that did not run, with a branch inside it that did run (a count above 0 inside a count of 0)
    assert weight.used_bytes([(0, 100, 1), (20, 60, 0), (30, 40, 2)], 100) == 70
    # nothing ran: the script's own range has count 0
    assert weight.used_bytes([(0, 100, 0)], 100) == 0
    # unsorted input and ranges that end where the next one starts
    assert weight.used_bytes([(50, 70, 0), (0, 100, 3), (10, 50, 0), (70, 90, 0)], 100) == 100 - 40 - 20 - 20


def test_used_bytes_with_overlap_empty_and_out_of_range_input():
    # partly overlapping, not nested: the later-starting range decides where they overlap
    assert weight.used_bytes([(0, 60, 1), (40, 100, 0)], 100) == 40
    assert weight.used_bytes([], 100) == 0
    assert weight.used_bytes([(10, 10, 5)], 100) == 0  # an empty range covers nothing
    assert weight.used_bytes([(0, 500, 1)], 100) == 100  # a range past the end is cut to the script
    assert weight.used_bytes([(0, 50, 1)], 100) == 50  # what no range covers did not run
    assert weight.used_bytes([(0, 100, 1), (0, 100, 0)], 100) == 0  # same span twice: the later one is inner


def test_union_bytes():
    assert weight.union_bytes([], 100) == 0
    assert weight.union_bytes([(0, 10), (5, 20), (30, 40)], 100) == 30
    assert weight.union_bytes([(0, 10), (0, 10)], 100) == 10
    assert weight.union_bytes([(90, 300)], 100) == 10


def test_unused_code_thresholds():
    kib = 1024
    assert weight.unused_severity("js", 400 * kib, 300 * kib) == "low"
    assert weight.unused_severity("js", 1200 * kib, 600 * kib) == "medium"
    assert weight.unused_severity("js", 400 * kib, 100 * kib) is None  # too small
    assert weight.unused_severity("js", 1000 * kib, 400 * kib) is None  # under half of the page's own JavaScript
    assert weight.unused_severity("css", 120 * kib, 100 * kib) == "low"
    assert weight.unused_severity("css", 120 * kib, 40 * kib) is None
    assert weight.unused_severity("css", 200 * kib, 100 * kib) is None  # under 60 percent
    assert weight.unused_severity("js", 0, 0) is None


def test_files_are_split_by_host_and_listed_worst_first():
    files = [{"url": "http://shop.test/a.js", "total": 10, "unused": 2},
             {"url": "http://cdn.vendor.test/v.js", "total": 100, "unused": 90},
             {"url": "http://shop.test/b.js", "total": 50, "unused": 40}]
    own, other = weight.split_files(files, "http://shop.test/cart")
    assert [f["url"] for f in own] == ["http://shop.test/b.js", "http://shop.test/a.js"]
    assert [f["url"] for f in other] == ["http://cdn.vendor.test/v.js"]
    assert weight.totals(own) == {"total": 60, "unused": 42}


MB = 1024 * 1024


def test_growth_rule_steady_rise_is_a_leak():
    verdict = weight.judge_growth([2 * MB, 8 * MB, 14 * MB, 20 * MB, 26 * MB, 32 * MB])
    assert verdict["severity"] == "low" and verdict["rises"] == 5 and verdict["growth"] == 30 * MB
    assert weight.judge_growth([2 * MB, 20 * MB, 40 * MB, 60 * MB, 80 * MB])["severity"] == "medium"


def test_growth_rule_one_jump_then_flat_is_state_kept_on_purpose():
    verdict = weight.judge_growth([2 * MB, 40 * MB, 40 * MB, 41 * MB, 40 * MB, 41 * MB])
    assert verdict["growth"] > 10 * MB and verdict["severity"] is None and verdict["rises"] == 1


def test_growth_rule_noise_around_zero_files_nothing():
    assert weight.judge_growth([20 * MB, 20.4 * MB, 19.8 * MB, 20.3 * MB, 19.9 * MB, 20.2 * MB])["severity"] is None
    assert weight.judge_growth([20 * MB, 19 * MB, 21 * MB, 18 * MB, 22 * MB])["severity"] is None
    # growing, but too little to matter, or too small a share of a big heap
    assert weight.judge_growth([1 * MB, 2 * MB, 3 * MB, 4 * MB, 5 * MB])["severity"] is None
    assert weight.judge_growth([100 * MB, 104 * MB, 108 * MB, 112 * MB, 116 * MB])["severity"] is None


def test_goal_words_pick_the_new_checks_and_they_are_not_default():
    for goal, check in (("does the app work offline?", "offline"), ("check the service worker", "offline"),
                        ("what if the connection drops", "offline"), ("is it a PWA", "offline"),
                        ("how much unused code is there", "unused_code"), ("find dead code", "unused_code"),
                        ("reduce the bundle size", "unused_code"), ("check the code coverage", "unused_code"),
                        ("is there a memory leak", "memory"), ("watch the heap", "memory")):
        assert check in generator.checks_for_goal(goal), goal
    assert generator.checks_for_goal("check the contrast") == ["a11y", "keyboard"]  # nothing new leaks in
    # what the goal rules out is not asked for (R18-1)
    assert "memory" not in generator.checks_for_goal("check contrast, do not look at memory")
    for key in ("offline", "unused_code", "memory"):
        assert key not in generator.SMART_PACKS  # a run without a goal, or "everything", never runs them
    scenarios, _ = generator.scenarios_for_goal("is there a memory leak on the home page")
    assert [s.steps[0].action for s in scenarios] == ["memory"]
    everything, _ = generator.scenarios_for_goal("run a full regression")
    assert not {"offline", "unused_code", "memory"} & {s.action for sc in everything for s in sc.steps}


def test_scope_turns_the_checks_into_steps():
    scenarios = scope.checks_beside_scenarios(["/a", "/b"], ["offline", "unused_code", "memory"])
    actions = [(s.action, s.value) for s in scenarios[0].steps]
    assert ("offline", ["/a", "/b"]) in actions and ("unused_code", ["/a", "/b"]) in actions
    assert ("memory", {"path": "/a"}) in actions and ("memory", {"path": "/b"}) in actions
    with pytest.raises(scope.ScopeError) as raised:  # a hint, not a check name: refused with the name it means
        scope.split_checks(["pwa", "memory_leak", "dead_code"])
    assert "did you mean offline?" in str(raised.value) and "did you mean unused_code?" in str(raised.value)
    assert scope.suggest("pwa") == "offline" and scope.suggest("dead_code") == "unused_code"
    assert scope.split_checks(["offline", "memory", "unused_code"]) == (["offline", "memory", "unused_code"], [])


def test_export_writes_throttle_as_playwright_code_and_the_rest_as_comments():
    scenario = Scenario.from_yaml("name: x\nsteps:\n  - throttle: {network: slow-3g, cpu: 4}\n  - goto: /\n"
                                  "  - offline: [/]\n  - unused_code: {}\n  - memory: {path: /, rounds: 3}\n")
    text = to_pytest([scenario], "http://127.0.0.1:1")
    compile(text, "exported", "exec")
    assert "Network.emulateNetworkConditions" in text and "'downloadThroughput': 51200" in text
    assert "Emulation.setCPUThrottlingRate" in text and "'rate': 4" in text
    for name in ("offline", "unused_code", "memory"):
        assert f"# LeanQA smart step with no Playwright equivalent: {name}" in text


class FakeCdp:
    def __init__(self):
        self.sent: list[tuple[str, dict]] = []

    async def send(self, method: str, params: dict | None = None) -> dict:
        self.sent.append((method, params or {}))
        return {}

    async def detach(self) -> None:
        pass


class FakePage:
    def __init__(self, cdp: FakeCdp):
        self.cdp = cdp
        self.context = self
        self.url = "http://x.test/"

    async def new_cdp_session(self, _page):
        return self.cdp

    async def goto(self, *_a, **_k):
        return None

    async def wait_for_timeout(self, _ms):
        return None

    async def evaluate(self, *_a, **_k):
        return True


class FakeCtx:
    def __init__(self):
        self.lines: list[str] = []
        self.issues: list[tuple] = []
        self.conditions = None
        self.conditions_cdp = None
        self.conditions_context = None

    def log(self, message, level="info"):
        self.lines.append(message)

    async def add_issue(self, *a, **k):
        self.issues.append(a)


async def test_slow_network_keeps_the_numbers_it_always_used():
    cdp = FakeCdp()
    await flows.slow_network(FakePage(cdp), FakeCtx(), "http://x.test/")  # type: ignore[arg-type]
    emulated = [p for m, p in cdp.sent if m == "Network.emulateNetworkConditions"]
    assert emulated[0] == {"offline": False, "latency": 400, "downloadThroughput": 50 * 1024,
                           "uploadThroughput": 25 * 1024}
    assert emulated[-1] == {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1}


async def test_throttle_applies_numbers_marks_the_context_and_resets():
    cdp, ctx = FakeCdp(), FakeCtx()
    page = FakePage(cdp)
    await flows.throttle(page, ctx, {"network": "fast-3g", "cpu": 4})  # type: ignore[arg-type]
    assert ctx.conditions == {"network": "fast-3g", "cpu": 4}
    network = [p for m, p in cdp.sent if m == "Network.emulateNetworkConditions"][-1]
    assert network == {"offline": False, "latency": 150, "downloadThroughput": 1600 * 128,
                       "uploadThroughput": 750 * 128}
    assert ("Emulation.setCPUThrottlingRate", {"rate": 4}) in cdp.sent
    await flows.reset_conditions(ctx)  # type: ignore[arg-type]
    assert ctx.conditions is None and ctx.conditions_cdp is None
    assert cdp.sent[-2:] == [("Network.emulateNetworkConditions",
                              {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1}),
                             ("Emulation.setCPUThrottlingRate", {"rate": 1})] or \
        ("Emulation.setCPUThrottlingRate", {"rate": 1}) in cdp.sent
    await flows.throttle(page, ctx, "none")  # type: ignore[arg-type]
    assert ctx.conditions is None  # nothing to hold: no session kept


# --- in the browser: conditions ------------------------------------------------------------------------------------
LOAD = "  - goto: /cond/plain\n  - wait_until: {text: Loaded in, timeout_ms: 30000}\n  - wait: 2500\n"


async def test_slow_3g_slows_the_load_and_the_next_scenario_is_back_to_normal(core, site):
    module, base = site
    detail = await run(
        core, base,
        f"name: Normal\nsteps:\n{LOAD}",
        f"name: Slow\nsteps:\n  - throttle: slow-3g\n{LOAD}  - throttle: none\n",
        f"name: Normal again\nsteps:\n{LOAD}")
    normal, slow, after = module.beacons("plain")
    assert slow >= 2 * normal, (normal, slow)  # a lower bound only: a busy machine makes everything slower
    assert slow >= 2 * after, (slow, after)  # the scenario's end reset the conditions
    log = messages(core, detail)
    assert any("throttle: network slow-3g" in line and "not comparable" in line for line in log)
    assert any("throttle: back to normal speed" in line for line in log)
    assert detail["summary"]["scenarios"]["total"] == 3


async def test_a_throttle_left_on_is_reset_when_the_scenario_ends_or_fails(core, site):
    module, base = site
    detail = await run(
        core, base,
        "name: Left on\nsteps:\n  - throttle: {network: slow-4g, cpu: 2}\n  - goto: /cond/plain\n"
        "  - expect_text: this text is not on the page\n",
        f"name: After\nsteps:\n{LOAD}")
    first, after = detail["results"][0], detail["results"][1]
    assert first["status"] == "failed" and after["status"] == "passed"
    assert any("throttle: conditions reset" in line for line in messages(core, detail))
    slow_4g, normal = module.beacons("plain")
    assert slow_4g > 0 and normal > 0


async def test_cpu_throttle_slows_a_busy_loop(core, site):
    module, base = site
    work = "  - goto: /cond/cpu\n  - wait_until: {text: Busy loop, timeout_ms: 30000}\n  - wait: 800\n"
    await run(core, base, f"name: Normal\nsteps:\n{work}",
              f"name: Throttled\nsteps:\n  - throttle: {{cpu: 6}}\n{work}  - throttle: none\n")
    normal, slowed = module.beacons("cpu")
    assert slowed >= 3 * normal, (normal, slowed)


# --- in the browser: offline ---------------------------------------------------------------------------------------
BACK_ONLINE = "  - goto: /cond/plain\n  - expect_text: Loaded in\n"


async def test_offline_judges_each_kind_of_page_and_leaves_the_run_online(core, site):
    _, base = site
    detail = await run(
        core, base,
        f"name: PWA\nsteps:\n  - goto: /cond/pwa\n  - offline: [/cond/pwa]\n{BACK_ONLINE}",
        f"name: Plain\nsteps:\n  - goto: /cond/plain\n  - offline: [/cond/plain]\n{BACK_ONLINE}",
        f"name: Fragile\nsteps:\n  - goto: /cond/fragile\n  - offline: [/cond/fragile]\n{BACK_ONLINE}",
        f"name: Sturdy\nsteps:\n  - goto: /cond/sturdy\n  - offline: [/cond/sturdy]\n{BACK_ONLINE}")
    # every scenario loaded a page normally after the check: it left the connection on
    assert [r["status"] for r in detail["results"]] == ["passed"] * 4, [(r["name"], r["error"]) for r in detail["results"]]
    log = messages(core, detail)
    assert any("/cond/pwa works offline" in line for line in log)

    by_page = {}
    for issue in detail["issues"]:
        if "offline" in issue["title"].lower() or "connection drops" in issue["title"]:
            by_page.setdefault(issue["url"].split("?")[0].rsplit("/", 1)[-1], []).append(issue)
    assert "pwa" not in by_page  # works offline: nothing to file
    plain = by_page["plain"]
    assert [(i["severity"], i["title"]) for i in plain] == [("info", "The page does not work offline")]
    assert "offline fallback" in plain[0]["description"]
    fragile = {i["title"]: i for i in by_page["fragile"]}
    assert fragile["The page breaks when the connection drops"]["severity"] == "low"
    assert "Failed to fetch" in fragile["The page breaks when the connection drops"]["description"] \
        or "fetch" in fragile["The page breaks when the connection drops"]["description"].lower()
    assert fragile["The page does not work offline"]["severity"] == "info"
    sturdy = {i["title"] for i in by_page["sturdy"]}
    assert sturdy == {"The page does not work offline"}  # a visible message is a pass
    assert not any(i["severity"] in ("medium", "high", "critical") for i in detail["issues"]
                   if i["title"] == "The page does not work offline")
    # nothing is clicked that could change data on a page with no safe control: the half is skipped with a reason
    assert "offline" in coverage_of(detail, "/cond/plain")["done"]
    assert "no control" in coverage_of(detail, "/cond/plain")["skipped"]["offline:in-page"]
    assert "offline:in-page" in coverage_of(detail, "/cond/fragile")["done"]


async def test_offline_without_paths_uses_the_open_page(core, site):
    _, base = site
    detail = await run(core, base, f"name: Open page\nsteps:\n  - goto: /cond/plain\n  - offline: {{}}\n{BACK_ONLINE}")
    assert detail["results"][0]["status"] == "passed"
    assert found(detail, "does not work offline")[0]["url"].endswith("/cond/plain")


# --- in the browser: code weight -----------------------------------------------------------------------------------
async def test_unused_code_files_the_heavy_page_and_not_the_lean_one(core, site):
    _, base = site
    detail = await run(core, base, "name: Weight\nsteps:\n  - unused_code: [/cond/bloat, /cond/lean]\n")
    assert detail["results"][0]["status"] == "passed"
    js = found(detail, "of JavaScript is loaded but not used")
    css = found(detail, "of CSS is loaded but not used")
    assert len(js) == 1 and len(css) == 1
    assert js[0]["url"].endswith("/cond/bloat") and js[0]["kind"] == "perf" and js[0]["severity"] == "low"
    assert js[0]["details"]["unused"] >= 300 * 1000
    assert js[0]["details"]["unused_percent"] >= 90
    files = js[0]["details"]["files"]
    assert files[0]["url"].endswith("/cond/big.js") and files[0]["unused"] >= 300 * 1000
    assert all("third.js" not in f["url"] for f in files)  # another host: listed apart, not counted
    assert any(f["url"].endswith("/cond/third.js") for f in js[0]["details"]["other_hosts"])
    assert css[0]["details"]["unused_percent"] >= 90 and css[0]["details"]["unused"] >= 50 * 1024
    assert not [i for i in detail["issues"] if i["url"].endswith("/cond/lean")]
    weight_summary = detail["summary"]["code_weight"]
    assert set(weight_summary) == {"/cond/bloat", "/cond/lean"}
    assert weight_summary["/cond/bloat"]["js"]["unused"] == js[0]["details"]["unused"]
    assert weight_summary["/cond/bloat"]["css"]["total"] > 100 * 1000
    lean = weight_summary["/cond/lean"]
    assert lean["js"]["total"] > 0 and lean["js"]["unused"] < lean["js"]["total"] * 0.1
    assert any("unused_code:" in line and "/cond/bloat" in line and "filed as low" in line
               for line in messages(core, detail))


# --- in the browser: memory ----------------------------------------------------------------------------------------
async def test_memory_in_an_app_that_keeps_every_view_is_a_leak(core, site):
    _, base = site
    detail = await run(core, base, "name: Leak\nsteps:\n  - memory: {path: /cond/leak, rounds: 5, mode: spa}\n"
                                   "  - memory: {path: /cond/noleak, rounds: 5, mode: spa}\n")
    assert detail["results"][0]["status"] == "passed"
    leaks = found(detail, "Memory grows each time the page is opened")
    assert len(leaks) == 1 and leaks[0]["url"].endswith("/cond/leak")  # the tidy app files nothing
    assert leaks[0]["severity"] in ("low", "medium") and leaks[0]["kind"] == "perf"
    assert "after 5 visits" in leaks[0]["title"]
    details = leaks[0]["details"]
    assert len(details["heap_mb"]) == 6 and details["heap_mb"][-1] > details["heap_mb"][0] + 10
    assert len(details["dom_nodes"]) == 6 and len(details["event_listeners"]) == 6
    readings = detail["summary"]["memory"]
    assert set(readings) == {"/cond/leak", "/cond/noleak"}
    assert readings["/cond/leak"]["heap_mb"] == details["heap_mb"] and readings["/cond/leak"]["mode"] == "spa"
    tidy = readings["/cond/noleak"]["heap_mb"]
    assert max(tidy[2:]) - min(tidy[2:]) < 5  # level once the first view is kept


async def test_memory_by_visits_to_the_address_and_without_a_safe_control(core, site):
    _, base = site
    detail = await run(core, base, "name: Visits\nsteps:\n  - memory: {path: /cond/noleak, rounds: 2}\n"
                                   "  - memory: {path: /cond/plain, rounds: 2, mode: spa}\n")
    assert not found(detail, "Memory grows")
    assert len(detail["summary"]["memory"]["/cond/noleak"]["heap_mb"]) == 3
    assert "/cond/plain" not in detail["summary"]["memory"]
    assert "no control" in coverage_of(detail, "/cond/plain")["skipped"]["memory"]


# --- where there is no DevTools protocol ---------------------------------------------------------------------------
async def test_the_checks_say_they_cannot_measure_without_the_devtools_protocol(core, site, monkeypatch):
    _, base = site

    async def refuse(self, *_args, **_kwargs):
        raise RuntimeError("CDP sessions are only available in Chromium")

    monkeypatch.setattr(BrowserContext, "new_cdp_session", refuse)
    detail = await run(
        core, base,
        "name: Not here\nsteps:\n  - throttle: slow-3g\n  - goto: /cond/plain\n"
        "  - unused_code: [/cond/bloat]\n  - memory: {path: /cond/leak, mode: spa}\n  - throttle: none\n")
    # offline is not on this list: it goes through the browser context, which every engine has
    assert not [i for i in detail["issues"] if i["kind"] in ("perf", "network")]
    for path, check in (("/cond/bloat", "unused_code"), ("/cond/leak", "memory")):
        assert coverage_of(detail, path)["skipped"][check] == "not measurable on this browser"
    log = messages(core, detail)
    for name in ("throttle", "unused_code", "memory"):
        assert any(line.startswith(f"{name}: not measurable on this browser") for line in log), name
    assert "code_weight" not in detail["summary"] and "memory" not in detail["summary"]




# --- the speed audit under a throttle; the runner knows the new checks ---------------------------------------------

def test_a_throttled_measurement_names_its_conditions():
    from leanqa.engine.checks.page import _conditions_text

    assert _conditions_text({"network": "slow-3g", "cpu": 4}) == "network slow-3g, CPU 4x slower"
    assert _conditions_text({"network": "fast-3g", "cpu": 1}) == "network fast-3g"
    assert _conditions_text({"network": {"latency_ms": 100}, "cpu": 1}) == "custom network"
    assert _conditions_text({"cpu": 2.5}) == "CPU 2.5x slower"


async def test_the_speed_audit_under_a_throttle_is_judged_on_its_own_load_and_kept_apart(core, site):
    _, base = site
    yaml = ("name: Slow phone\nsteps:\n  - throttle: {network: slow-3g, cpu: 4}\n  - goto: /cond/plain\n"
            "  - audit: [perf]\n")
    detail = await run(core, base, yaml)
    lines = messages(core, detail)
    perf = [i for i in detail["issues"] if i["kind"] == "perf"]
    assert perf, "a 200 KB page on slow-3g is slow: the audit must have found it"  # else the test proves nothing
    for issue in perf:
        assert issue["details"].get("conditions") == {"network": "slow-3g", "cpu": 4}, issue["details"]
        assert "Measured under throttling (network slow-3g, CPU 4x slower)" in issue["description"]
        assert len(issue["details"].get("samples") or [0]) == 1  # never measured again on an unthrottled tab
    assert any("measured under throttling (network slow-3g, CPU 4x slower)" in line for line in lines), lines
    assert not any("more times before filing" in line for line in lines), lines


def test_the_new_checks_count_as_page_steps_and_report_when_they_never_ran():
    from leanqa.engine import runner
    from leanqa.engine.progress import step_weight

    for name in ("offline", "unused_code", "memory"):
        assert name in runner.NEEDS_PAGE and name in runner.RECORDED_CHECKS
        assert runner.STEP_CHECK_ACTIONS[name] == name
        assert step_weight(name) > 1
