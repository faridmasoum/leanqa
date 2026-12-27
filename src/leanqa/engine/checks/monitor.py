"""Passive checks: console errors, uncaught exceptions and failing network requests.

Browser events arrive synchronously, so findings are buffered and turned into issues by ``flush``,
which the runner awaits after every step.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import ConsoleMessage, Page, Request, Response

from ..context import CONSOLE_SKIPPED, GATEWAY_STATUSES, RunContext, url_key
from ..netwatch import NetWatch

# A post to a sign-in or sign-out address starts or ends a session: listed with the writes, not a data change.
SIGNIN_WRITE = re.compile(r"(^|/)(wp-login|log[-_]?in|log[-_]?out|sign[-_]?in|sign[-_]?out|signon|session|"
                          r"sanctum/csrf-cookie|otp|two[-_]?factor|2fa|mfa)(/|$|\.)", re.I)
# A "session" inside a versioned API namespace (/wp-json/chat/v1/session: a visitor starting a chat) is the app's
# own resource, not the account's sign-in.
APP_SESSION = re.compile(r"(/wp-json/|[?&]rest_route=|/v\d+/).*(^|/)session(/|$)", re.I)


def write_kind(ctx: RunContext, url: str, resource_type: str = "") -> tuple[bool, bool]:
    """(signing in, analytics beacon) for a write to ``url``: the one place that tells them from data changes, used
    by the writes list and by the write filter of an unapproved run."""
    path = urlsplit(url).path
    return (bool(ctx.signing_in or signin_write(path)),
            resource_type == "ping" or bool(BEACON_PATH.search(path)))


def signin_write(path: str) -> bool:
    """Does a write to this path start or end the account's session?"""
    match = SIGNIN_WRITE.search(path)
    if not match:
        return False
    return not (match.group(2).lower() == "session" and APP_SESSION.search(path))

NOISE = ("favicon.ico",)
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_WRITES = 2000
UNREACHABLE = ("ERR_CONNECTION_REFUSED", "ERR_NAME_NOT_RESOLVED", "ERR_ADDRESS_UNREACHABLE", "ERR_CONNECTION_RESET",
               "NS_ERROR_CONNECTION_REFUSED", "Could not connect")
SIGNED_OUT = re.compile(r"unauthenticated|unauthori[sz]ed|not authenticated|\b401\b|token (is )?(missing|expired)", re.I)
DOC_TYPES = {"document", "script", "stylesheet", "xhr", "fetch"}


ENDPOINTS_HEAD = "Refused endpoints:\n"  # the list one refused-session issue keeps of the API's endpoints


@dataclass
class Finding:
    kind: str
    severity: str
    title: str
    description: str
    url: str
    details: dict[str, Any] = field(default_factory=dict)
    fingerprint: str | None = None
    rule: str | None = None
    at: float = 0.0  # when the request was answered: a later success of the same request makes it expected


