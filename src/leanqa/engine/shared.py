"""One shared site, many testers: a lock, and a record of the site's state before and after a run.

``shared:`` in leanqa.yml (SharedSpec):

- ``lock: local`` - runs of this LeanQA server against the same address take turns.
- ``lock: wp-option`` - also across machines: an option ``leanqa_lock`` in the site's own database, taken with
  wp-cli (``commands.wp``); a lock past its ``expires`` is stale and taken over; the holder refreshes it.
- ``lock: command`` - the same with your own ``acquire`` / ``release`` commands (exit 0 = got it / let go).
- ``snapshot: true`` - before the first scenario and after the last: the options named in ``options`` (globs) and,
  per table (every table, or ``tables``), the row count and the largest primary key. The report lists the options a
  run changed and the rows it added, also in third-party plugin tables that no browser request shows.
  ``snapshot_command`` prints the same JSON for sites without wp-cli.
- ``restore: options | rows`` - put changed options back; ``rows`` also deletes the rows added to the tables listed
  in ``tables``. Only after a run that held a site lock (wp-option or command) the whole time, so no other tester's
  rows are touched; ``leanqa restore RUN`` finishes it from the saved record.

Every command goes through the same permission as a scenario's ``command:`` step (``commands.allow``). PHP reaches
wp-cli on stdin (``eval-file -``), so ``commands.wp`` may be ``ssh host wp --path=...`` or ``docker exec -i ...``.
"""

from __future__ import annotations

import asyncio
import base64
import getpass
import json
import logging
import os
import re
import signal
import socket
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("leanqa.shared")

LOCK_OPTION = "leanqa_lock"
STATE_FILE = "site-state.json"
HEARTBEAT_S = 60
COMMAND_TIMEOUT_S = 120

Log = Callable[[str, str], None]


class SharedError(RuntimeError):
    """A shared-site command failed; the message says which and why."""


class LockTimeout(SharedError):
    """Another run kept the site lock for longer than shared.wait_s."""


def _b64(value: Any) -> str:
    return base64.b64encode(json.dumps(value).encode()).decode()


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9 ._@:/-]", "", text)[:120]


def holder_name(run_id: str) -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "someone"
    return _safe(f"{user}@{socket.gethostname()} run {run_id}")


def like_pattern(glob: str) -> str:
    """An option glob (chatomatic_*) as an SQL LIKE pattern."""
    return re.sub(r"([\\_%])", r"\\\1", glob).replace("*", "%")


# --- PHP run by wp-cli (eval-file -). No single quotes: the text passes through ssh / docker unchanged on stdin. ----
def lock_php(run_id: str, holder: str, ttl_s: int, release: bool = False) -> str:
    want = {"run": run_id, "holder": holder, "ttl": ttl_s}
    return f"""<?php
$want = json_decode(base64_decode("{_b64(want)}"), true);
$now = time();
$cur = json_decode((string) get_option("{LOCK_OPTION}", ""), true);
if ({'true' if release else 'false'}) {{
  if (is_array($cur) && $cur["run"] === $want["run"]) {{ delete_option("{LOCK_OPTION}"); }}
  echo json_encode(array("released" => true)); exit(0);
}}
$value = json_encode(array("run" => $want["run"], "holder" => $want["holder"], "started" => $now,
                           "expires" => $now + $want["ttl"]));
if (is_array($cur) && $cur["run"] === $want["run"]) {{
  update_option("{LOCK_OPTION}", $value, false); echo json_encode(array("ok" => true)); exit(0);
}}
if (is_array($cur) && intval($cur["expires"]) < $now) {{ delete_option("{LOCK_OPTION}"); }}
if (add_option("{LOCK_OPTION}", $value, "", "no")) {{ echo json_encode(array("ok" => true)); exit(0); }}
echo json_encode(array("held" => json_decode((string) get_option("{LOCK_OPTION}", ""), true)));
"""


