"""Per-run state shared by the runner, the checks and the crawler."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import weakref
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urljoin, urlsplit, urlunsplit

from ..config import Settings
from ..db import Database, new_id
from . import inputlock, js
from .progress import Progress

if TYPE_CHECKING:
    from playwright.async_api import Page

    from ..ai.router import AiRouter

SEVERITIES = ("critical", "high", "medium", "low", "info")
PACES = {"fast": 0, "normal": 500, "gentle": 2000}  # milliseconds between pages and form submissions
CALM_PAGES = 5
Emit = Callable[[dict[str, Any]], None]
PermissionAsker = Callable[[str, str], Awaitable[bool]]
# (url, fields, note) -> the values typed by the user, or None when they chose to continue without signing in
CredentialsAsker = Callable[[str, list[dict[str, Any]], str], Awaitable[dict[str, str] | None]]
# (kind, question, payload, expects, key, validate) -> the agent's answer, or None (no agent, declined, timed out).
# See leanqa.mcp.protocol for the kinds; core.LeanQA.request_agent decides whether the agent is asked at all.
AgentRequester = Callable[..., Awaitable[str | None]]
PROGRESS_EVERY_S = 1.0
SNAPSHOT_MAX_BYTES = 400_000  # one saved page; beyond it the file is cut (a page that size is rarely what a fix needs)
SNAPSHOT_MAX_FILES = 40  # saved pages per run
SNAPSHOT_BULK = 2000  # an inline script or data: address longer than this is left out of a snapshot
# Issue kinds for which the page's markup helps whoever fixes them; the others are about the server, the network or
# the run itself, and a copy of the page says nothing about them.
HTML_KINDS = frozenset({"a11y", "layout", "form", "interaction", "seo", "i18n", "link", "image", "assertion", "state",
                        "overlay", "locator", "html"})
# Where an issue keeps the path of its page snapshot. Not "html": a11y and layout issues already keep the markup of
# the elements they are about there (a list of snippets) and the reports and get_run read it as such.
ISSUE_HTML_KEY = "html_file"
CONSOLE_MAX_LINES = 5000  # records in a run's console.jsonl, then one line saying how many were dropped
CONSOLE_TEXT_MAX = 2000
CONSOLE_SKIPPED = frozenset({"clear", "startGroup", "startGroupCollapsed", "endGroup", "profile", "profileEnd"})


class RunCancelled(Exception):
    """Raised inside the runner when the user cancels a run."""


def route_key(url: str) -> str:
    """How a page is named in coverage: its path, plus the screen-choosing parameters (``/wp-admin/admin.php?page=x``)
    for apps routed by query."""
    parts = urlsplit(url)
    path = parts.path or ("/" if parts.netloc else url) or "/"
    kept = [p for p in parts.query.split("&") if p and p.partition("=")[0] in ROUTING_KEYS and p.partition("=")[2]
            and not p.partition("=")[2].isdigit()]
    return path + ("?" + "&".join(sorted(kept)) if kept and path.endswith(".php") else "")


def url_key(url: str) -> str:
    """Normalise a URL for de-duplication: no fragment, no trailing slash, sorted query."""
    parts = urlsplit(url)
    query = "&".join(sorted(p for p in parts.query.split("&") if p))
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme, parts.netloc.lower(), path, query, ""))


# Query parameters that choose the screen rather than the data (``admin.php?page=my-plugin``): their value is part of
# what kind of page it is, so two WordPress admin screens are not counted as the same page.
ROUTING_KEYS = {"page", "tab", "post_type", "taxonomy", "screen", "section", "view", "route"}


def url_pattern(url: str) -> str:
    """Collapse ids so /product/1 and /product/2 count as the same kind of page."""
    parts = urlsplit(url)
    path = re.sub(r"/(\d+|[0-9a-f]{8}-[0-9a-f-]{27,}|[0-9a-f]{16,})(?=/|$)", "/{id}", parts.path.rstrip("/") or "/")
    pairs = [p.partition("=") for p in parts.query.split("&") if p]
    keys = ",".join(sorted(f"{k}={v}" if k in ROUTING_KEYS and v and not v.isdigit() else k for k, _, v in pairs))
    return f"{parts.netloc.lower()}{path}?{keys}" if keys else f"{parts.netloc.lower()}{path}"


@dataclass
class RunContext:
    run_id: str
    project: dict[str, Any]
    settings: Settings
    db: Database
    emit: Emit
    ask_permission: PermissionAsker
    ai: AiRouter | None = None
    options: dict[str, Any] = field(default_factory=dict)
    ask_credentials: CredentialsAsker | None = None
    ask_agent: AgentRequester | None = None
    progress: Progress = field(default_factory=Progress)
    session: Any = None  # the run's BrowserSession, so a sign-in anywhere is kept for the rest of the run
    auth: Any = None  # engine.auth.AuthState, created on first use

    scenario: str = ""
    viewport: str = "desktop"
    issues: dict[str, dict[str, Any]] = field(default_factory=dict)
    audited: set[tuple[str, str, str]] = field(default_factory=set)
    checked_links: dict[str, int] = field(default_factory=dict)
    # What the speed audit measured per page, also for a page a scenario opened itself (not in the sitemap).
    perf_measures: dict[str, dict[str, Any]] = field(default_factory=dict)
    sitemap: dict[str, dict[str, Any]] = field(default_factory=dict)
    main_headers: dict[str, dict[str, str]] = field(default_factory=dict)
    vision_calls: int = 0
    signed_in: bool = False  # signed in (steps or automatically); the session is reused by every scenario
    signing_in: bool = False  # while the sign-in steps run: no audits
    redirects: dict[str, set[str]] = field(default_factory=dict)
    behind_signin: int = 0  # addresses that only showed the sign-in page  # landing page key -> addresses that led there
    page: Any = None  # the page currently under test, if any
    notices: dict[str, dict[str, Any]] = field(default_factory=dict)  # code -> what LeanQA was not sure about
    overlays: dict[str, dict[str, Any]] = field(default_factory=dict)  # dialog fingerprint -> decision
    throttled_until: float = 0.0  # the app answered 429: no new page before this time
    throttle_wait_s: float = 0.0  # the longest wait the app asked for (Retry-After, or retry_after in its answer)
    throttle_url: str = ""
    # The throttle step (not the 429 back-off above): {network, cpu} while the scenario runs on a slowed network
    # or CPU, else None. The perf audit reads it, because timings taken throttled are not comparable.
    conditions: dict[str, Any] | None = None
    conditions_cdp: Any = None  # the DevTools session that holds those conditions (flows.throttle)
    conditions_context: Any = None  # the browser context cut off by throttle: offline (service workers included)
    code_weight: dict[str, dict[str, Any]] = field(default_factory=dict)  # page path -> js/css total and unused bytes
    memory_readings: dict[str, dict[str, Any]] = field(default_factory=dict)  # page path -> heap readings per visit
    extra_delay_ms: int = 0  # added after the app rate-limited the test
    calm_pages: int = 0  # pages in a row without being rate-limited: the extra delay is halved every few
    client_address: str = ""  # the current conversation's address (network.client_address), "" = none
    client_pool: Any = None  # engine.client_address.AddressPool, made on first use
    client_throttle: dict[str, dict[str, Any]] = field(default_factory=dict)  # address -> its rate-limit back-off
    form_started: float = 0.0  # when the form under test started; throttled after that: stop testing it
    acted: set[str] = field(default_factory=set)  # controls already clicked in this run (see engine.interact)
    actions: dict[str, int] = field(default_factory=dict)  # what clicking did: clicked, dialogs, forms, skipped...
    action: str = ""  # the click being tested; findings made meanwhile say they followed it
    next_step: Any = None  # the scenario step after the one running (a fill leaves a suggestion to a recorded click)
    forms_allowed: bool | None = None  # asked once per run
    forms_tested: set[str] = field(default_factory=set)  # form signatures already tested in this run
    found_pages: list[str] = field(default_factory=list)  # pages a completed step led to; the crawler queues them
    api_ok_sections: set[str] = field(default_factory=set)  # site sections whose API calls worked while signed in
    api_bearer: bool = False  # those calls carried an Authorization header (a token, not only cookies)
    completing: bool = False
    testing_form: bool = False  # submitting test values into a form: 400 and 422 answers are expected  # a page's main button waits for all its items: boxes are finished, not just opened
    spec: Any = None  # projectfile.ProjectFile: what the project declared (None: nothing, interactive as before)
    guard: Any = None  # engine.network.NetworkGuard when requests outside the machine are blocked
    write_guard: Any = None  # the same class without the host filter, only to hold back writes (see sidefx)
    role: str = ""  # the declared role this part of the run is signed in as ("" = signed out / the only account)
    secrets: set[str] = field(default_factory=set)
    secret_store: Any = None  # leanqa.secrets.Secrets: the values ${NAME} and the *_env keys name (never stored)
    load_test: Any = None  # leanqa.load.engine.LoadTest while a load test runs (adjust_load reaches it here)
    load_live: dict[str, Any] = field(default_factory=dict)  # its latest numbers (get_load_stats)
    stay_under: str = ""  # a crawl step's ``stay_under``: neither links nor clicks lead out of this area  # values never written to logs, events, issues or reports
    untested: dict[str, dict[str, str]] = field(default_factory=dict)  # path -> {reason, role, url}
    decisions: dict[str, Any] = field(default_factory=dict)  # answers given once, before the browser started
    declined: set[str] = field(default_factory=set)  # request kinds the agent declined: never asked again this run
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    # Paused by a person (test bar, panel, closing the window) or by the agent: the run holds at its next checkpoint
    # until resumed or cancelled. ``paused`` describes the pause: by, reason, at, progress when it started.
    paused: dict[str, Any] | None = None
    stopped_by: str = ""  # who cancelled the run: "agent", "user:bar", "user:panel", ...
    stop_info: dict[str, Any] = field(default_factory=dict)  # by, at, progress and scenario when it was cancelled
    on_pause: Callable[[dict[str, Any] | None], None] | None = None  # set by core: status and events follow
    on_user_action: Callable[[dict[str, Any]], None] | None = None  # set by core: wakes the agent's wait_run
    _resumed: asyncio.Event = field(default_factory=lambda: _set_event())
    api_url: str = ""  # the LeanQA server, when one runs: the test bar's buttons talk to it
    bar_state: dict[str, Any] = field(default_factory=dict)  # what the test bar shows: scenario, step, status
    _bar_pages: weakref.WeakSet[Any] = field(default_factory=weakref.WeakSet)
    api_checks: Any = None  # engine.checks.api.ApiChecks, created on the first API call
    api_untested: list[str] = field(default_factory=list)  # documented API endpoints no opened page called
    nav_kind: dict[str, str] = field(default_factory=dict)  # url key -> how it was opened: click, address, ...
    inert_links: list[dict[str, str]] = field(default_factory=list)  # links whose click did not change the address
    # What LeanQA did on the open page since the scenario last opened an address (dialogs closed or left open, how
    # the address was opened): a failed check says it, so a dialog LeanQA closed is never mistaken for an app bug.
    page_actions: list[str] = field(default_factory=list)
    last_goto: str = ""  # the address the scenario's last goto asked for (a failure says if the app moved)
    moved: dict[str, str] = field(default_factory=dict)  # path the app moved a goto to -> the path the goto asked for
    private_paths: set[str] = field(default_factory=set)  # paths that sent a signed-out visitor to the sign-in page
    data_names: set[str] = field(default_factory=set)  # names of people and records seen in the app's API answers
    idle_click: str = ""  # the last click step that changed nothing (no request, navigation or page change)
    # "/login redirected to /dashboard/main": the scenario's last goto opened the sign-in page with a session alive
    signin_redirect: str = ""
    signed_out_scenario: bool = False  # a scenario with signed_in: false runs: nothing signs in for it
    # the box and styles of the element a failed step was about (js q.box), attached to its issue
    failure_element: dict[str, Any] | None = None
    scenario_source: str = ""  # the running scenario's source ("ai": written by a model, its guesses unverified)
    # Assertions seen to hold (round 18): a model's check that fails is the app's only when its key is here (earlier
    # in this run) or in held_before (earlier runs of the project); otherwise it is an unverified guess.
    held: set[str] = field(default_factory=set)
    held_before: set[str] = field(default_factory=set)
    goto_landed: str = ""  # where the scenario's last goto ended (an expect_url right after it asks what moved)
    scenario_moved: bool = False  # the running scenario opened or changed the page itself (see crawl)
    variables: dict[str, Any] = field(default_factory=dict)  # values a scenario saved (request save:), as ${name}
    command_answers: dict[str, bool] = field(default_factory=dict)  # command step -> allowed, asked once a run
    expected_status: dict[str, set[int]] = field(default_factory=dict)  # url key -> statuses a scenario expects
    # expect_request steps of the running scenario: responses that match one are the expected result, not issues
    expected_requests: list[dict[str, Any]] = field(default_factory=list)
    # The page's answers since the scenario started (method, path, status, time), for expect_request.
    responses: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=300))
    failed_requests: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=300))  # no answer at all
    writing_controls: set[str] = field(default_factory=set)  # sigs of controls whose click sent data
    # Side effects were not approved (round 18): the label of LeanQA's own exploring click while it is in flight
    # (a write request it starts is held back), what was held back, and the writes the page sends by itself.
    exploring_click: str = ""
    blocked_writes: list[dict[str, Any]] = field(default_factory=list)
    held_requests: set[str] = field(default_factory=set)  # "METHOD url" of writes held back (not a failed request)
    left_alone_writes: int = 0  # controls not clicked because their label says they change data
    left_alone_labels: list[str] = field(default_factory=list)  # their labels (first ones), for the notice
    own_writes: set[tuple[str, str]] = field(default_factory=set)  # (METHOD, path) the page sent with no click
    # One answer per (kind, detail) of a permission asked in this run, and the log lines already said once.
    permission_answers: dict[tuple[str, str], bool] = field(default_factory=dict)
    said: set[str] = field(default_factory=set)
    start_public: bool = False  # the start page opened without signing in (round 14)
    scenario_began: float = 0.0  # when the running scenario started (expect_no_failures since: scenario)
    step_began: float = 0.0  # when the step before the running one started (since: step)
    # Paths of the app the page itself called successfully while not signed in (a guest cart, a chat session):
    # evidence that the route is meant to be public (api_access).
    called_signed_out: set[str] = field(default_factory=set)
    # The address a goto step is opening: a gateway status on that load is the runner's to judge (it tries once
    # more, then names the environment), not an app issue.
    opening: str = ""
    # localStorage keys of the site that earlier scenarios left when this one started (not the sign-in's)
    start_keys: list[str] = field(default_factory=list)
    # (method, url) -> the first 2 KB a refused request answered, to show in a failed expect_response
    response_bodies: dict[tuple[Any, str], str] = field(default_factory=dict)
    answered_ok: set[tuple[str, str]] = field(default_factory=set)  # (method, path) answered < 400 in this run
    opened: set[str] = field(default_factory=set)  # paths the scenarios opened (also when not audited)
    concurrent: int = 0  # other runs that tested the same address while this one ran
    password_filled: bool = False  # a scenario step typed into a password field (it may be signing in itself)
    # What this scenario's fill steps typed (not secrets): a text check that finds only the scenario's own
    # message echoed on the page (a chat bubble) has not seen the app answer.
    typed: list[str] = field(default_factory=list)
    pick_note: str = ""  # set by the locator when it chose one of several same-named controls
    last_acted: str = ""  # where the last click or fill acted (a DOM path): picks between same-named controls
    field_paths: dict[str, str] = field(default_factory=dict)  # a fill target's key -> where its field was found
    password_page: str = ""  # the address the password was typed on (a sign-in path counts when it is left)
    scenario_signed_in: bool = False  # ... and the password field went away after: the scenario signed in
    current_step: str = ""  # 'step 3 (click Save)' while a scenario step runs: the page state a finding was taken in
    expected_error: bool = False  # the step expected an error page: no crash check, no audit of it
    last_status: int | None = None  # the HTTP status of the last address a step opened
    nonces: dict[str, str] = field(default_factory=dict)  # role -> the WordPress REST nonce of its session
    role_cookies: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # role -> its session cookies
    discovered_routes: list[str] = field(default_factory=list)  # pages found on the live site, not in the code
    api_access: dict[str, Any] = field(default_factory=dict)  # summary of the REST access matrix
    # role -> who was found signed in: {"status": confirmed | unconfirmed | mismatch, "shown", "where", "problem"}
    identities: dict[str, dict[str, Any]] = field(default_factory=dict)
    failed_roles: dict[str, str] = field(default_factory=dict)  # role -> why it could not sign in (or prove who)
    # Every request that may have changed the app's data (POST/PUT/PATCH/DELETE to the app), in order.
    writes: list[dict[str, Any]] = field(default_factory=list)
    build: dict[str, Any] = field(default_factory=dict)  # the build of the app under test (engine.build)
    host_load: dict[str, Any] = field(default_factory=dict)  # load of this machine over the run (engine.hostload)
    # url key -> check -> {"status": "done" | "skipped", "reason": ...}: what was checked on each page, and what
    # was not and why. Reported to the agent (get_coverage), so silence never reads as "fine".
    coverage: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)
    # check -> why a step that would have run it was never reached ("“Scenario” stopped at step 3"): the reason a
    # check asked for ran nowhere.
    not_reached_checks: dict[str, str] = field(default_factory=dict)
    # What a person did during the run (pause, resume, cancel, closed the window, answered in the panel, ...),
    # in order. Told to the agent that started the run, each once (see LeanQA.user_actions_since).
    user_actions: list[dict[str, Any]] = field(default_factory=list)
    # The last requests the page made (method, address): when a signed-in page suddenly shows the sign-in screen,
    # the report names what was requested just before.
    recent_requests: deque[str] = field(default_factory=lambda: deque(maxlen=8))
    step_times: dict[str, list[float]] = field(default_factory=dict)  # step kind -> seconds each one took
    phase_times: dict[str, float] = field(default_factory=dict)  # where the time went: clicks, settle, audits...
    _shots: dict[tuple[str, str], str] = field(default_factory=dict)
    _pages_html: dict[tuple[str, str], str] = field(default_factory=dict)  # like _shots, for saved page markup
    _snapshots: int = 0  # page snapshots saved in this run (SNAPSHOT_MAX_FILES)
    _made: float = field(default_factory=time.monotonic)  # console records say how long after this they came
    _console_lines: int = 0  # records written to console.jsonl
    _console_dropped: int = 0  # records over CONSOLE_MAX_LINES
    _console_tail: int | None = None  # where the "dropped" line starts in the file, once there is one
    _console_said: tuple[int, int] = (0, 0)  # (lines, dropped) the log last told
    _progress_sent: float = 0.0

    # --- basics -----------------------------------------------------------
    @property
    def base_url(self) -> str:
        return (self.project.get("base_url") or "").rstrip("/")

    @property
    def project_settings(self) -> dict[str, Any]:
        """The project's settings with this run's own (``settings`` on test_website / run_project) on top."""
        own = self.options.get("project_settings")
        return {**(self.project.get("settings") or {}), **own} if own else (self.project.get("settings") or {})

    @property
    def scope(self) -> dict[str, Any]:
        """What the agent asked to test, when it asked for part of the project: paths, checks, selector."""
        return self.options.get("scope") or {}

    def in_scope(self, url: str) -> bool:
        """May this run open ``url``? Always, unless the run was asked to test only some paths."""
        paths = self.scope.get("paths")
        if not paths:
            return True
        from ..projectfile import path_matches

        path = urlsplit(url).path or "/"
        if any(path_matches(pattern.split("?")[0], path) for pattern in paths):
            return True
        # The app moved an address in scope to this one (an SPA router: /orders -> /main?tab=list): it is the page
        # that was asked for.
        source = self.moved.get(path.rstrip("/") or "/")
        return bool(source) and any(path_matches(pattern.split("?")[0], source) for pattern in paths)

    def wants(self, check: str) -> bool:
        """Was this kind of check asked for? Always, unless the run was asked for some checks only."""
        checks = self.scope.get("checks")
        return not checks or check in checks

    def cover(self, url: str, check: str, status: str = "done", reason: str = "") -> None:
        """Record that ``check`` ran on ``url`` (or was skipped, and why). A later "done" wins over "skipped".
        Status "deferred": a rule left for the deployed site; the coverage lists it apart, it is no gap."""
        if not url.startswith("http"):
            return
        entry = self.coverage.setdefault(url_key(url), {})
        known = entry.get(check)
        if known is not None and known["status"] == "done" and status != "done":
            return
        entry[check] = {"status": status, "reason": reason[:200]}

    def user_action(self, kind: str, by: str, detail: str = "", effect: str = "") -> dict[str, Any]:
        """A person did something to this run. Kept in order, logged, and reported to the agent."""
        # Redacted where it is kept (before the cut, so a secret is never left half-shown): the run summary and
        # the reports read this list, not the event stream.
        item = {"n": len(self.user_actions) + 1, "kind": kind, "by": by, "detail": self.redact(detail)[:300],
                "effect": self.redact(effect)[:300], "at": time.time(), "progress": self.progress.snapshot(),
                "scenario": self.scenario}
        if item["detail"] != detail[:300] or item["effect"] != effect[:300]:
            self.log(f"user action {kind}: a secret value was masked in the stored text", "info")
        self.user_actions.append(item)
        self.log(f"{_who(by)}: {kind.replace('_', ' ')}" + (f" ({detail})" if detail else ""), "warning")
        self.event({"type": "user_action", "action": item})
        if self.on_user_action is not None:
            self.on_user_action(item)
        return item

    def option(self, key: str, default: Any = None) -> Any:
        """A setting as this run sees it: the project's own value when it set one, else the global setting."""
        value = self.project_settings.get(key)
        if value is not None:
            return value
        return getattr(self.settings, key, default)

    @property
    def run_dir(self) -> Path:
        path = self.settings.artifacts_dir / self.run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def resolve(self, path: str) -> str:
        if re.match(r"^https?://", path or ""):
            return path
        return urljoin(self.base_url + "/", (path or "").lstrip("/"))

    def same_origin(self, url: str) -> bool:
        return urlsplit(url).netloc.lower() == urlsplit(self.base_url).netloc.lower()

    def allowed(self, url: str) -> bool:
        """May a request to ``url`` leave the browser? Always, unless the project blocks outside hosts."""
        return self.guard is None or self.guard.allows(url)

    def excluded(self, url: str, extra: list[str] | None = None) -> bool:
        """The project file's routes.exclude (or ``extra`` patterns) names this address. A pattern with a query
        (``/wp-login.php?action=logout``) needs the path and every parameter it names."""
        patterns = [*(self.spec.routes.exclude if self.spec is not None else []), *(extra or [])]
        if not patterns:
            return False
        from ..projectfile import url_matches

        return any(url_matches(pattern, url) for pattern in patterns)

    @property
    def scope_scripts(self) -> list[str]:
        return [str(p).strip() for p in (self.spec.scope.scripts if self.spec is not None else []) if str(p).strip()]

    @property
    def scope_selectors(self) -> list[str]:
        return [str(p).strip() for p in (self.spec.scope.selectors if self.spec is not None else []) if str(p).strip()]

    @property
    def scoped(self) -> bool:
        """The project declared what is under test (scope.scripts or scope.selectors): findings get an origin."""
        return bool(self.scope_scripts or self.scope_selectors)

    def third_party_stack(self, urls: list[str]) -> bool:
        """An exception or console error, from the script addresses in its stack (or the one that logged it). With
        ``scope.scripts`` it is the project's own only if one of them is under scope.scripts: inline code and
        errors without an address belong to someone else. Without it, the first address decides."""
        urls = [u for u in urls if u.startswith(("http://", "https://"))]
        if self.scope_scripts:
            return not any(not self.third_party(url) for url in urls)
        return self.third_party(urls[0]) if urls else False

    @property
    def inferred_scope(self) -> str:
        """Without scope.scripts, the folder of the WordPress plugin or theme under test (from its code): scripts
        of other plugins are then someone else's. "" when the project is not one."""
        if self.scope_scripts:
            return ""
        from ..analyzer.wordpress import assets_prefix

        info = (self.project.get("analysis") or {}).get("wordpress") or {}
        return assets_prefix(info) if isinstance(info, dict) else ""

    def third_party(self, source: str) -> bool:
        """Is ``source`` (a script or request address) outside what is under test? With ``scope.scripts`` declared,
        only addresses matching one of them are under test; otherwise everything on the app's own host is."""
        if not source or not source.startswith(("http://", "https://")):
            return False  # inline code or no address: it belongs to the page
        patterns = self.scope_scripts
        if patterns:
            path = urlsplit(source).path
            for pattern in patterns:
                pattern = str(pattern).strip()
                if not pattern:
                    continue
                if pattern.startswith(("http://", "https://")):
                    if source.startswith(pattern):
                        return False
                elif path.startswith("/" + pattern.lstrip("/")) or pattern in source:
                    return False
            return True
        if not self.same_origin(source):
            return True
        own = self.inferred_scope
        if own and re.match(r"/wp-content/(plugins|themes|mu-plugins)/[^/]+/", urlsplit(source).path):
            return not urlsplit(source).path.startswith(own)  # another plugin's script on the same site
        return False

    def foreign_rest(self, url: str) -> str:
        """The REST namespace of a same-origin request to another plugin's route (``wc/store`` for WooCommerce's
        cart when the project is one WordPress plugin), else "". Only said when the project's code is a plugin or
        theme whose own REST namespaces are known: a request outside them was answered by code that is not under
        test, wherever the page that sent it came from."""
        info = (self.project.get("analysis") or {}).get("wordpress") or {}
        if not isinstance(info, dict) or info.get("kind") not in ("plugin", "theme") or not self.same_origin(url):
            return ""
        from ..analyzer.wordpress_live import code_namespaces

        parts = urlsplit(url)
        path = parts.path
        if "/wp-json/" in path:
            route = path.split("/wp-json/", 1)[1]
        else:
            route = next((v for k, v in parse_qsl(parts.query) if k == "rest_route"), "")
        segments = [s for s in route.split("/") if s]
        if not segments:
            return ""
        asked = "/".join(segments)
        own = code_namespaces(self.project.get("analysis") or {})
        if not own or any(asked == ns or asked.startswith(ns + "/") for ns in own):
            return ""  # the plugin's own route, or its namespaces are not known: nothing is said
        return "/".join(segments[:2])

    def mark_untested(self, url_or_path: str, reason: str) -> None:
        """Record why an address was not tested (the first reason wins; a later visit removes it)."""
        path = route_key(url_or_path)
        if path in self.untested or any(route_key(e.get("url", "")) == path for e in self.sitemap.values()):
            return
        self.untested[path] = {"path": path, "reason": reason, "role": self.role}

    # --- secrets -------------------------------------------------------------
    def add_secret(self, value: str | None) -> None:
        if value and len(str(value)) >= 3:
            self.secrets.add(str(value))

    def redact(self, value: Any) -> Any:
        """``value`` with every known secret replaced; strings, lists and dicts are walked."""
        if not self.secrets:
            return value
        if isinstance(value, str):
            for secret in sorted(self.secrets, key=len, reverse=True):
                if secret not in value:
                    continue
                if secret.isalpha():
                    # A secret that is an ordinary word (a test password "password", a cookie "admin") is masked
                    # only where it stands as a value, so "Password field has no label" stays readable.
                    value = re.sub(rf"(^|[=:→]\s*|[\"'“«‘])({re.escape(secret)})(?=$|[\"'”»’&;,\s])",
                                   lambda m: m.group(1) + "••••", value)
                else:
                    value = value.replace(secret, "••••")
            return value
        if isinstance(value, dict):
            return {k: self.redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        return value

    def check_cancelled(self) -> None:
        if self.cancelled.is_set():
            raise RunCancelled()

    # --- pause / resume ---------------------------------------------------
    def request_pause(self, by: str, reason: str = "") -> dict[str, Any]:
        """Hold the run at its next checkpoint (between pages, form submissions and steps)."""
        if self.paused is None:
            self.paused = {"by": by, "reason": reason, "at": time.time(), "progress": self.progress.snapshot(),
                           "scenario": self.scenario}
            self._resumed.clear()
            self.log(f"paused by {_who(by)}" + (f": {reason}" if reason else ""), "warning")
            if by.startswith("user"):
                closed = by == "user:window_closed"
                self.user_action("closed_window" if closed else "paused", by, reason,
                                 "the run is on hold until the user resumes or cancels it"
                                 + ("; the window opens again on resume" if closed else ""))
            if self.on_pause is not None:
                self.on_pause(self.paused)
            inputlock.hold(self._session_page(), True)  # paused: the person may use the test window
            self._bar_soon(status="paused")
        return self.paused

    async def bar(self, page: Page | None = None, **update: Any) -> None:
        """Update the "LeanQA is testing" bar in the page (companion extension): what runs, how far, time left."""
        self.bar_state.update(update)
        page = page or self.page or (self.session.page if self.session is not None else None)
        if page is None:
            return
        self._follow_page(page)
        try:
            if page.is_closed() or not page.url.startswith("http"):
                return
        except Exception:
            return
        snap = self.progress.snapshot()
        payload = {
            "type": "hud", "run": self.run_id, "api": self.api_url, "project": self.project.get("name", ""),
            "percent": snap["percent"], "phase": snap["phase"], "scenario_index": snap["scenario_index"],
            "scenario_total": snap["scenario_total"], "eta_s": snap["eta_s"],
            "paused": (self.paused or {}).get("by", ""), "hidden": not self.settings.show_bar,
            "locked": inputlock.is_locked(page),
            **self.redact(self.bar_state),
        }
        try:
            await page.evaluate(js.HUD, payload)
        except Exception:
            pass

    def _follow_page(self, page: Page) -> None:
        """Show the bar again as soon as every new document of ``page`` loads, not when the next step ends."""
        try:
            if page in self._bar_pages:
                return
            self._bar_pages.add(page)
        except TypeError:
            return

        def again(_page: Any) -> None:
            if self.bar_state and self.bar_state.get("status") != "finished":
                self._bar_soon()

        try:
            page.on("domcontentloaded", again)
        except Exception:
            pass

    def _session_page(self) -> Page | None:
        return self.session.page if self.session is not None else self.page

    def _bar_soon(self, **update: Any) -> None:
        """From synchronous code (pause, resume): update the bar without waiting for it."""
        try:
            task = asyncio.get_running_loop().create_task(self.bar(**update))
            task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        except RuntimeError:
            pass

    def resume(self, by: str = "") -> bool:
        if self.paused is None:
            return False
        held = time.time() - self.paused["at"]
        self.paused = None
        self._resumed.set()
        self.log(f"resumed{f' by {_who(by)}' if by else ''} after {held:.0f}s")
        if by.startswith("user"):
            self.user_action("resumed", by, f"after {held:.0f}s on hold", "the run continues where it stopped")
        if self.on_pause is not None:
            self.on_pause(None)
        inputlock.hold(self._session_page(), False)  # watch-only again
        self._bar_soon(status="running")
        return True

    async def checkpoint(self) -> None:
        """Stop here while paused; raise if the run was cancelled (also while paused)."""
        self.check_cancelled()
        while not self._resumed.is_set():
            if self.cancelled.is_set():
                break
            try:
                await asyncio.wait_for(self._resumed.wait(), 0.5)
            except TimeoutError:
                continue
        self.check_cancelled()

    def log(self, message: str, level: str = "info") -> None:
        self.event({"type": "log", "level": level, "message": message})

    def say_once(self, code: str, message: str, level: str = "info") -> bool:
        """Log ``message`` the first time ``code`` is seen in this run (a refusal repeated on every page is one
        line, not one per page). True when it was logged now."""
        if code in self.said:
            return False
        self.said.add(code)
        self.log(message, level)
        return True

    def event(self, data: dict[str, Any]) -> None:
        data = self.redact({"run_id": self.run_id, "ts": time.time(), **data})
        try:
            self.db.add_event(self.run_id, data)
        finally:
            self.emit(data)

    def progressed(self, *, force: bool = False) -> None:
        """Tell live listeners how far the run is: at most once a second, and not written to disk (it is
        recomputed on demand, so a stream of these would only fill the events table)."""
        now = time.monotonic()
        if not force and now - self._progress_sent < PROGRESS_EVERY_S:
            return
        self._progress_sent = now
        self.emit({"type": "run.progress", "run_id": self.run_id, "ts": time.time(), **self.progress.snapshot()})

    # --- notices: what LeanQA could not decide, said plainly ------------------
    def notice(self, code: str, title: str, detail: str = "", *, needs_model: str | None = None, url: str = "",
               screenshot: str = "", level: str = "attention") -> dict[str, Any]:
        """Tell the user about something LeanQA was unsure of or had to give up on. Once per ``code``.

        ``level``: "attention" (the default: listed under "Needs your attention") or "info" (expected behaviour
        worth knowing, listed apart as a note)."""
        url = self.redact(url)  # a stored address can carry a token in its query
        known = self.notices.get(code)
        if known is not None:
            known["count"] += 1
            if url and url not in known["pages"] and len(known["pages"]) < 20:
                known["pages"].append(url)
            return known
        # Redacted where it is kept (before the cut, so a secret is never left half-shown): the run summary and
        # the reports read self.notices, not the event stream.
        safe_title, safe_detail = self.redact(title), self.redact(detail)
        if safe_title != title or safe_detail != detail:
            self.log(f"notice {code}: a secret value was masked in the stored text", "info")
        item = {"code": code, "title": safe_title[:200], "detail": safe_detail[:2000],
                "needs_model": needs_model or "", "url": url, "pages": [url] if url else [],
                "screenshot": screenshot, "count": 1,
                "level": level if level in ("attention", "info") else "attention",
                "scenario": self.scenario, "ts": time.time()}
        self.notices[code] = item
        self.event({"type": "notice", "notice": item})
        return item

    # --- pace -------------------------------------------------------------
    @property
    def page_delay_ms(self) -> int:
        pace = self.project_settings.get("pace")
        base = PACES.get(pace, self.settings.page_delay_ms) if pace else self.settings.page_delay_ms
        return min(base + self.extra_delay_ms, 15000)

    async def pause(self, factor: float = 1.0) -> None:
        """Wait between actions so the app is not flooded; longer while it rate-limits the test. Also the run's
        checkpoint: a paused run holds here."""
        await self.checkpoint()
        wait = max(self.page_delay_ms * factor / 1000, self.throttled_until - time.time())
        while wait > 0:
            self.check_cancelled()
            step = min(wait, 0.5)
            await asyncio.sleep(step)
            wait -= step

    def throttled(self, url: str, status: int, retry_after: str | None,
                  headers: dict[str, str] | None = None) -> None:
        """Something said "too many requests": back off, and say once who said it (the app, or a proxy in front)."""
        seconds = retry_seconds(retry_after)
        seconds = min(max(seconds, 2.0), 60.0)
        self.throttled_until = max(self.throttled_until, time.time() + seconds)
        self.extra_delay_ms = min(max(self.extra_delay_ms * 2, 1000), 10000)
        self.calm_pages = 0
        host = urlsplit(url).netloc
        proxy, evidence = limiter(headers or {})
        who = f"{proxy}, in front of the app" if proxy else ("the app" if self.same_origin(url) else host)
        title = (f"A proxy in front of the app is rate-limiting the test (HTTP {status}, {proxy})" if proxy
                 else f"The app is rate-limiting the test (HTTP {status})" if self.same_origin(url)
                 else f"{host} is rate-limiting the test (HTTP {status})")
        limits = limit_headers(headers or {})
        group = route_group(url)
        self.notice(
            "throttled", title,
            f"{url} answered HTTP {status}; it was answered by {who}"
            + (f" (response headers: {evidence})" if evidence else "")
            + (f". Its limit headers: {limits}" if limits else ". It sent no rate-limit headers")
            + (f". The limit applies to the routes under {group} (the app's rate limiter for that route group, "
               "e.g. a throttle middleware or a limiter on the API router)" if group else "")
            + f". LeanQA waited {seconds:.0f}s and "
            f"slowed down to about {self.page_delay_ms / 1000:.1f}s between pages. "
            + ("The limit belongs to the tunnel or CDN, not to the app: use a direct address, or raise the proxy's "
               "limit, for a faster test. " if proxy else
               "If this is a test environment, raise its rate limit, or set the project's pace to “gentle”. ")
            + "Pages tested while throttled may show missing data.",
            url=url,
        )

    def calm(self) -> None:
        """A page went by without the app rate-limiting: after five in a row, speed up again (halve the extra)."""
        if not self.extra_delay_ms or time.time() < self.throttled_until:
            return
        self.calm_pages += 1
        if self.calm_pages >= CALM_PAGES:
            self.calm_pages = 0
            self.extra_delay_ms = self.extra_delay_ms // 2 if self.extra_delay_ms > 500 else 0

    # --- screenshots ------------------------------------------------------
    async def screenshot(self, page: Page, name: str = "", highlight: str | None = None) -> str:
        """Save a screenshot and return its path relative to the artifacts directory."""
        filename = f"{_slug(name) or 'shot'}-{new_id()}.jpg"
        target = self.run_dir / filename
        marked = False
        try:
            if highlight:
                marked = bool(await page.evaluate(js.HIGHLIGHT_ON, highlight))
            await page.screenshot(path=str(target), type="jpeg", quality=70, timeout=10000, animations="disabled",
                                  style=js.HIDE_OVERLAY)
        except Exception:  # a screenshot must never fail a test
            return ""
        finally:
            if marked:
                try:
                    await page.evaluate(js.HIGHLIGHT_OFF, highlight)
                except Exception:
                    pass
        return f"{self.run_id}/{filename}"

    async def page_shot(self, page: Page) -> str:
        """One shared screenshot per page and viewport, reused by issues without a specific element."""
        key = (url_key(page.url), self.viewport)
        if key not in self._shots:
            self._shots[key] = await self.screenshot(page, "page")
        return self._shots[key]

    # --- page markup and console --------------------------------------------
    def html_mode(self) -> str:
        """capture_html as this run sees it (the project's own value first); an unknown value reads as the default."""
        value = self.option("capture_html", "issues")
        return value if value in ("off", "failures", "issues") else "issues"

    async def snapshot_html(self, page: Page, name: str = "") -> str:
        """Save the page's markup as it is now and return its path relative to the artifacts directory ("" when
        nothing was saved). Secrets, password and token fields, long inline scripts and long data: addresses are
        left out first; the file is cut at SNAPSHOT_MAX_BYTES. Like a screenshot, it never fails a test."""
        if self._snapshots >= SNAPSHOT_MAX_FILES:
            self.say_once("html-cap", f"page snapshots: the limit of {SNAPSHOT_MAX_FILES} per run is reached, "
                          "no more are saved")
            return ""
        try:
            raw = await asyncio.wait_for(page.content(), 10)
            cleaned, removed = clean_html(raw)
            text = self.redact(cleaned)
            data = text.encode("utf-8", "replace")
            cut = len(data) > SNAPSHOT_MAX_BYTES
            if cut:
                size = len(raw.encode("utf-8", "replace"))
                data = (data[:SNAPSHOT_MAX_BYTES].decode("utf-8", "ignore")
                        + f"<!-- LeanQA cut this snapshot at {SNAPSHOT_MAX_BYTES} bytes; the page was {size} bytes "
                        "-->").encode("utf-8")
            filename = f"{_slug(name) or 'page'}-{new_id()}.html"
            (self.run_dir / filename).write_bytes(data)
        except Exception:  # a snapshot must never fail a test
            return ""
        self._snapshots += 1
        notes = [f"{count} {what}" for what, count in removed.items() if count]
        self.log(f"page snapshot saved: {self.run_id}/{filename} ({len(data)} bytes"
                 + (f"; left out: {', '.join(notes)}" if notes else "") + ("; cut at the size limit" if cut else "")
                 + ")")
        return f"{self.run_id}/{filename}"

    async def page_html(self, page: Page) -> str:
        """One shared snapshot per page and viewport, reused by issues the way page_shot reuses a screenshot."""
        key = (url_key(page.url), self.viewport)
        if key not in self._pages_html:
            self._pages_html[key] = await self.snapshot_html(page, "page")
        return self._pages_html[key]

    async def failure_html(self, page: Page) -> str:
        """The snapshot taken when a step fails ("" when capture_html is off)."""
        if self.html_mode() == "off":
            self.say_once("html-off", "page snapshots are off (capture_html: off); none is saved")
            return ""
        return await self.snapshot_html(page, "failure")

    def console_mode(self) -> str:
        value = self.option("capture_console", "errors")
        return value if value in ("errors", "all") else "errors"

    def console_record(self, level: str, text: str, url: str = "", location: str = "") -> None:
        """Append one console message (or uncaught error) to console.jsonl. The caller says whether the level is
        wanted; this never raises, makes no request and touches no page."""
        try:
            line = {"t_ms": int((time.monotonic() - self._made) * 1000), "level": level,
                    "text": self.redact(str(text))[:CONSOLE_TEXT_MAX], "url": self.redact(str(url)),
                    "location": self.redact(str(location))}
            target = self.run_dir / "console.jsonl"
            if self._console_lines >= CONSOLE_MAX_LINES:
                self._console_dropped += 1
                if self._console_dropped == 1 or self._console_dropped % 100 == 0:
                    self._console_write_tail(target)
                return
            if self._console_lines == 0:
                self.log(f"console record: writing {self.run_id}/console.jsonl (capture_console: "
                         f"{self.console_mode()})")
            with target.open("ab") as handle:
                handle.write((json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
            self._console_lines += 1
        except Exception:  # a console record must never fail a run
            pass

    def _console_write_tail(self, target: Path) -> None:
        """The last line of the file: how many records were left out. Written once, then rewritten in place."""
        note = {"t_ms": int((time.monotonic() - self._made) * 1000), "level": "note", "url": "", "location": "",
                "text": f"{self._console_dropped} more messages were dropped; the file holds the first "
                        f"{CONSOLE_MAX_LINES}", "dropped": self._console_dropped}
        data = (json.dumps(note, ensure_ascii=False) + "\n").encode("utf-8")
        if self._console_tail is None:
            self._console_tail = target.stat().st_size
        with target.open("r+b") as handle:
            handle.seek(self._console_tail)
            handle.truncate()
            handle.write(data)

    def console_flush(self) -> None:
        """Bring the file's last line up to date and say what the file holds (once per change)."""
        try:
            if self._console_dropped:
                self._console_write_tail(self.run_dir / "console.jsonl")
            seen = (self._console_lines, self._console_dropped)
            if self._console_lines and seen != self._console_said:
                self._console_said = seen
                self.log(f"console record: {self._console_lines} line(s) in {self.run_id}/console.jsonl, "
                         f"{self._console_dropped} dropped")
        except Exception:
            pass

    async def _origin(self, kind: str, page: Page | None, details: dict[str, Any], elements: list[str] | None,
                      highlight: str | None) -> str:
        """Whose problem it is: ``own`` (counts), ``third_party`` (another plugin, the theme, a tracker) or ``site``
        (the server, headers, speed, SEO: the site's, not the project's). Without a declared scope everything is
        the project's own, as before."""
        if details.get("origin") in ("own", "third_party", "site"):
            return details["origin"]
        if details.get("third_party"):
            return "third_party"
        if not self.scoped:
            return "own"
        if kind in SITE_KINDS or (kind == "a11y" and details.get("rule") in PAGE_A11Y_RULES):
            return "site"
        if kind not in ELEMENT_KINDS or not self.scope_selectors:
            return "own"
        selectors = [s for s in (elements or details.get("elements") or ([highlight] if highlight else [])) if s]
        if not selectors:
            return "site"  # about the page as a whole, not something the project's widget draws
        inside = await inside_scope(page, selectors[:20], self.scope_selectors)
        if any(inside):
            return "own"
        return "third_party" if any(v is False for v in inside) else "site"

    def forget_shot(self, page: Page) -> None:
        self._shots.pop((url_key(page.url), self.viewport), None)
        self._pages_html.pop((url_key(page.url), self.viewport), None)

    # --- issues -----------------------------------------------------------
    def _step_label(self) -> str:
        """Where in the run a finding was taken: the scenario step that had just run (the page as it was then)."""
        if not self.current_step:
            return ""
        return f"{self.current_step} of “{self.scenario}”" if self.scenario else self.current_step

    def _ref(self, stable: str, fingerprint: str) -> str:
        taken = {issue.get("ref") for issue in self.issues.values()}
        ref = stable[:12]
        return ref if ref not in taken else fingerprint[:12]

    async def add_issue(
        self,
        kind: str,
        severity: str,
        title: str,
        description: str = "",
        *,
        url: str = "",
        page: Page | None = None,
        highlight: str | None = None,
        screenshot: str | None = None,
        details: dict[str, Any] | None = None,
        fingerprint: str | None = None,
        rule: str | None = None,
        elements: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Record an issue once per run. Returns ``None`` when it is a duplicate.

        ``elements`` (CSS selectors of the elements it is about) decide, with ``scope.selectors``, whether it is the
        project's own; see ``_origin``.

        ``rule`` groups the same finding across pages in reports (an accessibility rule, "broken link"); by default
        it is the kind plus the title with its numbers, addresses and quoted parts taken out.
        """
        assert severity in SEVERITIES, severity
        url = url or (page.url if page else "")
        title, description, details = self.redact(title), self.redact(description), self.redact(dict(details or {}))
        raw = fingerprint or f"{kind}|{title}|{url_pattern(url) if url else ''}"
        fp = hashlib.sha1(raw.encode()).hexdigest()[:16]
        if fp in self.issues:
            known = self.issues[fp]
            known["details"]["occurrences"] = known["details"].get("occurrences", 1) + 1
            # Site-wide findings (one fingerprint per origin) list the pages they were seen on.
            pages = known["details"].setdefault("pages", [known["url"]] if known["url"] else [])
            if url and url not in pages and len(pages) < 100:
                pages.append(url)
            found = (details or {}).get("elements") or list(elements or [])
            if found and url and url != known["url"]:
                # The same finding on another page is about that page's elements: keep a few of each.
                by_page = known["details"].setdefault("elements_by_page", {})
                if known["url"] and known["details"].get("elements") and not by_page:
                    by_page[known["url"]] = list(known["details"]["elements"])[:5]
                if url not in by_page and len(by_page) < 6:
                    by_page[url] = list(found)[:5]
            if self.role and self.role not in known["details"].setdefault("roles", []):
                known["details"]["roles"].append(self.role)
            where = self._step_label()
            seen = known["details"].setdefault("seen_after", [known["details"]["after_step"]]
                                               if known["details"].get("after_step") else [])
            if where and where not in seen and len(seen) < 20:
                seen.append(where)
            return None
        origin = await self._origin(kind, page, details, elements, highlight)
        details["origin"] = origin
        if origin == "third_party":
            details["third_party"] = True
            details.setdefault("source_root", "outside scope.selectors" if self.scope_selectors else "other")
            rule = rule or f"third-party:{kind}:{details['source_root']}"
        elif origin == "site":
            rule = rule or f"site:{kind}:{details.get('rule') or rule_of(title)}"
        if screenshot is None and page is not None:
            screenshot = (
                await self.screenshot(page, kind, highlight) if highlight else await self.page_shot(page)
            )
        if page is not None and kind in HTML_KINDS and not details.get(ISSUE_HTML_KEY):
            if self.html_mode() == "issues":
                if saved := await self.page_html(page):
                    details[ISSUE_HTML_KEY] = saved
            else:
                self.say_once("html-issues-off", f"page snapshots for issues are off (capture_html: "
                              f"{self.html_mode()})")
        details.setdefault("viewport", self.viewport)
        if self._step_label():
            details.setdefault("after_step", self._step_label())
        if self.action and "after_click" not in details and "after_action" not in details:
            # Found in a state a click of the crawl produced (a drawer, a menu): say which click, so it is not
            # taken for how the page looks when it opens.
            details["after_click"] = self.action
            description = (description + f"\n\nSeen after LeanQA clicked {self.action}; the page does not show "
                           "this state when it opens.")[:4000]
            self.log(f"issue “{title[:80]}” is from the state after clicking {self.action}")
        if self.role:
            details["roles"] = [self.role]
        rule = rule or (f"{kind}:{details['rule']}" if details.get("rule") else f"{kind}:{rule_of(title)}")
        issue = {
            "id": new_id(),
            "run_id": self.run_id,
            "project_id": self.project["id"],
            "scenario": self.scenario,
            "severity": severity,
            "kind": kind,
            "title": title[:300],
            "description": description[:4000],
            "url": url,
            "screenshot": screenshot or "",
            "details": details,
            "fingerprint": fp,
            "rule": rule[:200],
            "stable": stable_key(raw),
            # The id shown to people and agents: the same problem keeps it from run to run (the row id does not).
            "ref": self._ref(stable_key(raw), fp),
            "status": "open",
            "created_at": time.time(),
        }
        self.issues[fp] = issue
        self.db.insert("issues", issue)
        self.event({"type": "issue", "issue": issue})
        return issue


def issue_origin(issue: dict[str, Any]) -> str:
    """own | third_party | site, for an issue row (older rows only have details.third_party)."""
    details = issue.get("details") or {}
    if details.get("origin") in ("own", "third_party", "site"):
        return details["origin"]
    return "third_party" if details.get("third_party") else "own"


def audit_blocking(issues: Iterable[dict[str, Any]]) -> int:
    """How many issues fail the audit verdict: critical or high, the project's own, and found by an audit or the
    monitor. A scenario's own failure (kind ``assertion``) is the scenarios verdict, not an audit finding: counted
    here it made a run read "audit: 1 blocking issue" beside third-party issues that never counted."""
    return sum(1 for issue in issues if issue.get("severity") in ("critical", "high")
               and issue.get("kind") != "assertion" and issue_origin(issue) == "own")


# A proxy's or tunnel's error pages (Cloudflare answers 52x): they come and go, the app's code is not behind them.
GATEWAY_STATUSES = {502, 503, 504, *range(520, 531)}

SITE_KINDS = {"security", "seo", "perf"}  # about the site as a whole: its server, headers, cookies, speed
ELEMENT_KINDS = {"a11y", "layout", "image", "link", "form", "interaction", "i18n", "visual"}
PAGE_A11Y_RULES = {"html-has-lang", "html-lang-valid", "document-title", "bypass", "landmark-one-main", "region",
                   "page-has-heading-one", "landmark-no-duplicate-main", "meta-viewport"}
INSIDE_JS = """([selectors, wanted]) => selectors.map((sel) => {
  let el = null;
  try { el = document.querySelector(sel); } catch (e) { return null; }
  if (!el) return null;
  return wanted.some((w) => { try { return !!el.closest(w); } catch (e) { return false; } });
})"""


async def inside_scope(page: Page | None, selectors: list[str], wanted: list[str]) -> list[bool | None]:
    """For each selector: is its element inside one of ``wanted`` (scope.selectors)? None when not found."""
    if page is None or not selectors or not wanted:
        return [None] * len(selectors)
    try:
        return await page.evaluate(INSIDE_JS, [selectors, wanted])
    except Exception:
        return [None] * len(selectors)


VOLATILE = re.compile(r"\d+|[0-9a-f]{8,}")
QUOTED = re.compile(r"“[^”]*”|\"[^\"]*\"|'[^']*'|https?://\S+|(?<!\w)/[\w\-./:%?=&]*")


PROXY_HEADERS = (("cf-ray", "Cloudflare"), ("x-amz-cf-id", "Amazon CloudFront"), ("x-served-by", "Fastly"),
                 ("x-akamai-request-id", "Akamai"), ("x-vercel-id", "Vercel"), ("x-nf-request-id", "Netlify"),
                 ("fly-request-id", "Fly.io"))
PROXY_SERVERS = {"cloudflare": "Cloudflare", "cloudfront": "Amazon CloudFront", "akamaighost": "Akamai",
                 "varnish": "Varnish", "ngrok": "ngrok", "vercel": "Vercel", "netlify": "Netlify"}


def limiter(headers: dict[str, str]) -> tuple[str, str]:
    """Which proxy, CDN or tunnel answered (``""`` when nothing says so), and the headers that show it."""
    lower = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    evidence = [f"{k}: {lower[k][:60]}" for k in ("server", "via", "cf-ray", "x-cache") if k in lower]
    server = lower.get("server", "").lower()
    for key, name in PROXY_SERVERS.items():
        if key in server or key in lower.get("via", "").lower():
            return name, ", ".join(evidence)
    for header, name in PROXY_HEADERS:
        if header in lower:
            return name, ", ".join(evidence)
    return "", ", ".join(evidence)


def rule_of(title: str) -> str:
    """What stays the same when the same problem shows up on other pages: the title without its specifics."""
    text = QUOTED.sub("…", title)
    text = re.sub(r"\d+(\.\d+)?", "#", text)
    return re.sub(r"\s+", " ", text).strip()[:160]


LIMIT_HEADER = re.compile(r"^(retry-after|x-ratelimit-[\w-]+|ratelimit(-[\w-]+)?|x-rate-limit-[\w-]+)$", re.I)


def retry_seconds(retry_after: str | None) -> float:
    """How long a Retry-After header asks to wait: a number of seconds, or a date ("Wed, 21 Oct 2026 07:28:00 GMT").
    0 when it says neither."""
    value = (retry_after or "").strip()
    if not value:
        return 0.0
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(value)
        return max(when.timestamp() - time.time(), 0.0)
    except (TypeError, ValueError):
        return 0.0


def limit_headers(headers: dict[str, str]) -> str:
    """The rate-limit headers of a 429 answer (Retry-After, X-RateLimit-*, RateLimit-*), as "name: value, ..."."""
    found = [f"{name}: {str(value)[:60]}" for name, value in headers.items() if LIMIT_HEADER.match(name)]
    return ", ".join(sorted(found)[:6])


def route_group(url: str) -> str:
    """The first two parts of the path, as a pattern (/api/login/pending-company-selection -> /api/login/*): the
    group of routes a rate limiter is usually set for. "" for the start page."""
    parts = [p for p in urlsplit(url).path.split("/") if p]
    if not parts:
        return ""
    return "/" + "/".join(parts[:2]) + ("/*" if len(parts) > 2 else "")


def stable_key(raw: str) -> str:
    """An issue's identity across runs (for the baseline): its fingerprint with counts, sizes and ids taken out,
    so "3 images" and "4 images", or a console message with a timestamp, stay the same issue."""
    return hashlib.sha1(VOLATILE.sub("#", raw.lower()).encode()).hexdigest()[:16]


# --- cleaning a page's markup before it is kept ----------------------------------------------------------------
_ATTRS = r"""(?:[^>"']|"[^"]*"|'[^']*')*"""  # the inside of a start tag: a ">" in a quoted value does not end it
_HTML_PART = re.compile(
    r"<!--.*?-->"  # a comment: left as it is
    r"|<(?P<raw>textarea|style|title)\b" + _ATTRS + r">.*?</(?P=raw)\s*>"  # text that only looks like markup
    r"|(?P<script><script\b(?P<sattrs>" + _ATTRS + r")>)(?P<body>.*?)(?P<sclose></script\s*>)"
    r"|(?P<input><input\b" + _ATTRS + r">)"
    r"|(?P<meta><meta\b" + _ATTRS + r">)",
    re.I | re.S,
)
_ATTR = re.compile(r"""([^\s"'<>/=]+)(\s*=\s*)("[^"]*"|'[^']*'|[^\s"'>]+)?""")
_SECRET_NAME = re.compile(r"password|passwd|token|secret|otp|cvv|card|csrf", re.I)
_DATA_URI = re.compile(r"data:[^\s\"'()<>]{" + str(SNAPSHOT_BULK - 4) + r",}", re.I)  # "data:" and more: > BULK


def _unquote(raw: str) -> str:
    return raw[1:-1] if raw[:1] in ("'", '"') and raw[-1:] == raw[:1] and len(raw) > 1 else raw


def _blank_attribute(tag: str, wanted: str) -> str:
    """``tag`` with the value of its ``wanted`` attribute emptied (``value="x"`` becomes ``value=""``); the rest of
    the tag is kept as it was."""
    for found in _ATTR.finditer(tag):
        if found.group(1).lower() == wanted and found.group(3):
            return tag[:found.start(3)] + '""' + tag[found.end(3):]
    return tag


def _attributes(tag: str) -> dict[str, str]:
    return {m.group(1).lower(): _unquote(m.group(3) or "") for m in _ATTR.finditer(tag[1:])}


def clean_html(html: str) -> tuple[str, dict[str, int]]:
    """A page's markup without what should not be kept: the value of password and secret-looking inputs, the content
    of csrf and token meta tags, the body of inline scripts and the ``data:`` addresses longer than SNAPSHOT_BULK
    characters (replaced by a marker that says how many were left out). Also the counts of what was changed."""
    removed = {"secret fields": 0, "long scripts": 0, "long data addresses": 0}

    def part(match: re.Match[str]) -> str:
        if match.group("script"):
            body = match.group("body")
            if len(body) <= SNAPSHOT_BULK:
                return match.group(0)
            removed["long scripts"] += 1
            return f"{match.group('script')}/* {len(body)} characters removed */{match.group('sclose')}"
        if match.group("input"):
            tag = match.group("input")
            found = _attributes(tag)
            secret = found.get("type", "").strip().lower() == "password" or any(
                _SECRET_NAME.search(found.get(key, "")) for key in ("name", "id"))
            blanked = _blank_attribute(tag, "value") if secret else tag
            removed["secret fields"] += blanked != tag
            return blanked
        if match.group("meta"):
            tag = match.group("meta")
            blanked = _blank_attribute(tag, "content") if re.search(
                r"csrf|token", _attributes(tag).get("name", ""), re.I) else tag
            removed["secret fields"] += blanked != tag
            return blanked
        return match.group(0)

    def data(match: re.Match[str]) -> str:
        removed["long data addresses"] += 1
        return f"data:,{len(match.group(0))}-characters-removed"

    return _DATA_URI.sub(data, _HTML_PART.sub(part, html)), removed


def _slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()[:40]


def _set_event() -> asyncio.Event:
    event = asyncio.Event()
    event.set()
    return event


def _who(by: str) -> str:
    return {"agent": "the coding agent", "user:bar": "a person (test bar in the page)",
            "user:panel": "a person (LeanQA panel)", "user:window_closed": "a person (the test window was closed)",
            "user:browser": "a person (in the test browser)", "user": "a person"}.get(by, by or "someone")