class PageMonitor:
    def __init__(self, page: Page, ctx: RunContext):
        self.page = page
        self.ctx = ctx
        self.pending: list[Finding] = []
        self.held: list[Finding] = []  # refused form requests waiting for the next check (flush, judge_held)
        self.muted = False
        self.requests: list[tuple[str, str]] = []  # (method, url) of non-GET requests, for form checks
        self.page_errors = 0
        self.app_errors: list[str] = []  # uncaught exceptions from the code under test (not third-party scripts)
        # Uncaught exceptions whose owner is unclear (another plugin's folder with no scope.scripts declared, or
        # inline code right after LeanQA blocked a request): reported as issues, but they never stop a scenario.
        self.soft_errors: list[str] = []
        self.server_errors = 0
        self.client_errors = 0  # non-GET requests the server refused (4xx), e.g. a form it rejected
        self.denied: dict[str, list[str]] = {}  # origin -> API endpoints refused while signed in
        self.quiet_origins: set[str] = set()  # redirect targets already reported by the crawler
        # What became of each submission (a non-GET request, followed through its redirects): the form checks judge
        # "accepted" from this, not from the page alone.
        self.submissions: list[dict[str, Any]] = []
        self.rate_limits: dict[str, dict[str, float]] = {}  # "POST /path" -> {"limit", "remaining", "at"}
        self._tasks: set[asyncio.Future[Any]] = set()
        self.remeasuring = 0  # slow API calls being asked again right now (checks.api): settle waits for them
        self._writes: dict[Request, dict[str, Any]] = {}  # write requests waiting for their answer
        self._handlers = {
            "console": self._on_console, "pageerror": self._on_page_error, "response": self._on_response,
            "requestfailed": self._on_request_failed, "request": self._on_request, "crash": self._on_crash,
        }
        from .realtime import RealtimeWatch  # the page's own WebSockets (realtime.py)

        self._handlers["websocket"] = RealtimeWatch(self).on_websocket
        for event, handler in self._handlers.items():
            page.on(event, handler)  # type: ignore[call-overload]
        NetWatch.of(page)  # counts requests in flight from the start, so fields and forms can wait for theirs

    def detach(self) -> None:
        """Stop listening: the tab is reused by the next scenario, which brings its own monitor."""
        self.ctx.console_flush()
        for event, handler in self._handlers.items():
            try:
                self.page.remove_listener(event, handler)
            except Exception:
                pass

    def _add(self, finding: Finding) -> None:
        source = str(finding.details.get("source") or finding.details.get("resource") or "")
        stack = finding.details.pop("stack_urls", None)
        if finding.details.pop("force_third_party", False):
            third = True
        elif stack is not None or (finding.kind == "console" and self.ctx.scope_scripts):
            # An exception or a console error: whose script threw or logged it.
            third = self.ctx.third_party_stack(stack if stack is not None else [source])
        elif finding.details.get("resource_type") in ("xhr", "fetch") and self.ctx.same_origin(source):
            third = False  # the app's own API (a plugin's REST route is not under its scripts' folder)
        else:
            third = bool(source) and self.ctx.third_party(source)
        if third:
            source = source or (stack[0] if stack else "") or "inline script"
            # Another plugin's, a tracker's or a CDN's problem: grouped per source, kept out of the default report
            # and of the pass/fail decision.
            root = source_root(source) if source.startswith("http") else "inline or unknown script"
            finding.details["third_party"] = True
            finding.details["source_root"] = root
            finding.rule = f"third-party:{finding.kind}:{root}"
            inferred = self.ctx.inferred_scope
            if inferred and plugin_folder(source):
                # No scope.scripts: the plugin under test is known from its code, and this script is not in it.
                finding.details["scope_inferred"] = inferred
                finding.description += (f"\n\nscope.scripts is empty, so LeanQA took the plugin under test from its "
                                        f"code ({inferred}); this script is outside it. Set scope.scripts in "
                                        "leanqa.yml to decide yourself.")
                self.ctx.log(f"third party by the inferred scope {inferred}: {root}")
        if self.ctx.action:
            finding.details.setdefault("after_action", self.ctx.action)
            if not finding.description.endswith(self.ctx.action):
                finding.description += f"\n\nIt happened after clicking {self.ctx.action}."
        self.pending.append(finding)

    # --- event handlers ---------------------------------------------------
    def _on_request(self, request: Request) -> None:
        if request.resource_type in ("document", "xhr", "fetch"):
            self.ctx.recent_requests.append(f"{request.method} {request.url}")
        if request.method != "GET":
            self.requests.append((request.method, request.url))
        if request.method in WRITE_METHODS and self.ctx.same_origin(request.url) and len(self.ctx.writes) < MAX_WRITES:
            # Anything that may have changed the app's data is listed in the report, with what sent it.
            signin, beacon = write_kind(self.ctx, request.url, request.resource_type)
            entry = {"method": request.method, "url": request.url[:300], "path": urlsplit(request.url).path,
                     "status": None, "scenario": self.ctx.scenario, "role": self.ctx.role or "",
                     "action": self.ctx.action or self.ctx.current_step or "",
                     "signin": signin, "at": round(time.time(), 3)}
            # An analytics beacon (sendBeacon, a ping, a keepalive post to /trail or /collect) records a visit,
            # it changes no data: listed apart (round 14: /trail beacons were counted as writes).
            entry["beacon"] = beacon
            if not self.ctx.exploring_click and not self.ctx.action:
                # The page sent it by itself, no click of LeanQA's behind it (a read done with POST): the write
                # filter of an unapproved run lets this method and path through later (round 18).
                self.ctx.own_writes.add((request.method, entry["path"]))
            # Sent by a signed-out visitor (a chat started, a cart filled): public, nobody's account was used.
            entry["public"] = (not entry["signin"] and not entry["beacon"] and not self.ctx.signed_in
                               and not self.ctx.role)
            self.ctx.writes.append(entry)
            self._writes[request] = entry

    def _record_console(self, level: str, text: str, location: dict[str, Any]) -> None:
        """Keep the message in the run's console.jsonl (before any filter below: what is not an issue is kept too)."""
        line = location.get("lineNumber")  # the browser counts lines from 0
        where = f"{location['url']}:{line + 1 if isinstance(line, int) else ''}" if location.get("url") else ""
        self.ctx.console_record(level, text, self.page.url, where)

    def _on_console(self, message: ConsoleMessage) -> None:
        if self.muted:
            return
        try:
            kind = message.type
            if kind == "error" or (kind not in CONSOLE_SKIPPED and self.ctx.console_mode() == "all"):
                self._record_console(kind, message.text, message.location or {})
        except Exception:  # keeping the record never changes what the monitor does
            pass
        if message.type != "error":
            return
        text = message.text.strip()
        if not text or text.startswith("Failed to load resource"):  # reported through the network check
            return
        location = message.location or {}
        if not self.ctx.signed_in and SIGNED_OUT.search(text):
            # The app logs that the visitor is not signed in: the same as an API answering 401 before signing in.
            origin = _origin(self.page.url)
            self._add(Finding(
                "console", "info", f"The app logs errors for visitors who are not signed in ({origin})",
                "Before signing in, the page wrote an error to the console because the visitor is not "
                f"authenticated. Expected for protected data; consider handling it quietly.\n\nFirst: {text[:400]}",
                self.page.url, {"source": location.get("url", "")}, fingerprint=f"console-signed-out|{origin}",
            ))
            return
        self._add(Finding(
            "console", "medium", f"Console error: {text[:140]}", text, self.page.url,
            {"source": location.get("url", ""), "line": location.get("lineNumber")},
            fingerprint=f"console|{text[:200]}",
        ))

    def _on_page_error(self, error: Exception) -> None:
        self.page_errors += 1
        if self.muted:
            return
        text = str(error)
        stack = str(getattr(error, "stack", "") or "")
        try:
            self.ctx.console_record("pageerror", stack or text, self.page.url, script_of(stack))
        except Exception:
            pass
        first = text.splitlines()[0] if text else "Unknown error"
        source = script_of(stack)
        urls = scripts_of(stack)
        guard = self.ctx.guard
        cause = guard.cause_note(self.page.url) if guard is not None else ""
        third = self.ctx.third_party_stack(urls)
        soft, forced, notes = False, False, []
        thrower = next((u for u in urls if u.startswith(("http://", "https://"))), "")
        plugin = plugin_folder(thrower) if thrower and not self.ctx.scope_scripts else ""
        if not third and plugin:
            # A plugin's script, and the project never said which plugins are its own: one whose outside script
            # was blocked here is another plugin's tracker; otherwise it is reported but does not stop the steps.
            if cause:
                third = forced = True
            else:
                soft = True
                notes.append(f"The script is in {plugin}. No scope.scripts is declared, so LeanQA cannot tell "
                             f"whether that plugin is under test; the scenario went on. Set scope.scripts in "
                             f"leanqa.yml (e.g. [{plugin}/] for yours) to decide.")
        elif not third and not thrower and cause:
            soft = True  # inline code (a pixel's loader) that failed once its outside script was blocked
        if cause:
            notes.insert(0, cause[0].upper() + cause[1:] + ".")
        if not third:
            hint = f" ({cause.split(';')[0]})" if cause else ""
            (self.soft_errors if soft else self.app_errors).append(first[:300] + hint)
        self._add(Finding(
            "console", "high", f"Uncaught JavaScript exception: {first[:140]}",
            f"The page threw an exception that nothing caught.\n\n{(stack or text)[:2500]}"
            + "".join(f"\n\n{n}" for n in notes), self.page.url,
            {**({"source": source} if source else {}), "stack_urls": urls, "scripts": urls[:5],
             **({"force_third_party": True} if forced else {}), **({"soft": True} if soft else {}),
             **({"blocked_cause": cause.split(";")[0]} if cause else {})},
            fingerprint=f"pageerror|{first[:200]}",
        ))

    def _on_response(self, response: Response) -> None:
        request = response.request
        status = response.status
        write = self._writes.pop(request, None)
        if write is not None:
            write["status"] = status
        if request.resource_type == "document" and request.frame == self.page.main_frame:
            try:
                self.ctx.main_headers[response.url] = {k.lower(): v for k, v in response.headers.items()}
            except Exception:
                pass
        if status >= 500:
            self.server_errors += 1
        elif status >= 400 and request.method != "GET":
            self.client_errors += 1
        self._track_submission(request, response, status)
        try:
            from .api import ApiChecks

            task = ApiChecks.of(self.ctx).observe(self, request, response)
        except Exception:
            task = None
        if task is not None:
            self._tasks.add(task)
            task.add_done_callback(lambda t: (self._tasks.discard(t), t.exception() if not t.cancelled() else None))
        if status < 400 and self._signed_in() and request.resource_type in ("xhr", "fetch"):
            self.ctx.api_ok_sections.add(_section(self.page.url))
            if "authorization" in request.headers:
                self.ctx.api_bearer = True  # the app sends its session as a token header
        if request.resource_type in ("document", "xhr", "fetch"):
            if status < 400:
                self.ctx.answered_ok.add((request.method, urlsplit(response.url).path or "/"))
                if (not self.ctx.signed_in or self.ctx.signed_out_scenario) and request.resource_type != "document":
                    self.ctx.called_signed_out.add(urlsplit(response.url).path or "/")
            self.ctx.responses.append({"method": request.method, "url": response.url, "status": status,
                                       "path": urlsplit(response.url).path or "/", "t": time.time()})
        if status < 400 or any(noise in response.url for noise in NOISE):
            return
        if any(request_matches(e, request.method, response.url, status) for e in self.ctx.expected_requests):
            return  # the scenario declared this answer (expect_request): it is the expected result
        if self.ctx.spec is not None and any(request_matches(e.model_dump(), request.method, response.url, status)
                                             for e in self.ctx.spec.network.expected):
            return  # the project declared this answer (network.expected): the app gives it on purpose
        if request.resource_type == "document" and request.frame == self.page.main_frame and \
                status in self.ctx.expected_status.get(url_key(response.url), ()):
            return  # the scenario said this page must answer with this status (goto expect_status)
        if self.ctx.opening and request.resource_type == "document" and request.frame == self.page.main_frame \
                and status in GATEWAY_STATUSES:
            self.ctx.log(f"HTTP {status} from a gateway on {_short(response.url)} while opening it: retried by the "
                         "step, not an app issue")
            return
        rtype = request.resource_type
        retry_after = None
        try:
            retry_after = response.headers.get("retry-after")
        except Exception:
            pass
        if status == 429 or (status == 503 and retry_after):
            # Too many requests: the test is going too fast. Not a defect of the page; slow down instead.
            try:
                answered = dict(response.headers)
            except Exception:
                answered = {}
            self.ctx.throttled(response.url, status, retry_after, answered)
            if retry_after:
                self._long_wait(retry_after, response.url)
            elif rtype in ("xhr", "fetch"):
                task = asyncio.ensure_future(self._retry_from_body(response))
                task.add_done_callback(lambda t: t.exception())
            return
        if self.muted:
            return
        if self.ctx.testing_form and status in (400, 409, 422) and request.method != "GET":
            return  # the app rejected values LeanQA submitted on purpose: the form checks judge the answer
        if status >= 500:
            severity = "high"
            title = f"Server error {status} on {request.method} {_short(response.url)}"
        elif rtype == "image":
            self._add(Finding(
                "image", "medium", f"Broken image ({status}): {_short(response.url)}",
                f"The image request returned HTTP {status}.", self.page.url,
                {"resource": response.url, "status": status}, fingerprint=f"image|{response.url}",
            ))
            return
        elif status in (401, 403) and rtype in ("xhr", "fetch") and not self._signed_in():
            # Expected for a visitor who is not signed in: one finding for the whole API, not one per endpoint.
            origin = _origin(response.url)
            self._add_answer(request, response, Finding(
                "network", "info", f"API requests are refused without signing in ({origin})",
                f"Pages call the API before anyone has signed in and get HTTP {status}. This is expected for "
                "protected data; if these pages should not call it at all for visitors, check them.\n\n"
                f"First refused request: {request.method} {response.url}",
                self.page.url, {"resource": response.url, "status": status, "method": request.method},
                fingerprint=f"denied|{origin}",
            ))
            return
        elif (status in (401, 403) and rtype in ("xhr", "fetch") and self.ctx.api_ok_sections
              and (_section(self.page.url) not in self.ctx.api_ok_sections
                   or (self.ctx.api_bearer and "authorization" not in request.headers))):
            # The session works elsewhere (another part of the site), but this section never accepted it, or does not
            # even send it: a separate area with its own sign-in or role (an admin or partner panel), not a session
            # that failed.
            section = _section(self.page.url)
            self._add_answer(request, response, Finding(
                "network", "info", f"The signed-in account cannot use /{section}",
                f"API calls made from the other parts of the site work with the session, but /{section} answers "
                f"HTTP {status} (first: {request.method} {response.url.split('?')[0]}). It is probably a separate "
                "area with its own sign-in or role; its pages were tested without their data. To test it, add an "
                "account for it in the project's settings.",
                self.page.url, {"resource": response.url, "status": status, "method": request.method},
                fingerprint=f"denied-section|{_origin(response.url)}|{section}",
            ))
            return
        elif status in (401, 403) and rtype in ("xhr", "fetch") and not (
                status == 403 and _section(self.page.url) in self.ctx.api_ok_sections):
            # (A 403 where the session already works is one resource this account may not use: reported below,
            # per endpoint, not as a refused session.)
            # Signed in, yet the API refuses: almost always one cause (the session is not sent or not accepted),
            # so one finding for the API with the endpoints listed, not one issue per endpoint.
            origin = _origin(response.url)
            endpoint = f"{request.method} {response.url.split('?')[0]}"
            self.denied.setdefault(origin, [])
            if endpoint not in self.denied[origin]:
                self.denied[origin].append(endpoint)
            listing = "\n".join(f"- {e}" for e in self.denied[origin][:40])
            finding = Finding(
                "network", "medium", f"The API refuses the signed-in session ({origin})",
                f"{self._who_signed_in()} signed in, but requests to the API still get HTTP {status}. Usually the "
                "session token is not sent, has expired, or belongs to an account without access. Pages that depend "
                f"on this data were tested without it.\n\n{ENDPOINTS_HEAD}{listing}",
                self.page.url, {"resource": response.url, "status": status, "endpoints": self.denied[origin]},
                fingerprint=f"denied-signed|{origin}",
            )
            self._add_answer(request, response, finding)
            if status == 401:
                task = asyncio.ensure_future(self._cookie_refused(finding, request, origin, listing))
                self._tasks.add(task)
                task.add_done_callback(lambda t: (self._tasks.discard(t), t.exception() if not t.cancelled() else None))
            self.ctx.notice(
                "api-refuses-session", "Signed in, but the API still refuses the requests",
                f"After signing in, {origin} answers HTTP {status} (first: {endpoint}). Either the sign-in did not "
                "really succeed or the session is not accepted, so pages were tested without their data. Check "
                "the sign-in details in the project's settings, or add sign-in steps.",
                url=self.page.url,
            )
            return
        elif status in (401, 403):
            severity, title = "low", f"Request denied ({status}): {request.method} {_short(response.url)}"
        elif status == 404 and request.method == "GET" and rtype in ("xhr", "fetch") and _is_json(response):
            # An API that answers "not found" with a JSON body usually means "nothing there" (an empty state),
            # not a broken address.
            path = urlsplit(response.url).path or "/"
            self._add_answer(request, response, Finding(
                "network", "low", f"API answers 404 with JSON: GET {_short(response.url)}",
                f"GET {response.url} returned HTTP 404 with a JSON body. Many APIs use this for an empty state "
                "(\"nothing pending\"); if so, declare it in the project file so it is not reported again:\n"
                f"  network: {{expected: [{{path: {path}, status: 404}}]}}\n"
                "(or answer 200 with an empty result, which is what clients expect).",
                self.page.url, {"resource": response.url, "status": status, "method": request.method,
                                "resource_type": rtype},
                fingerprint=f"network|GET|404|{response.url.split('?')[0]}",
            ))
            return
        elif rtype in DOC_TYPES or rtype in ("font", "media"):
            severity, title = "medium", f"Request failed ({status}): {request.method} {_short(response.url)}"
        else:
            severity, title = "low", f"Request failed ({status}): {request.method} {_short(response.url)}"
        main_document = rtype == "document" and request.frame == self.page.main_frame
        # A form's request refused with a validation status may be what the scenario checks next (the error text).
        validation = status in (400, 409, 422) and request.method != "GET" and rtype in ("xhr", "fetch", "document")
        # A refused change may be sent again (after a confirmation, a fix of the values): wait to see.
        retryable = 400 <= status < 500 and request.method != "GET" and rtype in ("xhr", "fetch")
        fingerprint = f"network|{request.method}|{status}|{response.url.split('?')[0]}"
        if main_document and status < 500:
            fingerprint = f"link|{url_key(response.url)}"  # same finding as the broken-link check
        finding = Finding(
            "network", severity, title,
            f"{request.method} {response.url} returned HTTP {status} ({rtype}).",
            response.url if main_document else self.page.url,
            {"resource": response.url, "status": status, "method": request.method, "resource_type": rtype,
             **({"validation_answer": True} if validation else {}),
             **({"retryable": True, "after_step": self.ctx._step_label()} if retryable or validation else {})},
            fingerprint=fingerprint, at=time.time(),
        )
        self._add(finding)
        if rtype in ("document", "xhr", "fetch"):
            self._read_body(finding, request, response)

    def _signed_in(self) -> bool:
        """Signed in by LeanQA or by the scenario's own steps: either way the API is called with a session."""
        if self.ctx.signed_in or self.ctx.scenario_signed_in:
            return True
        # The scenario typed a password and the app has left the sign-in page: the page it landed on calls the
        # API at once, before the step that submitted the form has returned.
        from ..auth import SIGNIN_PATH

        return bool(self.ctx.password_filled and not SIGNIN_PATH.search(urlsplit(self.page.url).path))

    def _who_signed_in(self) -> str:
        return "LeanQA" if self.ctx.signed_in else "The scenario"

    async def _cookie_refused(self, finding: Finding, request: Request, origin: str, listing: str) -> None:
        """A 401 while signed in, to a request that did carry the cookies: the sign-in worked for the pages, and the
        API does not take its session. One cause, in the app's configuration, so it is said as that (and high: every
        page shows no data). Without cookies on the request, the finding says they were not sent."""
        try:
            sent = {k.lower() for k in await request.all_headers()}
        except Exception:
            return
        if "cookie" not in sent:
            finding.description += ("\n\nThe refused request carried no Cookie header: the browser did not send the "
                                    "session to this address (another host or port than the page's, a cookie Domain "
                                    "or SameSite that excludes it, or a request made without credentials).")
            return
        cross = origin != _origin(self.page.url)
        kept = finding.description.split(listing, 1)[1] if listing and listing in finding.description else ""
        finding.severity = "high"
        finding.title = f"The API does not accept the session cookie ({origin})"
        finding.fingerprint = f"denied-cookie|{origin}"
        finding.details["cookie_sent"] = True
        finding.description = (
            f"{self._who_signed_in()} signed in and the pages open, but the API answers HTTP 401 to requests that "
            "carry the session cookie. The session exists; the API does not treat these requests as signed in. "
            "Check, in this order: the API's list of first-party (stateful) domains includes the exact host and "
            "port the pages are served from (Laravel Sanctum: SANCTUM_STATEFUL_DOMAINS, and SESSION_DOMAIN); the "
            "API routes run the session/cookie middleware; "
            + ("CORS allows credentials for the page's origin (Access-Control-Allow-Credentials: true and that "
               "origin, not *); " if cross else "the requests send the headers the API expects (Origin or Referer, "
               "X-XSRF-TOKEN); ")
            + "the session cookie's Domain, Secure and SameSite fit this address. Pages that depend on this data "
            f"were tested without it.\n\n{ENDPOINTS_HEAD}{listing}{kept}")

    def _add_answer(self, request: Request, response: Response, finding: Finding) -> None:
        """Add a finding about a refused answer, with what the server said in it."""
        self._add(finding)
        self._read_body(finding, request, response)

    def _read_body(self, finding: Finding, request: Request, response: Response) -> None:
        """Attach what the server said (the first 2 KB of the body) and which fields were sent (names only) to a
        refused request's finding. Read in a task: flush() waits for it before storing the finding."""
        keys = request_keys(request)
        if keys:
            finding.details["request_keys"] = keys
            finding.description += f"\n\nSent fields: {', '.join(keys)}"
        task = asyncio.ensure_future(self._attach_body(finding, response))
        self._tasks.add(task)
        task.add_done_callback(lambda t: (self._tasks.discard(t), t.exception() if not t.cancelled() else None))

    async def _attach_body(self, finding: Finding, response: Response) -> None:
        try:
            raw = await response.body()
        except Exception:
            return
        text = raw[:BODY_BYTES].decode("utf-8", errors="replace").strip() if raw else ""
        if not text:
            return
        cut = len(raw) > BODY_BYTES
        finding.details["response_body"] = text
        if cut:
            finding.details["response_body_truncated"] = True
        finding.description += "\n\nResponse body (first 2 KB):\n" + text + ("\n…" if cut else "")
        self.ctx.response_bodies[(finding.details.get("method"), str(finding.details.get("resource")))] = text

    async def _retry_from_body(self, response: Response) -> None:
        """Many APIs say how long to wait in the JSON body (``retry_after``) rather than in a header."""
        try:
            data = await response.json()
        except Exception:
            return
        found = _find_retry(data)
        if found is not None:
            self._long_wait(str(found), response.url)

    def _long_wait(self, value: str, url: str) -> None:
        try:
            seconds = float(value)
        except ValueError:
            return
        if seconds > self.ctx.throttle_wait_s:
            self.ctx.throttle_wait_s = seconds
            self.ctx.throttle_url = url

    def _on_request_failed(self, request: Request) -> None:
        if self.muted:
            return
        reason = request.failure or ""
        if "ERR_ABORTED" in reason or "NS_BINDING_ABORTED" in reason:  # navigation cancelled the request
            return
        if self.ctx.guard is not None and self.ctx.guard.is_blocked_failure(request.url, reason):
            return  # stopped on purpose (outside the machine): listed in the report, not a defect
        if f"{request.method} {request.url}" in self.ctx.held_requests:
            return  # a write held back on an unapproved run (round 18): listed under writes.blocked, not a defect
        if any(noise in request.url for noise in NOISE) or request.url.startswith(("data:", "blob:", "chrome-extension:")):
            return
        rtype = request.resource_type
        # Kept for expect_no_failures: a request that got no answer at all is a failure of its address.
        self.ctx.failed_requests.append({"method": request.method, "url": request.url, "reason": reason[:120],
                                         "at": time.time()})
        first = request
        while first.redirected_from is not None:
            first = first.redirected_from
        if any(code in reason for code in UNREACHABLE) and first is not request \
                and _origin(first.url) != _origin(request.url) and self.ctx.same_origin(first.url):
            # The app's own address redirected somewhere that does not answer (often a web server that drops the
            # port, e.g. nginx adding a trailing slash): the redirect is the defect, not a server that is down.
            self._add(Finding(
                "network", "medium", f"A redirect leads to an address that does not answer: {_short(first.url)}",
                f"{first.url} redirects to {request.url}, where nothing answers ({reason}). The redirect probably "
                "uses the wrong host or drops the port (for nginx: `absolute_redirect off;` or "
                "`port_in_redirect on;` behind a proxy). Visitors who open the first address get an error page.",
                first.url, {"resource": first.url, "redirect_to": request.url, "reason": reason, "resource_type": rtype},
                fingerprint=f"badredirect|{first.url.split('?')[0]}",
            ))
            return
        if any(code in reason for code in UNREACHABLE) and _origin(request.url) in self.quiet_origins:
            return  # already reported as a redirect of the app's own address
        if any(code in reason for code in UNREACHABLE):
            # A whole server is down (e.g. Vite's dev server): one finding for the server, not one per file.
            origin = _origin(request.url)
            critical = rtype in ("script", "stylesheet")
            self._add(Finding(
                "network", "high" if critical else "medium", f"Server not reachable: {origin}",
                f"Requests to {origin} fail with {reason}. Nothing answers there"
                + (", so the page's scripts or styles never load and it cannot render." if critical else ".")
                + f"\n\nFirst failed request: {request.method} {request.url}",
                self.page.url, {"resource": request.url, "reason": reason, "resource_type": rtype, "origin": origin},
                fingerprint=f"netdown|{origin}",
            ))
            return
        self._add(Finding(
            "network", "medium", f"Request could not complete: {_short(request.url)}",
            f"{request.method} {request.url} failed: {reason or 'unknown reason'}.", self.page.url,
            {"resource": request.url, "reason": reason, "resource_type": rtype},
            fingerprint=f"netfail|{request.url.split('?')[0]}",
        ))

    def _on_crash(self, _page: Page) -> None:
        self._add(Finding("console", "critical", "The page crashed", "The browser tab crashed.", self.page.url))

    # --- API --------------------------------------------------------------
    def mark(self) -> tuple[int, int, int, int, int]:
        """A snapshot used to see what happened during a block of actions."""
        return len(self.requests), self.page_errors, self.server_errors, self.client_errors, len(self.submissions)

    def since(self, mark: tuple[int, ...]) -> dict[str, Any]:
        submissions = self.submissions[mark[4]:] if len(mark) > 4 else []
        return {
            "requests": self.requests[mark[0]:],
            "page_errors": self.page_errors - mark[1],
            "server_errors": self.server_errors - mark[2],
            "client_errors": self.client_errors - (mark[3] if len(mark) > 3 else 0),
            "submissions": submissions,
            # The app said "too many requests": nothing can be concluded about the values sent.
            "throttled": any(s["status"] == 429 or (s["status"] == 503 and s.get("retry_after")) for s in submissions),
            # The server refused what was sent: an error status, or validation errors in an Inertia answer.
            "refused": any(400 <= s["status"] != 429 or s.get("errors") for s in submissions),
        }

    async def settle(self, timeout: float = 3.0) -> None:
        """Wait for answers still being read (an Inertia response's validation errors)."""
        pending = [t for t in self._tasks if not t.done()]
        if pending:
            if self.remeasuring:
                # A slow call is being asked again before it is filed (round 18): its finding belongs to this
                # scenario, so wait out the asks (they stop at their cap) instead of losing it.
                timeout = max(timeout, 6.0)
                self.ctx.log(f"waiting up to {timeout:g}s for {self.remeasuring} slow API call(s) being measured again")
            await asyncio.wait(pending, timeout=timeout)

    def _track_submission(self, request: Request, response: Response, status: int) -> None:
        first = request
        while first.redirected_from is not None:
            first = first.redirected_from
        if first.method == "GET" or request.resource_type not in ("document", "xhr", "fetch"):
            return
        try:
            headers = {k.lower(): v for k, v in response.headers.items()}
        except Exception:
            headers = {}
        endpoint = f"{first.method} {first.url.split('?')[0]}"
        entry: dict[str, Any] = {"endpoint": endpoint, "status": status, "url": response.url}
        if headers.get("retry-after"):
            entry["retry_after"] = headers["retry-after"]
        if 300 <= status < 400:
            entry["location"] = headers.get("location", "")
        if "x-ratelimit-remaining" in headers or "x-ratelimit-limit" in headers:
            import time

            try:
                self.rate_limits[endpoint] = {"limit": float(headers.get("x-ratelimit-limit") or 0),
                                              "remaining": float(headers.get("x-ratelimit-remaining") or 0),
                                              "at": time.time()}
            except ValueError:
                pass
        self.submissions.append(entry)
        if status < 300 and (headers.get("x-inertia") or "json" in headers.get("content-type", "")):
            task = asyncio.ensure_future(self._validation_errors(response, entry))
            self._tasks.add(task)
            task.add_done_callback(lambda t: (self._tasks.discard(t), t.exception() if not t.cancelled() else None))

    async def _validation_errors(self, response: Response, entry: dict[str, Any]) -> None:
        """Server-side validation errors in the answer: Inertia's ``props.errors`` or a 2xx JSON ``errors``."""
        try:
            data = await response.json()
        except Exception:
            return
        if not isinstance(data, dict):
            return
        props = data.get("props") if isinstance(data.get("props"), dict) else {}
        errors = props.get("errors") if props else data.get("errors")
        if isinstance(errors, dict):
            bags = [v for v in errors.values() if isinstance(v, dict)]  # named error bags
            flat = {k: v for k, v in errors.items() if not isinstance(v, dict)}
            for bag in bags:
                flat.update(bag)
            if flat:
                entry["errors"] = {str(k): str(v)[:200] for k, v in list(flat.items())[:10]}

    async def flush(self, hold_validation: bool = False) -> int:
        """Turn the findings so far into issues. With ``hold_validation``, a refused change (a 4xx answer to a
        request that is not GET) is kept back: a later check may show it was the expected answer, or the same
        request may be sent again and succeed (see judge_held)."""
        await self.settle()  # API answers still being read add their findings first
        findings, self.pending = self.pending, []
        if hold_validation:
            self.held += [f for f in findings if f.details.get("retryable")]
            findings = [f for f in findings if not f.details.get("retryable")]
        return await self._store(findings)

    def _retried(self, finding: Finding) -> bool:
        """The same request (method and path) was answered with success after this refusal."""
        method = finding.details.get("method")
        path = urlsplit(str(finding.details.get("resource"))).path or "/"
        return any(r["method"] == method and r["path"] == path and r["status"] < 400 and r["t"] >= finding.at
                   for r in self.ctx.responses)

    async def judge_held(self, expected: bool, final: bool = True) -> list[str]:
        """Decide on the refusals held back. A refusal followed by a success of the same request (a confirm
        and retry) is dropped. ``expected``: a check passed after it, so a refused form (400/409/422) was the
        answer the scenario wanted, and is dropped too. The rest is stored when ``final`` (a failed step, the end
        of the scenario) and kept back otherwise. Returns what was dropped."""
        held, self.held = self.held, []
        dropped: list[str] = []
        store: list[Finding] = []
        for f in held:
            retried = self._retried(f)
            if retried or (expected and f.details.get("validation_answer")):
                dropped.append(f"{f.details.get('method')} {urlsplit(str(f.details.get('resource'))).path} "
                               f"answered {f.details.get('status')}" + (", then succeeded when sent again"
                                                                         if retried else ""))
            elif final:
                store.append(f)
            else:
                self.held.append(f)
        await self._store(store)
        return dropped

    async def _store(self, findings: list[Finding]) -> int:
        added = 0
        for finding in findings:
            issue = await self.ctx.add_issue(
                finding.kind, finding.severity, finding.title, finding.description,
                url=finding.url, page=self.page, details=finding.details, fingerprint=finding.fingerprint,
                rule=finding.rule,
            )
            added += issue is not None
            if issue is None:
                self._list_more_endpoints(finding)
        return added

    def _list_more_endpoints(self, finding: Finding) -> None:
        """A refused-session finding is one issue per API, with the endpoints listed. When the issue was stored
        before every endpoint had answered (a check between two answers of the same page), the later finding is
        a duplicate and was dropped whole, so the issue named only the endpoints seen first. Add the new ones."""
        endpoints = finding.details.get("endpoints")
        known = self.ctx.issues.get(hashlib.sha1((finding.fingerprint or "").encode()).hexdigest()[:16])
        if not endpoints or not known or ENDPOINTS_HEAD not in known["description"]:
            return
        head, tail = known["description"].split(ENDPOINTS_HEAD, 1)
        listed = []
        for line in tail.splitlines():
            if not line.startswith("- "):
                break
            listed.append(line)
        rest = tail[len("\n".join(listed)):]
        more = [line for line in (self.ctx.redact(f"- {e}") for e in endpoints[:40]) if line not in listed]
        if not more:
            return
        known["description"] = (head + ENDPOINTS_HEAD + "\n".join(listed + more) + rest)[:4000]
        known["details"]["endpoints"] = [line[2:] for line in listed + more]
        self.ctx.db.update("issues", known["id"], {"description": known["description"], "details": known["details"]})
        self.ctx.log(f"refused endpoints seen after the issue was stored were added to it: "
                     f"{', '.join(line[2:] for line in more)}")