def snapshot_php(options: list[str], tables: list[str]) -> str:
    likes = [like_pattern(g) for g in options]
    return f"""<?php
global $wpdb;
$likes = json_decode(base64_decode("{_b64(likes)}"), true);
$only = json_decode(base64_decode("{_b64(tables)}"), true);
$out = array("options" => array(), "tables" => array(), "prefix" => $wpdb->prefix);
foreach ($likes as $like) {{
  $rows = $wpdb->get_results($wpdb->prepare("SELECT option_name, option_value FROM {{$wpdb->options}} WHERE option_name LIKE %s", $like));
  foreach ($rows as $row) {{ if ($row->option_name !== "{LOCK_OPTION}") {{ $out["options"][$row->option_name] = $row->option_value; }} }}
}}
foreach ($wpdb->get_col("SHOW TABLES") as $table) {{
  $short = substr($table, strlen($wpdb->prefix));
  if ($only && !in_array($table, $only, true) && !in_array($short, $only, true)) {{ continue; }}
  $pk = array();
  foreach ($wpdb->get_results("SHOW KEYS FROM `$table`") as $key) {{ if ($key->Key_name === "PRIMARY") {{ $pk[] = $key->Column_name; }} }}
  $entry = array("rows" => intval($wpdb->get_var("SELECT COUNT(*) FROM `$table`")));
  if (count($pk) === 1) {{ $entry["key"] = $pk[0]; $entry["max_id"] = $wpdb->get_var("SELECT MAX(`{{$pk[0]}}`) FROM `$table`"); }}
  $out["tables"][$table] = $entry;
}}
echo json_encode($out);
"""


def restore_php(options: dict[str, str | None], rows: dict[str, tuple[str, int]]) -> str:
    """Put options back (None: delete it) and delete rows above a table's recorded largest key."""
    return f"""<?php
global $wpdb;
$options = json_decode(base64_decode("{_b64(options)}"), true);
$rows = json_decode(base64_decode("{_b64(rows)}"), true);
$done = array("options" => 0, "rows" => array());
foreach ($options as $name => $value) {{
  if ($value === null) {{ $wpdb->delete($wpdb->options, array("option_name" => $name)); }}
  elseif ($wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM {{$wpdb->options}} WHERE option_name = %s", $name))) {{
    $wpdb->update($wpdb->options, array("option_value" => $value), array("option_name" => $name));
  }} else {{ $wpdb->insert($wpdb->options, array("option_name" => $name, "option_value" => $value, "autoload" => "no")); }}
  $done["options"]++;
}}
foreach ($rows as $table => $spec) {{
  $done["rows"][$table] = intval($wpdb->query($wpdb->prepare("DELETE FROM `$table` WHERE `{{$spec[0]}}` > %d", $spec[1])));
}}
wp_cache_flush();
echo json_encode($done);
"""


# --- running commands -----------------------------------------------------------------------------------------------
async def stop_process(process: asyncio.subprocess.Process, why: str) -> None:
    """Kill a command started with start_new_session and everything it started, then reap it.

    Killing only the shell leaves its children running (and holding the output pipes), so the whole group goes.
    Windows has no process groups here: the process itself is killed, as engine/steps.py does."""
    if hasattr(os, "killpg"):
        logger.warning("%s: killing the process group of pid %s and waiting for it", why, process.pid)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    else:
        logger.warning("%s: killing pid %s (no process groups on this system) and waiting for it", why, process.pid)
        try:
            process.kill()
        except (ProcessLookupError, OSError):
            pass
    try:
        await asyncio.wait_for(process.wait(), 5)
    except TimeoutError:
        logger.warning("pid %s did not exit within 5s of the kill", process.pid)


async def run_command(command: str, cwd: str | None, stdin: str | None = None,
                      env: dict[str, str] | None = None) -> str:
    """Run a shell command; its stdout, or SharedError with the last line of stderr."""
    process = await asyncio.create_subprocess_shell(
        command, cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True, env={**os.environ, "NO_COLOR": "1", **(env or {})})
    try:
        out, err = await asyncio.wait_for(process.communicate((stdin or "").encode()), COMMAND_TIMEOUT_S)
    except TimeoutError:
        await stop_process(process, f"`{command}` ran past {COMMAND_TIMEOUT_S}s")
        raise SharedError(f"`{command}` did not finish in {COMMAND_TIMEOUT_S}s") from None
    if process.returncode:
        last = (err.decode("utf-8", "ignore").strip().splitlines() or ["no message"])[-1]
        raise SharedError(f"`{command}` exited with {process.returncode}: {last[:200]}")
    return out.decode("utf-8", "ignore")


def _json_tail(text: str) -> Any:
    start = text.find("{")
    if start < 0:
        raise SharedError(f"no JSON in the answer: {text.strip()[:160]!r}")
    try:
        return json.loads(text[start:])
    except ValueError as exc:
        raise SharedError(f"the answer is not JSON ({exc}): {text.strip()[:160]!r}") from None


