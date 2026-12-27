"""Round 21: the speed audit measures first paint, blocking time, interaction response and memory, and a project
can set budgets for what it measures."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa import projectfile
from leanqa.core import LeanQA
from leanqa.engine import hostload
from leanqa.engine.checks import budgets as budget_rules
from leanqa.engine.checks import page as page_checks
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round21" / "speed_server.py"
PERF_SETTINGS = {"auto_audit": False, "step_timeout_ms": 12000}
CALM = {"load1": 0.4, "cpus": 8, "per_cpu": 0.05, "busy": False}
BUSY = {"load1": 55.0, "cpus": 8, "per_cpu": 6.88, "busy": True}
VISIT = "name: Visit\nsteps:\n  - goto: {path}\n  - audit: [perf]\n"
CLICK_GO = "name: Click\nsteps:\n  - goto: /speed/slowclick\n  - click: Go\n  - audit: [perf]\n"


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round21_speed_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(autouse=True)
def fresh_state(site):
    site[0].reset()


@pytest.fixture(autouse=True)
def calm_machine(monkeypatch):
    """The machine is idle unless a test says otherwise, so a severity does not depend on what else is running."""
    monkeypatch.setattr(hostload, "sample", lambda: CALM)


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


@pytest.fixture
def measured(monkeypatch):
    """The measures the perf audit judged, in order: the first load of a page first, then (when a timing looked bad
    and the page was measured again) the median it judged on."""
    seen: list[dict] = []
    original = page_checks._perf_problems

    def spy(m, limits=None):
        if not seen or seen[-1] is not m:
            seen.append(m)
        return original(m, limits)

    monkeypatch.setattr(page_checks, "_perf_problems", spy)
    return seen


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or PERF_SETTINGS})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=180)
    return core.run_detail(started["id"])


def with_budgets(budgets: dict) -> dict:
    # A project file makes the run ask what it does not declare; "unattended" answers those with the safe "no"
    return {"options": {"settings": {"budgets": budgets, "unattended": True}}}


def perf_issues(detail: dict, metric: str | None = None) -> list[dict]:
    return [i for i in detail["issues"] if i["kind"] == "perf" and (metric is None or i["details"].get("metric") == metric)]


def log_lines(core: LeanQA, detail: dict) -> list[str]:
    return [e.get("message", "") for e in core.db.run_events(detail["id"])]


# --- the new measures, in a browser -----------------------------------------------------------------------------

async def test_a_small_page_files_nothing_and_every_new_measure_is_given(core, site, measured):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/fast"))
    assert perf_issues(detail) == [], perf_issues(detail)
    m = measured[0]
    assert isinstance(m["fcp"], int | float) and m["fcp"] > 0
    assert isinstance(m["tbt"], int | float) and isinstance(m["long_tasks"], int)
    assert m["long_task_max"] is not None
    assert m["inp"] is None  # nothing was clicked: not "fast", not 0
    assert m["js_heap_mb"] is None or m["js_heap_mb"] > 0


async def test_a_script_that_blocks_the_page_files_blocking_time_and_not_a_second_long_task(core, site, measured):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/blocking"))
    [issue] = perf_issues(detail, "tbt")
    # The machine is reported idle here; on a really busy one the issue would be info (see the busy test below).
    assert issue["severity"] in ("low", "medium"), issue["severity"]
    assert issue["title"] in ("Some blocking time while loading", "Page blocked by long scripts")
    assert issue["details"]["value"] >= 200, issue["details"]
    assert perf_issues(detail, "long_task_max") == []  # one cause, one issue
    assert measured[0]["long_tasks"] >= 1 and measured[0]["long_task_max"] >= 300


async def test_a_busy_machine_makes_blocking_time_info(core, site, monkeypatch):
    monkeypatch.setattr(hostload, "sample", lambda: BUSY)
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/blocking"))
    [issue] = perf_issues(detail, "tbt")
    assert issue["severity"] == "info" and issue["details"]["busy_host"] is True
    assert "Measured while this machine was busy" in issue["description"]


async def test_a_development_server_makes_blocking_time_info(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/dev/blocking"))
    [issue] = perf_issues(detail, "tbt")
    assert issue["severity"] == "info" and issue["details"]["dev_server"] == "Werkzeug"


async def test_a_late_first_paint_is_filed(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/latepaint"))
    [issue] = perf_issues(detail, "fcp")
    assert issue["title"] in ("First contentful paint needs improvement", "Slow first contentful paint")
    assert issue["severity"] in ("low", "medium")
    assert issue["details"]["value"] >= 1800, issue["details"]
    assert len(issue["details"]["samples"]) == 3  # a timing: measured again and judged on the median


async def test_a_slow_click_is_measured_and_filed(core, site, measured):
    _, base = site
    detail = await run(core, base, CLICK_GO)
    m = measured[0]
    assert m["inp"] is not None and m["inp"] >= 200, m
    [issue] = perf_issues(detail, "inp")
    assert issue["title"] in ("Response to an interaction could be faster", "Slow response to a click or key press")
    assert issue["details"]["samples"] == [m["inp"]]  # no interaction on a reload: it is not measured again


async def test_the_same_page_without_a_click_has_no_interaction_measure(core, site, measured):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/slowclick"))
    assert measured[0]["inp"] is None
    assert perf_issues(detail, "inp") == []


# --- budgets, in a browser ----------------------------------------------------------------------------------------

async def test_a_page_weight_budget_files_and_a_passed_lcp_budget_does_not(core, site):
    _, base = site
    # The weight is measured in whole KB, so a page with budget room above 0 KB needs some bytes: the heavy page
    detail = await run(core, base, VISIT.format(path="/speed/heavy"),
                       **with_budgets({"lcp_ms": 100000, "transfer_kb": 100}))
    [issue] = perf_issues(detail)
    assert issue["title"] == "Over the page weight budget" and issue["severity"] == "medium"
    assert issue["details"]["budget"] == 100 and issue["details"]["budget_source"] == "leanqa.yml budgets"
    assert "leanqa.yml budgets" in issue["description"] and "100 KB" in issue["description"]
    assert perf_issues(detail, "lcp") == []
    lines = log_lines(core, detail)
    assert any("has budgets: lcp 100000" in m for m in lines), lines
    assert any("lcp" in m and "is within its budget of 100000" in m for m in lines), lines
    assert any("transfer_kb" in m and "is over its budget of 100" in m for m in lines), lines


async def test_a_page_within_its_weight_budget_files_nothing(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/heavy"), **with_budgets({"transfer_kb": 100000}))
    assert perf_issues(detail) == []


async def test_a_budget_replaces_the_built_in_limit_even_when_it_passes(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/blocking"), **with_budgets({"tbt_ms": 100000}))
    assert perf_issues(detail, "tbt") == [] and perf_issues(detail, "long_task_max") == []
    assert perf_issues(detail) == [], perf_issues(detail)


async def test_a_blocking_time_budget_is_the_only_blocking_finding_when_exceeded(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/blocking"), **with_budgets({"tbt_ms": 100}))
    [issue] = perf_issues(detail)
    assert issue["title"] == "Over the TBT budget" and issue["severity"] == "medium"
    assert issue["details"]["metric"] == "tbt" and issue["details"]["value"] >= 200


async def test_a_busy_machine_makes_a_timing_budget_info_and_not_a_weight_budget(core, site, monkeypatch):
    monkeypatch.setattr(hostload, "sample", lambda: BUSY)
    _, base = site
    text = ("name: Two pages\nsteps:\n  - goto: /speed/blocking\n  - audit: [perf]\n"
            "  - goto: /speed/heavy\n  - audit: [perf]\n")
    detail = await run(core, base, text, **with_budgets({"tbt_ms": 100, "transfer_kb": 100}))
    by_title = {i["title"]: i for i in perf_issues(detail)}
    assert by_title["Over the TBT budget"]["severity"] == "info"
    assert by_title["Over the TBT budget"]["details"]["busy_host"] is True
    assert by_title["Over the page weight budget"]["severity"] == "medium"
    assert "busy_host" not in by_title["Over the page weight budget"]["details"]


TWO_PAGES = ("name: Two pages\nsteps:\n  - goto: /speed/blocking\n  - audit: [perf]\n"
             "  - goto: /speed/heavy\n  - audit: [perf]\n")


async def test_a_path_pattern_sets_another_budget_for_matching_pages_only(core, site):
    _, base = site
    detail = await run(core, base, TWO_PAGES,
                       **with_budgets({"transfer_kb": 100000, "paths": {"/speed/h*": {"transfer_kb": 100}}}))
    [issue] = perf_issues(detail, "transfer_kb")  # the heavy page only: the other page keeps the general limit
    assert issue["title"] == "Over the page weight budget" and issue["url"].endswith("/speed/heavy"), issue["url"]
    assert issue["details"]["budget"] == 100
    assert issue["details"]["budget_source"] == 'leanqa.yml budgets.paths "/speed/h*"'
    assert 'budgets.paths "/speed/h*"' in issue["description"]


async def test_a_path_pattern_can_loosen_the_general_budget(core, site):
    _, base = site
    detail = await run(core, base, TWO_PAGES,
                       **with_budgets({"transfer_kb": 100, "paths": {"/speed/h*": {"transfer_kb": 100000}}}))
    assert perf_issues(detail, "transfer_kb") == []  # (the blocking page still files its own blocking time)
    lines = log_lines(core, detail)
    assert any("/speed/heavy" in m and 'budgets.paths "/speed/h*"' in m for m in lines), lines


async def test_a_script_size_budget_is_judged_on_the_wire_bytes_of_the_page(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/heavy"), **with_budgets({"js_kb": 100}))
    [issue] = perf_issues(detail)
    assert issue["title"] == "Over the JavaScript size budget" and issue["severity"] == "medium"
    assert 500 <= issue["details"]["value"] <= 700, issue["details"]  # about 600 KB of script
    assert issue["details"]["metrics"]["js_kb"] == issue["details"]["value"]


async def test_a_script_size_budget_that_is_not_exceeded_files_nothing(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/heavy"), **with_budgets({"js_kb": 100000}))
    assert perf_issues(detail) == []
    assert any("js_kb" in m and "is within its budget of 100000" in m for m in log_lines(core, detail))


async def test_a_script_size_budget_is_not_judged_without_the_request_log(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/heavy"), {**PERF_SETTINGS, "capture_network": "off"},
                       **with_budgets({"js_kb": 100}))
    assert perf_issues(detail) == []
    said = [m for m in log_lines(core, detail) if "js_kb budget cannot be judged" in m]
    assert len(said) == 1 and "capture_network is off" in said[0], said
    assert "budget-js-kb" in [n["code"] for n in detail["summary"]["notices"]]


async def test_an_interaction_budget_on_a_page_nobody_clicked_is_not_judged(core, site):
    _, base = site
    detail = await run(core, base, VISIT.format(path="/speed/slowclick"), **with_budgets({"inp_ms": 50}))
    assert perf_issues(detail) == []
    assert any("inp is not known" in m for m in log_lines(core, detail))


async def test_an_interaction_budget_is_judged_after_a_click(core, site):
    _, base = site
    detail = await run(core, base, CLICK_GO, **with_budgets({"inp_ms": 50}))
    [issue] = perf_issues(detail, "inp")  # the click's long task also counts as blocking time: another metric
    assert issue["title"] == "Over the INP budget" and issue["details"]["value"] >= 200


# --- the project file ---------------------------------------------------------------------------------------------

def test_budgets_are_read_from_the_project_file(tmp_path):
    (tmp_path / "leanqa.yml").write_text(
        'budgets:\n  lcp_ms: 2500\n  js_kb: 400\n  paths:\n    "/checkout*": {lcp_ms: 3000}\n', encoding="utf-8")
    spec = projectfile.resolve(str(tmp_path))
    assert spec.budgets.lcp_ms == 2500 and spec.budgets.js_kb == 400 and spec.budgets.cls is None
    assert spec.budgets.paths["/checkout*"].lcp_ms == 3000
    merged = projectfile.resolve(str(tmp_path), {"budgets": {"cls": 0.1, "paths": {"/cart": {"requests": 50}}}})
    assert merged.budgets.lcp_ms == 2500 and merged.budgets.cls == 0.1  # settings add to the file
    assert set(merged.budgets.paths) == {"/checkout*", "/cart"}


@pytest.mark.parametrize("budgets", [{"lcp": 2500}, {"paths": {"/x": {"fcp": 1}}}])
def test_an_unknown_budget_key_is_refused_with_the_valid_keys(budgets):
    with pytest.raises(projectfile.ProjectFileError) as caught:
        projectfile.parse({"budgets": budgets})
    text = str(caught.value)
    for key in ("lcp_ms", "fcp_ms", "inp_ms", "tbt_ms", "cls", "ttfb_ms", "transfer_kb", "requests", "js_kb"):
        assert key in text, text


def test_a_budget_that_is_not_a_positive_number_is_refused():
    for bad in ({"lcp_ms": 0}, {"lcp_ms": -5}, {"lcp_ms": "fast"}, {"cls": -0.1}):
        with pytest.raises(projectfile.ProjectFileError):
            projectfile.parse({"budgets": bad})


async def test_a_run_with_an_unknown_budget_key_is_refused_before_it_starts(core, site):
    _, base = site
    project = await core.create_project(base_url=base, with_outline=False)
    with pytest.raises(projectfile.ProjectFileError, match="lcp_ms"):
        await core.start_run(project["id"], scenarios=[Scenario.from_yaml(VISIT.format(path="/speed/fast"))],
                             options={"settings": {"budgets": {"lcp": 1}}})


def test_the_reference_text_names_the_budgets_block():
    assert "budgets:" in projectfile.REFERENCE and "js_kb" in projectfile.REFERENCE


# --- thresholds, without a browser --------------------------------------------------------------------------------

def good(**changes) -> dict:
    base = {"lcp": 1000, "cls": 0, "ttfb": 100, "transfer_kb": 100, "requests": 10, "heavy": [], "fcp": 500,
            "tbt": 0, "long_tasks": 0, "long_task_max": 0, "inp": None, "js_heap_mb": 20.0}
    return {**base, **changes}


def found(m: dict, limits=None) -> dict[str, tuple[str, str]]:
    """metric -> (severity, title)"""
    return {p[2]: (p[0], p[1]) for p in page_checks._perf_problems(m, limits)}


def test_a_good_page_files_nothing():
    assert page_checks._perf_problems(good()) == []


@pytest.mark.parametrize("metric,at_low,over_low,at_medium,over_medium", [
    ("fcp", 1800, 1801, 3000, 3001),
    ("tbt", 200, 201, 600, 601),
    ("inp", 200, 201, 500, 501),
])
def test_each_timing_threshold_is_exclusive_on_both_sides(metric, at_low, over_low, at_medium, over_medium):
    assert found(good(**{metric: at_low})) == {}
    assert found(good(**{metric: over_low}))[metric][0] == "low"
    assert found(good(**{metric: at_medium}))[metric][0] == "low"
    assert found(good(**{metric: over_medium}))[metric][0] == "medium"


def test_the_title_stays_the_same_while_the_value_changes():
    first = page_checks._perf_problems(good(fcp=2000))[0]
    second = page_checks._perf_problems(good(fcp=2900))[0]
    assert first[1] == second[1] and first[3] != second[3]
    assert page_checks._perf_problems(good(fcp=2000))[0][1] != page_checks._perf_problems(good(fcp=4000))[0][1]


def test_a_measure_the_browser_did_not_give_is_ignored():
    empty = good(fcp=None, tbt=None, long_tasks=None, long_task_max=None, inp=None, js_heap_mb=None)
    assert page_checks._perf_problems(empty) == []
    old = {k: v for k, v in good().items() if k not in ("fcp", "tbt", "long_tasks", "long_task_max", "inp",
                                                          "js_heap_mb")}
    assert page_checks._perf_problems(old) == []  # a stored measure from before these existed


def test_a_long_task_is_filed_only_when_blocking_time_is_not():
    assert found(good(long_task_max=250)) == {}
    assert found(good(long_task_max=251, tbt=100))["long_task_max"][0] == "low"
    both = found(good(long_task_max=400, tbt=300))
    assert "tbt" in both and "long_task_max" not in both  # one cause, one issue
    assert "long_task_max" not in found(good(long_task_max=400, tbt=100), {"tbt": (50.0, "x")})


def test_a_large_heap_is_information_only():
    assert found(good(js_heap_mb=100)) == {}
    assert found(good(js_heap_mb=100.1))["js_heap_mb"][0] == "info"


def test_inp_is_a_timing_that_is_not_measured_again():
    assert "inp" in page_checks.TIMINGS and "inp" not in page_checks.REMEASURABLE
    assert {"fcp", "tbt"} <= set(page_checks.REMEASURABLE)


# --- budget logic, without a browser ------------------------------------------------------------------------------

BUDGETS = {"lcp_ms": 2500, "tbt_ms": None, "cls": 0.1, "js_kb": 400,
           "paths": {"/checkout*": {"lcp_ms": 3000, "tbt_ms": 100}, "/checkout/pay": {"cls": 0.5}}}


def test_limits_are_the_general_values_with_the_matching_patterns_over_them():
    assert budget_rules.limits_for(None, "/") == {} and budget_rules.limits_for({}, "/") == {}
    assert budget_rules.limits_for(BUDGETS, "/") == {
        "lcp": (2500.0, "leanqa.yml budgets"), "cls": (0.1, "leanqa.yml budgets"),
        "js_kb": (400.0, "leanqa.yml budgets")}
    checkout = budget_rules.limits_for(BUDGETS, "/checkout/step-2")
    assert checkout["lcp"] == (3000.0, 'leanqa.yml budgets.paths "/checkout*"')
    assert checkout["tbt"] == (100.0, 'leanqa.yml budgets.paths "/checkout*"')
    assert checkout["cls"] == (0.1, "leanqa.yml budgets")
    pay = budget_rules.limits_for(BUDGETS, "/checkout/pay")  # the later matching pattern wins
    assert pay["cls"] == (0.5, 'leanqa.yml budgets.paths "/checkout/pay"') and pay["lcp"][0] == 3000.0


def test_a_trailing_slash_does_not_hide_a_page_from_its_pattern():
    assert budget_rules.limits_for({"paths": {"/cart/": {"requests": 5}}}, "/cart")["requests"][0] == 5.0
    assert budget_rules.limits_for({"paths": {"/cart": {"requests": 5}}}, "/cart/")["requests"][0] == 5.0
    assert budget_rules.limits_for({"paths": {"/cart": {"requests": 5}}}, "/carton") == {}


def test_findings_name_the_value_the_budget_and_where_it_comes_from():
    limits = budget_rules.limits_for(BUDGETS, "/checkout")
    out = budget_rules.findings(good(lcp=3500, tbt=150, cls=0.05), limits)
    by_metric = {f[2]: f for f in out}
    assert set(by_metric) == {"lcp", "tbt"}
    severity, title, metric, measured, description = by_metric["lcp"]
    assert (severity, title, measured) == ("medium", "Over the LCP budget", "3500ms")
    assert "3000ms" in description and 'budgets.paths "/checkout*"' in description
    assert by_metric["tbt"][1] == "Over the TBT budget"


def test_a_value_at_its_budget_or_not_given_is_not_a_finding():
    limits = {"lcp": (2500.0, "s"), "inp": (200.0, "s"), "js_kb": (400.0, "s"), "cls": (0.1, "s")}
    assert budget_rules.findings(good(lcp=2500, inp=None, cls=0.1), limits) == []  # js_kb absent from the measures
    assert budget_rules.findings(good(lcp=0), limits) == []  # an LCP the browser did not give is 0
    assert budget_rules.findings(good(js_kb=400.5), limits)[0][1] == "Over the JavaScript size budget"


def test_each_metric_has_its_own_stable_title():
    titles = set(budget_rules.TITLES.values())
    assert len(titles) == len(budget_rules.TITLES) == len(budget_rules.METRICS)
    assert all(t.startswith("Over the ") and t.endswith(" budget") for t in titles)


def test_a_budget_replaces_the_built_in_threshold_for_its_metric_only():
    slow = good(lcp=5000, cls=0.3, transfer_kb=100)
    limits = {"lcp": (100000.0, "leanqa.yml budgets")}
    result = found(slow, limits)
    assert "lcp" not in result  # a budget that passes replaces the built-in finding
    assert result["cls"][1] == "Layout jumps while loading"  # other metrics keep theirs
    limits = {"lcp": (1000.0, "leanqa.yml budgets")}
    assert found(slow, limits)["lcp"] == ("medium", "Over the LCP budget")  # and one finding, not two
    assert [p[2] for p in page_checks._perf_problems(slow, limits)].count("lcp") == 1
