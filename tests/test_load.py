"""Load and stress tests: the engine against the wp_like fixture's /load/* endpoints, the safety rules, and an agent
starting, watching, changing and stopping a test through the MCP tools."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.load.engine import LoadTest
from leanqa.load.model import LoadSpec, Target
from leanqa.load.run import LoadRefused, check_allowed, private_host
from leanqa.mcp.server import build_mcp

FIXTURE = Path(__file__).parent / "fixtures" / "wp_like" / "server.py"


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("wp_like_load", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def tool(core: LeanQA, name: str, **args) -> str:
    result = await build_mcp(core, "http://panel").call_tool(name, args)
    return result.content[0].text


def engine(spec: LoadSpec, url: str) -> LoadTest:
    return LoadTest(spec, url, spec.plan(200, 1800), targets=spec.targets)


# --- the plan -----------------------------------------------------------------------------------------------------
def test_each_kind_has_a_plan_within_the_caps():
    for kind in ("smoke", "load", "stress", "spike", "soak"):
        stages = LoadSpec(kind=kind, users=50, duration_s=60).plan(20, 30)
        assert stages and max(s.users for s in stages) <= 20, (kind, stages)
        assert sum(s.duration_s for s in stages) <= 30 + 1e-6, (kind, stages)
    spike = LoadSpec(kind="spike", users=40, duration_s=30).plan(200, 1800)
    peak = max(s.users for s in spike)
    assert spike[0].users < peak and spike[-1].users < peak  # few, many, few again


def test_paths_are_short_for_get_targets():
    spec = LoadSpec.model_validate({"kind": "load", "paths": ["/", "/shop"]})
    assert [(t.method, t.path) for t in spec.targets] == [("GET", "/"), ("GET", "/shop")]


# --- safety -------------------------------------------------------------------------------------------------------
def test_only_this_machine_and_private_networks_without_consent():
    spec = LoadSpec(kind="load", targets=[Target(path="/")])
    assert private_host("127.0.0.1") and private_host("localhost") and private_host("10.1.2.3")
    check_allowed("http://127.0.0.1:8000", spec, [], confirmed=False, writes_ok=False)
    with pytest.raises(LoadRefused, match="not on this machine"):
        check_allowed("https://example.com", spec, [], confirmed=False, writes_ok=False)
    check_allowed("https://staging.example.com", spec, ["staging.example.com"], confirmed=False, writes_ok=False)
    check_allowed("https://example.com", spec, [], confirmed=True, writes_ok=False)


def test_writes_and_state_changing_links_are_refused():
    writes = LoadSpec(kind="load", targets=[Target(path="/orders", method="POST")])
    with pytest.raises(LoadRefused, match="change data"):
        check_allowed("http://127.0.0.1", writes, [], confirmed=False, writes_ok=False)
    check_allowed("http://127.0.0.1", writes, [], confirmed=False, writes_ok=True)
    logout = LoadSpec(kind="load", targets=[Target(path="/wp-login.php?action=logout")])
    with pytest.raises(LoadRefused, match="not a load target"):
        check_allowed("http://127.0.0.1", logout, [], confirmed=True, writes_ok=True)


# --- the engine ---------------------------------------------------------------------------------------------------
async def test_stress_finds_the_breaking_point(site):
    _module, url = site
    spec = LoadSpec(kind="stress", users=40, duration_s=10, think_ms=50, thresholds={"p95_ms": 150},
                    targets=[Target(path="/load/slow")])
    result = await engine(spec, url).run()
    assert result["broke"], result["stages"]
    assert result["broke"]["users"] < 40
    assert result["total"]["requests"] > 0


async def test_the_rate_limit_and_who_sent_it(site):
    _module, url = site
    spec = LoadSpec(kind="load", users=30, duration_s=4, think_ms=0, targets=[Target(path="/load/limited")])
    result = await engine(spec, url).run()
    limited = result["rate_limited"]
    assert limited is not None
    assert "cloudflare" in limited["headers"].get("server", "") and "cf-ray" in limited["headers"]
    assert result["total"]["statuses"].get("429", 0) > 0


async def test_a_burst_shows_lost_updates(site):
    module, url = site
    module.STATE["counter"] = 0
    spec = LoadSpec(kind="burst", users=10, rounds=1, targets=[Target(path="/load/counter", method="POST")])
    result = await engine(spec, url).run()
    round_one = result["burst"]["rounds"][0]
    assert round_one["sent"] == 10 and round_one["accepted"] == 10
    assert module.STATE["counter"] < 10  # every request said yes; the server kept fewer


async def test_controls_change_a_running_test(site):
    _module, url = site
    spec = LoadSpec(kind="load", users=4, duration_s=30, think_ms=100, targets=[Target(path="/load/fast")])
    test = engine(spec, url)
    task = asyncio.create_task(test.run())
    await asyncio.sleep(1.5)
    test.controls.apply(max_users=200, users=8)
    await asyncio.sleep(1.5)
    assert test.users() == 8
    test.cancelled.set()
    result = await asyncio.wait_for(task, 15)
    assert result["aborted"] == "stopped"
    assert result["changes"], result["changes"]


# --- through MCP: an agent starts, watches, changes and stops a test ---------------------------------------------
async def test_an_agent_controls_a_load_test_over_mcp(core, site):
    _module, url = site
    project = await core.create_project(base_url=url)
    answer = await tool(core, "start_load_test", project_id=project["id"], kind="load", users=5, duration_s=60,
                        paths=["/load/fast"], think_ms=100, wait_seconds=2)
    assert "Run " in answer, answer
    run_id = next(r["id"] for r in core.db.query("SELECT id FROM runs ORDER BY rowid DESC LIMIT 1", []))

    stats = await tool(core, "get_load_stats", run_id=run_id)
    assert "rps" in stats.lower() or "requests" in stats.lower(), stats

    changed = await tool(core, "adjust_load", run_id=run_id, users=8)
    assert "8" in changed, changed
    await asyncio.sleep(1.5)
    assert core.contexts[run_id].load_test.users() == 8

    await tool(core, "cancel_run", run_id=run_id)
    await core.wait_run(run_id, timeout=30)
    detail = core.run_detail(run_id)
    assert detail["summary"]["load"]["total"]["requests"] > 0
    assert detail["summary"]["load"]["changes"]


async def test_a_public_host_is_refused_over_mcp(core):
    project = await core.create_project(base_url="https://example.com")
    answer = await tool(core, "start_load_test", project_id=project["id"], kind="load", users=2, duration_s=5)
    assert answer.startswith("Not started") and "not on this machine" in answer, answer


async def test_the_panel_sees_the_timeline_and_its_changes_reach_the_agent(core, site):
    _module, url = site
    project = await core.create_project(base_url=url)
    run = await core.start_load_test(project["id"], {"kind": "load", "users": 4, "duration_s": 30, "think_ms": 100,
                                                     "targets": [{"path": "/load/fast"}]})
    for _ in range(100):
        stats = core.load_stats(run["id"])
        if len(stats.get("timeline") or []) >= 2:
            break
        await asyncio.sleep(0.1)
    assert stats["live"]["point"]["t"] < stats["live"]["elapsed_s"] + 1  # a full second, not the one still counting
    assert stats["plan"] and stats["timeline"]

    core.adjust_load(run["id"], by="user:panel", users=2)
    actions = core.contexts[run["id"]].user_actions
    assert [a["kind"] for a in actions] == ["load_adjusted"] and actions[0]["by"] == "user:panel"
    core.adjust_load(run["id"], users=3)  # the agent's own change is not reported back to it
    assert len(core.contexts[run["id"]].user_actions) == 1

    core.cancel_run(run["id"], by="agent")
    await core.wait_run(run["id"], timeout=30)
    assert core.load_stats(run["id"])["result"]["timeline"]