def _is_json(response: Response) -> bool:
    try:
        return "json" in (response.headers.get("content-type") or "")
    except Exception:
        return False


BODY_BYTES = 2048


def request_keys(request: Request) -> list[str]:
    """The top-level field names a request sent (JSON or form body): names only, never the values."""
    try:
        data = request.post_data_json
    except Exception:
        data = None
    if isinstance(data, dict):
        return [str(k) for k in data][:40]
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return [str(k) for k in data[0]][:40]
    return []


BEACON_PATH = re.compile(r"(^|/)(trail|track(ing|er)?|collect|analytics|beacon|telemetry|pixel|stats?|"
                         r"metrics|event-log|rum|vitals)(/|$|\.)", re.I)


def request_matches(expected: dict[str, Any], method: str, url: str, status: int | None) -> bool:
    """A response matches an expect_request declaration: same path (a * matches any part), the method when given,
    and one of the statuses when given (``status`` None: any status)."""
    parts = urlsplit(url)
    path = parts.path or "/"
    want = str(expected.get("path") or "")
    wanted_url = urlsplit(want if want.startswith("http") else "http://x" + (want if want.startswith("/") else "/" + want))
    want_path = wanted_url.path or "/"
    if not (path.rstrip("/") == want_path.rstrip("/") or fnmatch.fnmatch(path, want_path)):
        return False
    if wanted_url.query:  # the parameters named must be sent (others may be too)
        sent = parse_qs(parts.query, keep_blank_values=True)
        for name, values in parse_qs(wanted_url.query, keep_blank_values=True).items():
            if not all(v in sent.get(name, []) or (v == "*" and name in sent) for v in values):
                return False
    if expected.get("method") and str(expected["method"]).upper() != method.upper():
        return False
    wanted = expected.get("status")
    if status is None or wanted is None:
        return True
    return status in (wanted if isinstance(wanted, list) else [wanted])


