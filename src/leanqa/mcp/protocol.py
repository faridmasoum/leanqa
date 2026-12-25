"""The agent protocol: how a coding agent and LeanQA work together, defined once.

LeanQA does the testing itself, in Python. The agent is only the last rung: when LeanQA cannot find something on its
own (a test account, a code in the database, where the app runs), it parks the run and sends the agent a typed
request. The agent answers with ``answer_request`` and the run continues. Between requests the agent waits with
``wait_run``, which holds the call open until something changes, so waiting costs no tokens.

Every report an agent reads carries three fixed lines it can rely on::

    STATE: running | needs_agent | needs_user | paused | interrupted | done
    PROGRESS: 42% (scenario 3/7 "Checkout", step 5/12), 2 issues so far, about 80s left
    NEXT: what to call now
"""

from __future__ import annotations

from typing import Any

PROTOCOL_VERSION = "1"

# What an agent can declare it is able to do for LeanQA (in `connect`). LeanQA only sends a request whose
# capability was declared; everything else falls back to what LeanQA can do alone.
CAPABILITIES = {
    "read_code": "read the project's source, config and seeders",
    "db_query": "run read-only queries on the app's development database",
    "run_command": "run a shell command in the project and return its output",
    "seed": "run the project's seeders or create test data",
    "view_images": "look at a screenshot file and answer a question about it",
}

# kind -> (capability it needs or None, what the agent should answer)
REQUEST_KINDS: dict[str, tuple[str | None, str]] = {
    "question": (None, "plain text, short"),
    "plan": (None, "scenarios in the LeanQA YAML format (get_scenario_format)"),
    "project_info": ("read_code", 'JSON {"base_url": "...", "start_command": "..."}'),
    "test_account": ("read_code", 'JSON {"identifier": "...", "password": "..."}'),
    "db_query": ("db_query", "the result as plain text: one value, or a few short lines"),
    "seed": ("seed", "plain text: what was created"),
    "command": ("run_command", "the command's output (the last lines are enough)"),
    "look": ("view_images", "look at the screenshot file named in the request; answer in the format it asks"),
}
# Some kinds can be served by more than one capability.
ALTERNATIVES = {"test_account": ("read_code", "db_query", "seed")}
SIDE_EFFECTS = ("seed", "command")  # these change the app's data: the user's consent is asked first

STATES = ("running", "needs_agent", "needs_user", "paused", "interrupted", "done")
# How a run ended, the one word used in every report and export.
OUTCOMES = ("passed", "failed", "incomplete", "interrupted", "cancelled")
WAITING_FOR_USER = ("waiting_permission", "waiting_signin")
WAITING = ("waiting_agent", *WAITING_FOR_USER)


def clean_capabilities(raw: Any) -> list[str]:
    """Known capability names from whatever the agent sent (a list, or a comma separated string)."""
    if isinstance(raw, str):
        raw = raw.replace(";", ",").split(",")
    names = [str(item).strip().lower() for item in raw or []]
    return [name for name in CAPABILITIES if name in names]


def allowed(kind: str, capabilities: list[str]) -> bool:
    """May LeanQA send a request of this kind to an agent with these capabilities?"""
    if kind not in REQUEST_KINDS:
        return False
    needed = ALTERNATIVES.get(kind) or ((REQUEST_KINDS[kind][0],) if REQUEST_KINDS[kind][0] else ())
    return not needed or any(cap in capabilities for cap in needed)


def state_of(status: str) -> str:
    if status == "waiting_agent":
        return "needs_agent"
    if status in WAITING_FOR_USER:
        return "needs_user"
    if status == "paused":
        return "paused"
    if status in ("queued", "starting", "running"):
        return "running"
    if status in ("interrupted", "error"):
        return "interrupted"
    return "done"


WHO = {"agent": "you (the coding agent)", "user:bar": "a person, with the test bar in the page",
       "user:panel": "a person, in the LeanQA panel", "user:window_closed": "a person, who closed the test window",
       "user:browser": "a person, in the test browser", "user": "a person"}