class Site:
    """The shared-site commands of one project (its SharedSpec, commands.wp, its folder)."""

    def __init__(self, spec: Any, wp: str, cwd: str | None, base_url: str = ""):
        self.spec = spec
        self.wp = wp
        self.cwd = cwd if cwd and Path(cwd).is_dir() else None
        self.env = {"LEANQA_BASE_URL": base_url}

    async def wp_php(self, php: str) -> Any:
        return _json_tail(await run_command(f"{self.wp} eval-file -", self.cwd, php, self.env))

    def commands(self) -> list[str]:
        """The commands this spec runs, for one permission question."""
        wanted = []
        if self.spec.lock == "wp-option" or (self.spec.snapshot and not self.spec.snapshot_command):
            wanted.append(f"{self.wp} eval-file -")
        if self.spec.lock == "command":
            wanted += [self.spec.acquire, self.spec.release]
        if self.spec.snapshot and self.spec.snapshot_command:
            wanted.append(self.spec.snapshot_command)
        return [c for c in wanted if c]

    # --- lock ------------------------------------------------------------------------------------------------------
    async def try_lock(self, run_id: str, holder: str) -> dict[str, Any] | None:
        """None when this run holds the lock now, else what is known of the holder."""
        if self.spec.lock == "wp-option":
            answer = await self.wp_php(lock_php(run_id, holder, self.spec.ttl_s))
            return None if answer.get("ok") else (answer.get("held") or {"holder": "unknown"})
        try:
            await run_command(self.spec.acquire, self.cwd, env={**self.env, "LEANQA_RUN_ID": run_id,
                                                                 "LEANQA_HOLDER": holder})
        except SharedError as exc:
            return {"holder": str(exc)}
        return None

    async def unlock(self, run_id: str, holder: str) -> None:
        if self.spec.lock == "wp-option":
            await self.wp_php(lock_php(run_id, holder, self.spec.ttl_s, release=True))
        elif self.spec.lock == "command":
            await run_command(self.spec.release, self.cwd, env={**self.env, "LEANQA_RUN_ID": run_id,
                                                                 "LEANQA_HOLDER": holder})

    async def acquire(self, run_id: str, holder: str, log: Log,
                      sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> float:
        """Wait for the site lock (up to wait_s). Returns the seconds waited; LockTimeout when it never came."""
        began = time.monotonic()
        said = ""
        while True:
            held = await self.try_lock(run_id, holder)
            if held is None:
                waited = time.monotonic() - began
                log(f"shared site: lock taken ({self.spec.lock})" + (f" after waiting {waited:.0f}s" if waited >= 1
                                                                    else ""), "info")
                return waited
            who = str(held.get("holder") or "another run")
            if who != said:
                log(f"shared site: locked by {who}; waiting (up to {self.spec.wait_s}s)", "info")
                said = who
            if time.monotonic() - began >= self.spec.wait_s:
                raise LockTimeout(f"the shared site stayed locked by {who} for {self.spec.wait_s}s (shared.wait_s)")
            await sleep(min(self.spec.poll_s, max(0.1, self.spec.wait_s - (time.monotonic() - began))))

    # --- state -----------------------------------------------------------------------------------------------------
    async def snapshot(self) -> dict[str, Any]:
        if self.spec.snapshot_command:
            data = _json_tail(await run_command(self.spec.snapshot_command, self.cwd, env=self.env))
        else:
            data = await self.wp_php(snapshot_php(self.spec.options, self.spec.tables))
        return {"options": dict(data.get("options") or {}), "tables": dict(data.get("tables") or {}),
                "prefix": str(data.get("prefix") or ""), "at": time.time()}

    async def restore(self, before: dict[str, Any], after: dict[str, Any], log: Log) -> dict[str, Any]:
        """Put the site back as ``restore`` says. Returns what was done."""
        change = diff(before, after)
        options = {name: before["options"].get(name) for name in change["options"]}
        rows: dict[str, tuple[str, int]] = {}
        if self.spec.restore == "rows":
            listed = set(self.spec.tables)
            for table, added in change["rows"].items():
                short = table.removeprefix(str(before.get("prefix") or ""))
                key, top = added.get("key"), added.get("from_id")
                if (table in listed or short in listed) and key and top is not None:
                    rows[table] = (key, int(top))
        if not options and not rows:
            log("shared site: nothing to restore", "info")
            return {"options": 0, "rows": {}}
        log("shared site: restoring " + ", ".join(
            ([f"{len(options)} option(s): {', '.join(sorted(options))}"] if options else [])
            + [f"deleting rows of {t} with {k} > {n}" for t, (k, n) in rows.items()]), "info")
        if self.spec.snapshot_command:
            raise SharedError("restore needs wp-cli (commands.wp); a snapshot_command site is only reported")
        return await self.wp_php(restore_php(options, rows))


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Options a run changed (name -> {before, after}) and rows it added per table (count, id range)."""
    options = {}
    for name in sorted(set(before.get("options", {})) | set(after.get("options", {}))):
        old, new = before["options"].get(name), after.get("options", {}).get(name)
        if old != new:
            options[name] = {"before": old, "after": new}
    rows = {}
    for table, now in (after.get("tables") or {}).items():
        was = (before.get("tables") or {}).get(table) or {"rows": 0}
        added = int(now.get("rows") or 0) - int(was.get("rows") or 0)
        old_top, new_top = _as_int(was.get("max_id")), _as_int(now.get("max_id"))
        if added or (old_top is not None and new_top is not None and new_top > old_top):
            item: dict[str, Any] = {"added": added}
            if now.get("key"):
                item["key"] = now["key"]
            if new_top is not None and (old_top is None or new_top > old_top):
                item["from_id"] = old_top if old_top is not None else 0
                item["to_id"] = new_top
            rows[table] = item
    new_tables = sorted(set(after.get("tables") or {}) - set(before.get("tables") or {}))
    return {"options": options, "rows": rows, "new_tables": new_tables}


def describe(change: dict[str, Any]) -> str:
    """One line for the report: what the run changed on the site."""
    parts = []
    if change["options"]:
        parts.append(f"{len(change['options'])} option(s) changed: {', '.join(list(change['options'])[:6])}"
                     + (" …" if len(change["options"]) > 6 else ""))
    for table, item in list(change["rows"].items())[:8]:
        span = f" (ids {item['from_id'] + 1}-{item['to_id']})" if item.get("to_id") is not None \
            and item.get("from_id") is not None and item["to_id"] > item["from_id"] else ""
        parts.append(f"{table}: {item['added']:+d} row(s){span}")
    if change.get("new_tables"):
        parts.append(f"new tables: {', '.join(change['new_tables'][:4])}")
    return "; ".join(parts) or "no change"


def save_state(folder: Path, record: dict[str, Any]) -> Path:
    path = folder / STATE_FILE
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1))
    return path


# --- around a run ----------------------------------------------------------------------------------------------------
LOCAL_HOLDERS: dict[str, str] = {}  # origin -> run id holding this server's lock for it


async def around_run(ctx: Any, locks: dict[str, asyncio.Lock], body: Callable[[], Awaitable[dict[str, Any]]],
                     origin: str) -> dict[str, Any]:
    """Run ``body`` (the run itself) inside the shared-site rules of ctx.spec.shared; returns its summary with
    ``site_state`` added when a snapshot was taken."""
    spec = ctx.spec.shared if ctx.spec is not None else None
    if spec is None or (spec.lock == "off" and not spec.snapshot):
        return await body()
    site = Site(spec, ctx.spec.commands.wp, ctx.project.get("path"), ctx.base_url)
    allowed = True
    if site.commands():
        allowed = ctx.spec.commands.allow
        if allowed is None:
            allowed = await ctx.ask_permission(
                "scenario_command", "Run " + ", ".join(f"`{c}`" for c in site.commands())
                + " for the shared site (leanqa.yml shared: lock and state record)")
        if not allowed:
            ctx.log("shared site: its commands are not allowed (commands: {allow: true}); no site lock and no state "
                    "record this run", "warning")
            ctx.notice("shared-not-allowed", "The shared-site lock and state record did not run",
                       "leanqa.yml declares `shared:`, but its commands were not allowed. Allow them with "
                       "commands: {allow: true}, or approve_side_effects=true.", level="info")
    holder = holder_name(ctx.run_id)
    local = locks.setdefault(origin, asyncio.Lock()) if spec.lock != "off" else None
    site_locked = False
    heartbeat: asyncio.Task[None] | None = None
    before: dict[str, Any] | None = None
    log = ctx.log
    try:
        if local is not None:
            if not local.locked():
                # Free: taken here and now. acquire() on a free lock does not give way to other runs, while
                # wait_for() may (Python 3.11 runs it in a task of its own): a run starting in that gap saw the
                # lock free, said nothing, and then waited behind this one without a word in its log.
                await local.acquire()
                LOCAL_HOLDERS[origin] = ctx.run_id
                log(f"shared site: this run has {origin} to itself among the runs of this server", "info")
            else:
                log(f"shared site: run {LOCAL_HOLDERS.get(origin, '?')} of this server is testing {origin}; "
                    "waiting for it", "info")
                try:
                    await asyncio.wait_for(local.acquire(), spec.wait_s or None)
                except TimeoutError:
                    raise LockTimeout(f"run {LOCAL_HOLDERS.get(origin, '?')} kept {origin} for {spec.wait_s}s "
                                      "(shared.wait_s)") from None
                LOCAL_HOLDERS[origin] = ctx.run_id
        if allowed and spec.lock in ("wp-option", "command"):
            await site.acquire(ctx.run_id, holder, log)
            site_locked = True
            if spec.lock == "wp-option":
                heartbeat = asyncio.create_task(_heartbeat(site, ctx.run_id, holder, log))
        if allowed and spec.snapshot:
            try:
                before = await site.snapshot()
                log(f"shared site: state recorded before the run ({len(before['options'])} option(s), "
                    f"{len(before['tables'])} table(s))", "info")
            except SharedError as exc:
                log(f"shared site: no state record ({exc}); the run goes on without it", "warning")
        summary = await body()
        if before is not None:
            summary["site_state"] = await _after(ctx, site, spec, before, site_locked)
        return summary
    except LockTimeout as exc:
        return _not_started(ctx, str(exc))
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
        if site_locked:
            try:
                await site.unlock(ctx.run_id, holder)
                log("shared site: lock released", "info")
            except SharedError as exc:
                log(f"shared site: the lock could not be released ({exc}); it goes stale after "
                    f"{spec.ttl_s}s", "warning")
        if local is not None and local.locked() and LOCAL_HOLDERS.get(origin) == ctx.run_id:
            LOCAL_HOLDERS.pop(origin, None)
            local.release()


async def _heartbeat(site: Site, run_id: str, holder: str, log: Log) -> None:
    while True:
        await asyncio.sleep(min(HEARTBEAT_S, site.spec.ttl_s / 3))
        try:
            await site.try_lock(run_id, holder)
        except SharedError as exc:
            log(f"shared site: the lock could not be refreshed ({exc})", "warning")


async def _after(ctx: Any, site: Site, spec: Any, before: dict[str, Any], site_locked: bool) -> dict[str, Any]:
    try:
        after = await site.snapshot()
    except SharedError as exc:
        ctx.log(f"shared site: no state record after the run ({exc})", "warning")
        return {"error": str(exc)}
    change = diff(before, after)
    line = describe(change)
    ctx.log(f"shared site: this run changed {line}", "info")
    record: dict[str, Any] = {"change": change, "summary": line, "restore": spec.restore}
    save_state(ctx.run_dir, {"before": before, "after": after, "change": change, "run_id": ctx.run_id})
    if spec.restore == "report":
        return record
    if not site_locked:
        record["restored"] = "skipped: no site lock was held (shared.lock wp-option or command), so another " \
                             "tester's changes could be undone"
        ctx.log(f"shared site: restore {record['restored']}", "warning")
        return record
    try:
        record["restored"] = await site.restore(before, after, ctx.log)
    except SharedError as exc:
        record["restored"] = f"failed: {exc}"
        ctx.log(f"shared site: restore failed ({exc}); `leanqa restore {ctx.run_id}` tries again", "warning")
    return record


def _not_started(ctx: Any, reason: str) -> dict[str, Any]:
    from .runner import summarize

    ctx.log(f"shared site: {reason}; the run did not start", "warning")
    ctx.notice("shared-locked", "Another tester is using the shared site",
               f"{reason}. Nothing was tested; this is not a defect of the app. Run again later, or raise "
               "shared.wait_s.")
    summary = summarize(ctx, [], time.time(), False)
    summary["status"] = "incomplete"
    summary["not_started"] = reason
    if isinstance(summary.get("verdicts"), dict):
        summary["verdicts"]["scenarios"] = "incomplete"
    return summary
