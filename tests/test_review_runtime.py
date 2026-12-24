"""Runtime fixes from the review: private data folder, redacted notices, command groups, project deletion."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from leanqa import agents
from leanqa.config import Settings
from leanqa.db import Database
from leanqa.engine import build, cookie_signin, shared
from leanqa.engine.context import RunContext

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="Unix file modes")


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def make_settings(home: Path) -> Settings:
    return Settings(_env_file=None, home=home, headless=True, extension=False, ai_mode="off", text_model="",
                    vision_api_key="", text_api_key="", page_delay_ms=0, notify=False)


# --- B5: the data folder and the database are private to their owner -------------------------------------------------
@posix_only
def test_a_new_data_folder_is_0700_and_its_database_0600(tmp_path):
    settings = make_settings(tmp_path / "fresh")
    settings.ensure_dirs()
    database = Database(settings.db_path)
    database.insert("projects", {"name": "p", "path": "/x"})  # a write makes the -wal and -shm files
    try:
        assert mode_of(settings.home) == 0o700
        assert mode_of(settings.artifacts_dir) == 0o700
        assert mode_of(settings.profiles_dir) == 0o700
        assert mode_of(settings.db_path) == 0o600
        for suffix in ("-wal", "-shm"):
            side = Path(str(settings.db_path) + suffix)
            if side.exists():
                assert mode_of(side) == 0o600, side
    finally:
        database.close()


@posix_only
def test_a_wide_data_folder_and_database_are_tightened_when_opened(tmp_path):
    home = tmp_path / "old"
    home.mkdir()
    home.chmod(0o755)
    first = Database(home / "leanqa.db")
    first.insert("projects", {"name": "p", "path": "/x"})
    first.close()
    (home / "leanqa.db").chmod(0o644)

    settings = make_settings(home)
    settings.ensure_dirs()
    database = Database(settings.db_path)
    try:
        assert mode_of(home) == 0o700
        assert mode_of(settings.db_path) == 0o600
        for suffix in ("-wal", "-shm"):
            side = Path(str(settings.db_path) + suffix)
            if side.exists():
                assert mode_of(side) == 0o600, side
    finally:
        database.close()


@posix_only
def test_a_refused_mode_change_only_logs_a_warning(tmp_path, monkeypatch, caplog):
    def refuse(self, mode):
        raise PermissionError("not supported here")

    home = tmp_path / "volume"
    home.mkdir()
    home.chmod(0o755)
    monkeypatch.setattr(Path, "chmod", refuse)
    settings = make_settings(home)
    settings.ensure_dirs()  # must not raise
    assert "could not set" in caplog.text


# --- B10: notices and user actions are stored without secrets ---------------------------------------------------------
def make_ctx(settings, db):
    events: list[dict] = []
    ctx = RunContext(run_id="r1", project={"id": "p1", "base_url": "http://127.0.0.1"}, settings=settings, db=db,
                     emit=events.append, ask_permission=None)  # type: ignore[arg-type]
    return ctx, events


def secret_word() -> str:
    return "-".join(["maple7", "river", "lantern"])  # made up at runtime; no real key or token shape


def test_a_stored_notice_has_its_secret_masked(settings, db):
    ctx, _events = make_ctx(settings, db)
    secret = secret_word()
    ctx.add_secret(secret)
    ctx.notice("sign-in-failed", f"Signing in with {secret} failed", f"The form kept saying: wrong {secret}",
               url=f"http://127.0.0.1/login?pass={secret}")
    ctx.notice("sign-in-failed", "again", url=f"http://127.0.0.1/other?pass={secret}")
    kept = str(ctx.notices)
    assert secret not in kept
    assert "••••" in ctx.notices["sign-in-failed"]["title"]
    assert "••••" in ctx.notices["sign-in-failed"]["detail"]


def test_a_stored_user_action_has_its_secret_masked(settings, db):
    ctx, _events = make_ctx(settings, db)
    secret = secret_word()
    ctx.add_secret(secret)
    ctx.user_action("typed", "panel", f"typed {secret} into the form", f"the run used {secret}")
    assert secret not in str(ctx.user_actions)
    assert "••••" in ctx.user_actions[0]["detail"] and "••••" in ctx.user_actions[0]["effect"]


def test_text_without_a_secret_is_stored_as_it_was(settings, db):
    ctx, _events = make_ctx(settings, db)
    ctx.add_secret(secret_word())
    ctx.notice("plain", "A title", "A detail")
    ctx.user_action("pause", "panel", "a plain detail")
    assert ctx.notices["plain"]["detail"] == "A detail"
    assert ctx.user_actions[0]["detail"] == "a plain detail"


# --- B11: a timed-out command takes its children with it and is reaped ----------------------------------------------
LONG_CHILD = "sh -c 'sleep 30 & echo $! > {pidfile}; wait'"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def child_pid(pidfile: Path) -> int:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        text = pidfile.read_text().strip() if pidfile.exists() else ""
        if text:
            return int(text)
        time.sleep(0.05)
    raise AssertionError("the command never wrote its child's pid")


def assert_gone(pid: int) -> None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if not alive(pid):
            return
        time.sleep(0.05)
    os.kill(pid, 9)  # do not leave the sleeper behind when the assertion fails
    raise AssertionError(f"the child process {pid} is still running after the timeout")


@posix_only
async def test_run_command_stops_the_children_on_a_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(shared, "COMMAND_TIMEOUT_S", 1)
    pidfile = tmp_path / "pid"
    with pytest.raises(shared.SharedError, match="did not finish"):
        await shared.run_command(LONG_CHILD.format(pidfile=pidfile), str(tmp_path))
    assert_gone(child_pid(pidfile))


@posix_only
async def test_the_cookie_command_stops_the_children_on_a_timeout(settings, db, tmp_path, monkeypatch):
    monkeypatch.setattr(cookie_signin, "TIMEOUT_S", 1)
    pidfile = tmp_path / "pid"
    ctx, _events = make_ctx(settings, db)
    ctx.project = {"id": "p1", "path": str(tmp_path), "base_url": "http://127.0.0.1"}
    ctx.spec = SimpleNamespace(commands=SimpleNamespace(allow=True, wp="wp"))
    role = SimpleNamespace(cookie_command=LONG_CHILD.format(pidfile=pidfile), cookie_user="", via="")
    with pytest.raises(cookie_signin.CookieCommandFailed, match="did not finish"):
        await cookie_signin.mint(ctx, "support", role)
    assert_gone(child_pid(pidfile))


@posix_only
async def test_the_build_version_command_stops_the_children_on_a_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "COMMAND_TIMEOUT_S", 1)
    pidfile = tmp_path / "pid"
    assert await build._command(LONG_CHILD.format(pidfile=pidfile), str(tmp_path)) == ""
    assert_gone(child_pid(pidfile))


@posix_only
def test_an_agent_cli_call_times_out_as_a_failed_call(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    tool = tmp_path / "bin" / "claude"
    tool.parent.mkdir()
    tool.write_text(f"#!/bin/sh\nsleep 30 &\necho $! > {pidfile}\nwait\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(agents, "TOOL_TIMEOUT_S", 1)
    with pytest.raises(ValueError, match="did not finish in 1 seconds"):
        agents.install("claude-code", "user", tmp_path, tmp_path, "http://127.0.0.1:7878/mcp")
    assert_gone(child_pid(pidfile))


async def test_a_command_that_finishes_still_returns_its_output(tmp_path):
    assert (await shared.run_command("echo ready", str(tmp_path))).strip() == "ready"
    assert await build._command("echo v1.2", str(tmp_path)) == "v1.2"
    await asyncio.sleep(0)


# --- B12a: deleting a project deletes its AI usage -----------------------------------------------------------------
def test_deleting_a_project_deletes_its_ai_usage_and_keeps_another_projects(db):
    for pid in ("p1", "p2"):
        db.insert("projects", {"id": pid, "name": pid, "path": "/x"})
        db.insert("runs", {"id": f"run-{pid}", "project_id": pid, "status": "passed"})
    usage = {"tier": "text", "purpose": "plan", "model": "m", "tokens_in": 1, "tokens_out": 1, "cost_usd": 0.01,
             "cached": False, "ts": time.time()}
    db.insert("ai_usage", {**usage, "run_id": "run-p1", "project_id": "p1"})
    db.insert("ai_usage", {**usage, "run_id": "", "project_id": "p1"})
    db.insert("ai_usage", {**usage, "run_id": "run-p1", "project_id": ""})  # written without a project id
    db.insert("ai_usage", {**usage, "run_id": "run-p2", "project_id": "p2"})
    db.delete_project("p1")
    left = db.query("SELECT run_id, project_id FROM ai_usage")
    assert left == [{"run_id": "run-p2", "project_id": "p2"}]
