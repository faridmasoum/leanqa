"""The settings a single project can set for itself, with their meaning, type and allowed values.

One list, used by the panel (PATCH /api/projects/{id}), the MCP tools (get_settings, update_project_settings) and
each run: a run uses the project's value when it set one, else the global setting. Keys that change what LeanQA is
allowed to do to the app (``allow_destructive``) need the user's consent when an agent sets them.
"""

from __future__ import annotations

import json
from typing import Any

from .config import Settings

# key -> (type, default, what it does, allowed values or None). Default None: "the global setting".
PROJECT_KEYS: dict[str, tuple[type, Any, str, tuple[Any, ...] | None]] = {
    # --- overrides of global settings, per project
    "ai_mode": (str, None, "AI use: off (local checks only), minimal (only when unsure), full (adds a vision "
                "review of every page)", ("off", "minimal", "full")),
    "ai_budget_usd": (float, None, "hard cap on model spend per run, in USD", None),
    "agent_max_questions": (int, None, "requests LeanQA may send to the coding agent per run", None),
    "headless": (bool, None, "hide the test window", None),
    "show_bar": (bool, None, "show the 'LeanQA is testing' bar in the tested page", None),
    "lock_input": (bool, None, "keep the visible test window watch-only during a run, so a person's mouse and "
                   "keyboard cannot disturb it (pausing gives it back)", None),
    "step_timeout_ms": (int, None, "how long one step waits for an element", None),
    "nav_timeout_ms": (int, None, "how long opening a page may take", None),
    "field_wait_ms": (int, None, "how long one form field may wait for the requests it starts (a search that "
                      "suggests entries, a country that loads its states)", None),
    "real_input": (bool, None, "move the real mouse and scroll with the wheel like a person (off: instant clicks)",
                   None),
    "click_links": (bool, None, "open pages by clicking their link like a person (off: open every page by its "
                    "address)", None),
    "capture_network": (str, None, "log the requests a run's pages made: off, summary (totals in the run summary, "
                        "network.jsonl in the run folder) or full (adds network.har)", ("off", "summary", "full")),
    "capture_html": (str, None, "keep the page's markup as a file when a step fails (failures) and also where an "
                     "issue is found (issues); off: never", ("off", "failures", "issues")),
    "capture_console": (str, None, "console.jsonl in the run folder: errors (error messages and uncaught errors) "
                        "or all (also warnings, info and log messages)", ("errors", "all")),
    # --- project-only settings
    "audits": (list, None, "page checks to run by default: a11y, perf, layout, images, links, seo, security, i18n, "
               "visual, network, html (empty list: none; unset: all)", None),
    "auto_audit": (bool, True, "check every page a scenario opens", None),
    "explore_clicks": (bool, True, "click buttons, tabs, menus and dialogs of every page", None),
    "max_clicks": (int, 200, "most controls clicked per run", None),
    "allow_destructive": (bool, False, "also click what looks destructive (delete, pay, sign out). Needs the "
                          "user's consent", None),
    "seo_behind_signin": (bool, False, "also report search-engine findings (meta description, h1) on sign-in "
                          "pages and pages seen signed in", None),
    "mailbox_url": (str, None, "address of the project's test mailbox (a mail catcher) when it is not on this "
                    "machine; the scenario steps that read mail only contact it and this machine", None),
    "check_external_links": (bool, False, "also check links to other sites", None),
    "check_api": (bool, True, "check the app's own API calls (errors, leaks, answers without sign-in)", None),
    "visual_threshold": (float, 0.03, "share of pixels that may change before a visual difference is reported",
                         None),
    "pace": (str, None, "wait between pages: fast, normal, gentle (unset: the global page delay)",
             ("fast", "normal", "gentle")),
    "testid_attribute": (str, None, "the attribute the app writes its test ids in, e.g. data-test or data-cy "
                         "(unset: data-testid, then data-test, data-cy, data-qa, data-test-id)", None),
    "close_dialogs": (bool, True, "close cookie banners and similar dialogs that cover the page", None),
    "auto_signin": (bool, True, "sign in by itself when the start page asks", None),
    "signin_from_code": (bool, True, "look for test accounts in the project's code (seeders, fixtures)", None),
    "locale": (str, None, "browser language, e.g. fa-IR", None),
    "timezone": (str, None, "browser time zone, e.g. Asia/Tehran", None),
    "keep_app_running": (bool, False, "leave the app running after a run LeanQA started it for", None),
    "start_timeout_s": (int, None, "how long starting the app may take (unset: 120, or 600 for docker compose)",
                        None),
}
# Overrides of a global setting: applied to the run's Settings (see LeanQA._run_task).
GLOBAL_OVERRIDES = ("ai_mode", "ai_budget_usd", "agent_max_questions", "headless", "show_bar", "step_timeout_ms",
                    "nav_timeout_ms", "real_input", "click_links", "lock_input", "field_wait_ms", "capture_network",
                    "capture_html", "capture_console")
NEEDS_CONSENT = {"allow_destructive"}
AUDIT_NAMES = ("a11y", "perf", "layout", "images", "links", "seo", "security", "i18n", "visual", "network", "html")


