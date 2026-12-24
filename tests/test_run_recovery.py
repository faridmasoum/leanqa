"""A run outlives the process that ran it: one server per data folder, ``interrupted`` runs, ``resume_run``."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from leanqa.core import LeanQA
from leanqa.mcp.server import run_report
from leanqa.scenarios.model import Scenario
from leanqa.serverlock import LOG_NAME, ServerLock, ServerRunning


def _listening() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock


def test_one_server_per_data_folder(tmp_path):
    serving = _listening()  # the first server still answers on its port: a second one is refused at once
    port = serving.getsockname()[1]
    first = ServerLock(tmp_path)
    first.acquire(port=port, host="127.0.0.1")
    started = time.monotonic()
    with pytest.raises(ServerRunning) as refused:
        ServerLock(tmp_path).acquire(port=7002, host="127.0.0.1")
    assert time.monotonic() - started < 3
    assert f"pid {os.getpid()}" in str(refused.value) and f"port {port}" in str(refused.value)
    serving.close()
    first.release()
    again = ServerLock(tmp_path)
    again.acquire(port=7002, host="127.0.0.1")  # free once the holder stopped
    again.release()
    log = (tmp_path / LOG_NAME).read_text()
    assert log.count("started:") == 2 and log.count("stopped:") == 2


def test_a_restart_waits_for_the_server_that_is_stopping(tmp_path):
    # It no longer serves its port, but still holds the lock for a moment while it shuts down. The port stays bound
    # (never listening) for the whole test: a closed one can be handed to another test's server, and the holder
    # would then look like a server that still answers.
    stopped = socket.socket()
    stopped.bind(("127.0.0.1", 0))
    port = stopped.getsockname()[1]
    first = ServerLock(tmp_path)
    first.acquire(port=port, host="127.0.0.1")
    threading.Timer(1.0, first.release).start()
    again = ServerLock(tmp_path)
    again.acquire(port=port, host="127.0.0.1")  # waits instead of "already running"
    again.release()
    with pytest.raises(ServerRunning):  # one that never lets go is still refused, after the wait
        held = ServerLock(tmp_path)
        held.acquire(port=port, host="127.0.0.1")
        try:
            ServerLock(tmp_path).acquire(port=port, host="127.0.0.1", wait_s=0.5)
        finally:
            held.release()


def _plan(*names: str) -> list[dict]:
    return [{"id": "", "source": "agent", "name": n,
             "yaml": Scenario.from_dict({"name": n, "steps": [{"goto": "/"}]}).to_yaml()} for n in names]


async def test_a_dead_process_run_is_interrupted_and_resumes(settings, db, demo_url):
    core = LeanQA(settings, db)
    project = await core.create_project(base_url=demo_url)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    dead = db.insert("runs", {"project_id": project["id"], "status": "running", "owner": "999999:gone",
                              "options": {"scenarios": ["One", "Two", "Three"]}, "plan": _plan("One", "Two", "Three"),
                              "started_at": time.time()})
    alive = db.insert("runs", {"project_id": project["id"], "status": "running", "owner": f"{os.getpid()}:other",
                               "options": {}, "plan": []})
    db.insert("results", {"run_id": dead["id"], "name": "One", "status": "passed", "steps": []})
    await core.shutdown()

    core = LeanQA(settings, db)  # a new process start: the sweep runs
    try:
        run = core.run(dead["id"])
        assert run["status"] == "interrupted" and "stopped during this run" in run["reason"]
        assert core.run(alive["id"])["status"] == "running"  # another live process's run is left alone
        assert [item["name"] for item in core.remaining(dead["id"])] == ["Two", "Three"]
        report = run_report(core, dead["id"], "http://panel")
        assert report.splitlines()[0].startswith(f"Run {dead['id']}: INTERRUPTED")
        assert "STATE: interrupted" in report and "ERROR" not in report and "STATE: done" not in report
        assert "1 of 3 scenarios finished" in report and "Left (2): “Two”, “Three”" in report

        assert core.resume_run(dead["id"], by="agent") is True
        await core.wait_run(dead["id"], timeout=120)
        detail = core.run_detail(dead["id"])
        assert detail["status"] == "passed", detail.get("reason")
        assert sorted(r["name"] for r in detail["results"]) == ["One", "Three", "Two"]
        assert detail["summary"]["scenarios"]["total"] == 3
        assert core.resume_run(dead["id"]) is False  # nothing is left
    finally:
        db.execute("UPDATE runs SET status = 'cancelled' WHERE id = ?", [alive["id"]])
        await core.shutdown()


async def test_a_browser_that_will_not_start_interrupts_the_run(settings, db, demo_url, monkeypatch):
    core = LeanQA(settings, db)
    try:
        project = await core.create_project(base_url=demo_url)
        calls = []

        async def broken_open(*args, **kwargs):
            calls.append(1)
            raise RuntimeError("BrowserType.launch_persistent_context: Target page, context or browser has been closed")

        monkeypatch.setattr(core.browser, "open", broken_open)
        started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: Home\nsteps:\n  - goto: /\n")])
        await core.wait_run(started["id"], timeout=60)
        run = core.run(started["id"])
        assert len(calls) == 2  # tried once more before giving up
        assert run["status"] == "interrupted" and "could not be started" in run["reason"]
        assert run["summary"]["status"] == "interrupted"
    finally:
        await core.shutdown()


async def test_server_shutdown_interrupts_instead_of_cancelling(settings, db, demo_url):
    core = LeanQA(settings, db)
    project = await core.create_project(base_url=demo_url)
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml("name: Slow\nsteps:\n  - goto: /\n  - wait: 20000\n")])
    events = core.hub.subscribe()
    while (await events.get())["type"] != "step":
        pass
    await core.shutdown()
    run = core.run(started["id"])
    assert run["status"] == "interrupted" and "server stopped" in run["reason"]
    assert [item["name"] for item in core.remaining(started["id"])] == ["Slow"]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_server(home: Path, port: int) -> subprocess.Popen:
    env = {**os.environ, "LEANQA_HOME": str(home), "LEANQA_HEADLESS": "1", "LEANQA_EXTENSION": "0",
           "LEANQA_AI_MODE": "off", "LEANQA_OPEN_BROWSER": "0", "LEANQA_NOTIFY": "0", "LEANQA_PAGE_DELAY_MS": "0"}
    return subprocess.Popen([sys.executable, "-m", "leanqa.cli", "up", "--port", str(port), "--no-open"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def _wait_up(base: str, proc: subprocess.Popen) -> None:
    deadline = time.time() + 30
    while time.time() < deadline:
        assert proc.poll() is None, proc.stdout.read() if proc.stdout else ""
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise AssertionError("the server did not start")


def test_killed_server_leaves_an_interrupted_run_that_resumes(tmp_path, demo_url):
    home, port = tmp_path / "home", _free_port()
    base = f"http://127.0.0.1:{port}"
    server = _start_server(home, port)
    try:
        _wait_up(base, server)
        second = _start_server(home, _free_port())  # same data folder, another port: refused
        out, _ = second.communicate(timeout=30)
        assert second.returncode == 1 and "already running for the data folder" in out, out

        project = httpx.post(f"{base}/api/projects", json={"base_url": demo_url, "settings": {"auto_audit": False}}).json()
        for name in ("A", "B", "C"):
            httpx.post(f"{base}/api/projects/{project['id']}/scenarios",
                       json={"yaml": f"name: {name}\nsteps:\n  - goto: /\n  - wait: 2500\n"}).raise_for_status()
        run = httpx.post(f"{base}/api/projects/{project['id']}/runs", json={"auto_approve": True}).json()
        deadline = time.time() + 120
        while time.time() < deadline:
            if httpx.get(f"{base}/api/runs/{run['id']}").json()["results"]:
                break
            time.sleep(0.3)
        server.send_signal(signal.SIGKILL)
        server.wait(timeout=10)

        server = _start_server(home, port)
        _wait_up(base, server)
        detail = httpx.get(f"{base}/api/runs/{run['id']}").json()
        assert detail["status"] == "interrupted", detail["status"]
        planned = detail["options"]["scenarios"]
        assert 1 <= len(detail["results"]) < len(planned)
        assert "killed or crashed" in (home / LOG_NAME).read_text()
        assert httpx.post(f"{base}/api/runs/{run['id']}/resume", json={}).json()["ok"] is True
        deadline = time.time() + 120
        while time.time() < deadline:
            detail = httpx.get(f"{base}/api/runs/{run['id']}").json()
            if detail["status"] in ("passed", "failed", "interrupted", "cancelled") and detail["status"] != "queued":
                if detail["status"] != "interrupted" or detail.get("finished_at"):
                    break
            time.sleep(0.5)
        assert detail["status"] in ("passed", "failed"), detail["status"]  # finished; the demo shop has bugs
        assert sorted(r["name"] for r in detail["results"]) == sorted(planned)
        assert {"A", "B", "C"} <= {r["name"] for r in detail["results"]}
    finally:
        server.send_signal(signal.SIGINT)
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()


def test_a_stop_that_hangs_is_ended_by_the_watchdog(tmp_path):
    from leanqa.serverlock import shutdown_watchdog

    shutdown_watchdog(tmp_path, 0.1)  # no lock held here (a test, an embedding program): nothing is armed
    time.sleep(0.3)
    hung = subprocess.Popen([sys.executable, "-c", (
        "import sys, time; from pathlib import Path; from leanqa.serverlock import ServerLock, shutdown_watchdog\n"
        "home = Path(sys.argv[1]); ServerLock(home).acquire(port=7003, host='127.0.0.1')\n"
        "shutdown_watchdog(home, 0.5)\n"
        "time.sleep(60)  # a shutdown step that never returns\n"), str(tmp_path)])
    assert hung.wait(timeout=20) == 0
    log = (tmp_path / LOG_NAME).read_text()
    assert "ended by the watchdog" in log, log
    again = ServerLock(tmp_path)
    again.acquire(port=7003, host="127.0.0.1", wait_s=0)  # the lock is free at once
    again.release()


def test_the_server_releases_its_lock_when_it_stops(tmp_path):
    from leanqa.serverlock import release_held

    lock = ServerLock(tmp_path)
    lock.acquire(port=7004, host="127.0.0.1")
    release_held()  # the end of the app's shutdown, before uvicorn re-raises the signal
    log = (tmp_path / LOG_NAME).read_text()
    assert "stopped: pid" in log, log
    lock.release()  # leanqa up's own release afterwards does nothing more
    assert (tmp_path / LOG_NAME).read_text().count("stopped: pid") == 1