STACK_URL = re.compile(r"(https?://[^\s)\"']+?)(?::\d+){0,2}(?=[\s)\"']|$)")


def script_of(stack: str) -> str:
    """The address of the first script in a JavaScript stack trace (where the error was thrown)."""
    match = STACK_URL.search(stack or "")
    return match.group(1) if match else ""


def scripts_of(stack: str) -> list[str]:
    """Every script address in a JavaScript stack trace, in order, once each."""
    return list(dict.fromkeys(m.group(1) for m in STACK_URL.finditer(stack or "")))


def plugin_folder(url: str) -> str:
    """``/wp-content/plugins/<name>`` (or a theme or mu-plugin folder) of a script address, else ""."""
    match = re.match(r"(/wp-content/(?:plugins|themes|mu-plugins)/[^/]+)", urlsplit(url).path)
    return match.group(1) if match else ""


def source_root(url: str) -> str:
    """What a third-party finding is grouped by: a WordPress plugin or theme folder, else the host."""
    parts = urlsplit(url)
    match = re.match(r"(/wp-content/(?:plugins|themes|mu-plugins)/[^/]+)", parts.path)
    return f"{parts.netloc}{match.group(1)}" if match else parts.netloc


def _find_retry(data: Any, depth: int = 0) -> Any:
    """``retry_after`` (or ``retryAfter``) anywhere in a small JSON answer."""
    if depth > 3:
        return None
    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower().replace("_", "") in ("retryafter", "retryafterseconds") and isinstance(value, (int, float, str)):
                return value
        for value in data.values():
            found = _find_retry(value, depth + 1)
            if found is not None:
                return found
    return None


def _section(url: str) -> str:
    """The part of the site a page belongs to: the first segment of its path (``pwa``, ``admin``...)."""
    parts = [p for p in urlsplit(url).path.split("/") if p]
    return parts[0] if len(parts) > 1 else ""


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _short(url: str, limit: int = 90) -> str:
    return url if len(url) <= limit else url[: limit - 1] + "…"