class SettingError(ValueError):
    pass


def command_settings(overlay: dict[str, Any]) -> dict[str, str]:
    """The parts of a project file (leanqa.yml blocks) that let LeanQA run shell commands on this machine: what
    would run, or what is switched on, keyed by the file key. Each is read by a shell: commands.allow and
    commands.wp (engine/steps.py, engine/shared.py, engine/cookie_signin.py), app.manage / start / setup / teardown
    (core._start_managed), app.version_command (engine/build.py), signin.roles.*.cookie_command and via: wp-cli
    (engine/cookie_signin.py), shared.lock / acquire / release / snapshot / snapshot_command (engine/shared.py)."""
    from . import projectfile

    spec = projectfile.parse(overlay or {}, "settings: ")
    found: dict[str, str] = {}

    def note(key: str, value: Any) -> None:
        if value:
            found[key] = value if isinstance(value, str) else json.dumps(value)

    note("commands.allow", "true" if spec.commands.allow else "")
    note("commands.wp", spec.commands.wp if spec.commands.wp != "wp" else "")
    if spec.app is not None:
        note("app.manage", "true" if spec.app.manage else "")
        for field in ("start", "setup", "teardown", "version_command"):
            note(f"app.{field}", getattr(spec.app, field))
    for role, role_spec in spec.signin.roles.items():
        note(f"signin.roles.{role}.cookie_command", role_spec.cookie_command)
        note(f"signin.roles.{role}.via", role_spec.via if role_spec.via == "wp-cli" else "")
    # lock: local is a lock inside this server and runs nothing
    note("shared.lock", spec.shared.lock if spec.shared.lock in ("wp-option", "command") else "")
    note("shared.acquire", spec.shared.acquire)
    note("shared.release", spec.shared.release)
    note("shared.snapshot", "true" if spec.shared.snapshot else "")
    note("shared.snapshot_command", spec.shared.snapshot_command)
    return found


def new_command_settings(before: dict[str, Any], after: dict[str, Any]) -> dict[str, str]:
    """What ``after`` turns on or supplies that ``before`` did not have (same key, same value): the changes that
    need the user's consent. Turning something off, resetting it, or leaving it as it was needs none."""
    try:
        had = command_settings(before)
    except ValueError:  # a stored file that no longer validates: treat everything in the new one as new
        had = {}
    return {k: v for k, v in command_settings(after).items() if had.get(k) != v}


def clean(changes: dict[str, Any]) -> dict[str, Any]:
    """Validated values for the known keys. ``None`` removes a key (back to the default). Raises SettingError for
    an unknown key or a wrong value, naming what is allowed."""
    if not isinstance(changes, dict):
        raise SettingError("settings must be an object of key: value")
    out: dict[str, Any] = {}
    for key, value in changes.items():
        if key not in PROJECT_KEYS:
            raise SettingError(f"unknown project setting {key!r}; known: {', '.join(sorted(PROJECT_KEYS))}")
        kind, _default, _what, allowed = PROJECT_KEYS[key]
        if value is None or value == "":
            out[key] = None
            continue
        try:
            if kind is bool:
                if isinstance(value, str):
                    if value.lower() not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
                        raise ValueError
                    value = value.lower() in ("true", "1", "yes", "on")
                value = bool(value)
            elif kind is list:
                if isinstance(value, str):
                    value = [v.strip() for v in value.split(",") if v.strip()]
                value = [str(v) for v in value]
            else:
                value = kind(value)
        except (TypeError, ValueError):
            raise SettingError(f"{key} must be a {kind.__name__}") from None
        if allowed is not None and value not in allowed:
            raise SettingError(f"{key} must be one of {', '.join(map(str, allowed))}")
        if key == "audits":
            unknown = [v for v in value if v not in AUDIT_NAMES]
            if unknown:
                raise SettingError(f"unknown audits {unknown}; known: {', '.join(AUDIT_NAMES)}")
        if kind in (int, float) and value < 0:
            raise SettingError(f"{key} cannot be negative")
        out[key] = value
    return out


def apply_overrides(settings: Settings, project_settings: dict[str, Any]) -> Settings:
    """The run's settings: the global ones with the project's own values on top."""
    update = {k: project_settings[k] for k in GLOBAL_OVERRIDES if project_settings.get(k) is not None}
    return settings.model_copy(update=update) if update else settings


def effective(settings: Settings, project_settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Every project setting with the value a run would use and where it comes from (project, global, default)."""
    rows = []
    for key, (kind, default, what, allowed) in PROJECT_KEYS.items():
        own = project_settings.get(key)
        if own is not None:
            value, source = own, "project"
        elif key in GLOBAL_OVERRIDES:
            value, source = getattr(settings, key), "global"
        else:
            value, source = default, "default"
        rows.append({"key": key, "value": value, "source": source, "type": kind.__name__, "about": what,
                     "allowed": list(allowed) if allowed else None, "needs_consent": key in NEEDS_CONSENT})
    return rows