# What a person did to a run (RunContext.user_action), as the agent is told.
ACTIONS = {
    "paused": "paused the run", "resumed": "resumed the run", "cancelled": "stopped (cancelled) the run",
    "closed_window": "closed the test window", "hid_bar": "hid the test bar", "load_adjusted": "changed the load test",
    "allowed": "allowed a request", "denied": "refused a request", "answered_request": "answered a request for you",
    "gave_signin": "gave sign-in details", "skipped_signin": "chose to continue without signing in",
    "changed_settings": "changed LeanQA's settings", "changed_project_settings": "changed the project's settings",
}


def action_text(kind: str) -> str:
    return ACTIONS.get(kind, kind.replace("_", " "))


def who(by: str) -> str:
    return WHO.get(by or "", by or "someone")


def where_line(progress: dict[str, Any]) -> str:
    """'42%, scenario 2/5 “Checkout”, step 3/8': how far a run had got."""
    parts = [f"{progress.get('percent', 0)}%"]
    if progress.get("scenario_total"):
        parts.append(f"scenario {progress.get('scenario_index', 0)}/{progress['scenario_total']}"
                     + (f" “{str(progress.get('scenario') or '')[:40]}”" if progress.get("scenario") else ""))
    if progress.get("step_total"):
        parts.append(f"step {progress.get('step_index', 0)}/{progress['step_total']}")
    return ", ".join(parts)


def suggest_wait(eta_s: float | None, limit: int) -> int:
    """How long the next wait_run should hold: long enough to finish, never longer than the server allows."""
    if eta_s is None:
        return min(60, limit)
    return int(max(15, min(eta_s + 10, limit)))


def progress_line(progress: dict[str, Any], issues: int) -> str:
    parts = [f"{progress['percent']}%"]
    where = []
    if progress.get("scenario_total"):
        where.append(f"scenario {progress['scenario_index']}/{progress['scenario_total']}"
                     + (f" “{progress['scenario'][:40]}”" if progress.get("scenario") else ""))
    if progress.get("step_total"):
        where.append(f"step {progress['step_index']}/{progress['step_total']}")
    if progress.get("phase") and progress["phase"] != "scenarios":
        where.append(progress["phase"])
    if where:
        parts[0] += f" ({', '.join(where)})"
    parts.append(f"{issues} issues so far")
    if progress.get("eta_s") is not None:
        parts.append(f"about {_duration(progress['eta_s'])} left")
    waited = progress.get("waited_s") or 0
    if waited > 0 or progress.get("waiting_for"):
        # Waiting for an answer is not testing: tell the two apart so a long wait does not read as a slow run.
        parts.append(f"{_duration(progress.get('elapsed_s') or 0)} testing, {_duration(waited)} waiting"
                     + (f" (waiting for {progress['waiting_for']})" if progress.get("waiting_for") else ""))
    else:
        parts.append(f"{_duration(progress.get('elapsed_s') or 0)} elapsed")
    return "PROGRESS: " + ", ".join(parts)


def request_lines(row: dict[str, Any]) -> list[str]:
    """How one pending request is shown to the agent."""
    kind = row.get("kind") or "question"
    answer_format = REQUEST_KINDS.get(kind, REQUEST_KINDS["question"])[1]
    lines = [f"REQUEST #{row['id']} [{kind}] answer with answer_request('{row['id']}', answer=...) as {answer_format}; "
             f"answer_request('{row['id']}', decline=true) if you cannot:", row["question"]]
    payload = row.get("payload") or {}
    hints = {k: v for k, v in payload.items() if k not in ("step",) and v not in (None, "", [], {})} \
        if isinstance(payload, dict) else {}
    if hints:
        lines.append("Context: " + "; ".join(f"{k}: {str(v)[:200]}" for k, v in hints.items()))
    return lines


def duration(seconds: float) -> str:
    """The one way LeanQA writes a length of time: 45s, 4m05s, 1h20m."""
    return _duration(seconds)


def _duration(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 90:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes}m{rest:02d}s" if minutes < 60 else f"{minutes // 60}h{minutes % 60:02d}m"
