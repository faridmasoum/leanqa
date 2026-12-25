"""Backend checks on the app's own API, from the calls its pages make.

Passive (every same-origin XHR/fetch answer the browser receives, nothing extra is sent):
- a stack trace, SQL error or server path in the answer (it tells attackers how the server is built);
- secrets in a JSON answer (password hashes, private keys, card numbers);
- an answer that says it is JSON but is not;
- an error reported with HTTP 200 (clients that check the status miss it);
- slow answers.

Active and safe (GET only, read-only): a call made while signed in is repeated without the session (no cookies, no
Authorization header). When it still answers with the signed-in account's own data, anyone can read it.

Active with side effects, only with the user's consent to submit test data: a syntactically broken JSON body is sent
to each POST/PUT/PATCH endpoint the pages used. Broken JSON cannot create anything; a 5xx means the endpoint
crashes on bad input instead of answering 400.

At the end of the run, an OpenAPI/Swagger description (if the app serves one) is compared with what was called:
endpoints no page used are listed as untested, so the report never implies they were checked, and a few of the JSON
answers kept from the run are validated against the schema the description gives for them.

Also from the same calls: a GraphQL answer that reports errors with HTTP 200, one introspection read per GraphQL
endpoint (GET; a POST only when side effects were approved), a table of every endpoint's count, errors and timings
(``ApiChecks.summary``), and an issue for an endpoint that fails with a server error in a large share of its calls.
"""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from .. import hostload, sidefx
from ..context import url_pattern
from ..netlog import percentile

if TYPE_CHECKING:
    from playwright.async_api import Request, Response

    from ..context import RunContext
    from .monitor import PageMonitor

MAX_BODY = 2_000_000
SLOW_MS = (3000, 8000)  # low, medium
REMEASURE = 2  # how many more times a slow GET is asked before it is reported (the median of all decides)
# How long one of those asks may take. They only have to show whether the call is slow again, so they stop soon
# after the threshold and run side by side: the finding must not arrive after the scenario that caused it ended.
REMEASURE_CAP_MS = SLOW_MS[0] + 1000
MAX_REPLAYS = 15
MAX_MALFORMED = 10
LEAK = re.compile(
    r"Traceback \(most recent call last\)|\bat [\w$.]+\([\w$]+\.(java|kt|scala):\d+\)|SQLSTATE\[|You have an error in "
    r"your SQL syntax|syntax error at or near|\bORA-\d{5}\b|PDOException|ActiveRecord::\w+Error|django\.db\.\w+|"
    r"SequelizeDatabaseError|PrismaClient\w*Error|Stack trace:\s*\n\s*#0|\.php on line \d+|Fatal error: |"
    r"Exception in thread \"|(?:/var/www|/home/\w+|/usr/src/app|[A-Z]:\\\\(?:inetpub|Users))[/\\][\w./\\-]+\.\w{2,4}"
    r"|\n\s+at [\w.<>$]+ \((?:/|[A-Z]:\\)[^)]+:\d+:\d+\)",
)
SECRET_KEYS = re.compile(
    r"^(password|passwd|password_?hash|hashed_?password|pass_?hash|salt|secret_?key|private_?key|client_?secret|"
    r"card_?number|cvv|cvc|ssn|social_?security_?number|otp_?secret|two_?factor_?secret|remember_?token)$", re.I,
)
ERROR_BODY = re.compile(r'^\s*\{\s*"(error|errors|exception)"\s*:', re.I)
OPENAPI_PATHS = ("/openapi.json", "/swagger.json", "/api/openapi.json", "/api/swagger.json", "/v3/api-docs",
                 "/api-docs", "/api/docs/openapi.json", "/docs/openapi.json", "/api/schema/")
METHODS = ("get", "post", "put", "patch", "delete")

# --- schema validation -----------------------------------------------------------------------------------------
SCHEMA_SAMPLES = 3  # JSON answers kept per endpoint and status: enough to see a pattern, little memory
MAX_SCHEMA_BODY = 200_000  # a larger answer is not kept (the schema check would cost more than it tells)
MAX_VALIDATIONS = 150  # answers validated in one run
LISTED_ERRORS = 5  # wrong fields named in one issue
# Low: the description may be the stale side, and an extra or missing optional field breaks nothing by itself.
SCHEMA_SEVERITY = "low"

# --- GraphQL ---------------------------------------------------------------------------------------------------
GRAPHQL_PATH = re.compile(r"/graphql/?$", re.I)
GRAPHQL_DOCUMENT = re.compile(r"^\s*(\{|query\b|mutation\b|subscription\b|fragment\b)")
MAX_GRAPHQL_ENDPOINTS = 3
INTROSPECTION = "{__schema{queryType{name}}}"
# An open schema is a map of the API for anyone, but many public APIs publish it on purpose: low on a host that
# looks like a real site; on this machine or a private network it is the developer's own setup, so info.
INTROSPECTION_SEVERITY = {"public": "low", "local": "info"}
GRAPHQL_ERROR_SEVERITY = "low"  # the same as any other error reported with HTTP 200

# --- error rate ------------------------------------------------------------------------------------------------
# One failure in two calls is a trend; one in two hundred is noise, and a handful of calls says nothing. 4xx answers
# are counted in the table but never filed here: a 404 for a missing record or a 401 before sign-in is normal.
ERROR_RATE_MIN_CALLS = 5
ERROR_RATE_LEVELS = ((0.5, "medium"), (0.3, "low"))  # (share of calls answered with 5xx, severity)
TABLE_ROWS = 20
MAX_TIMES = 200  # timings kept per endpoint


class ApiChecks:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.endpoints: dict[str, dict[str, Any]] = {}  # "GET host/path/{id}" -> what was seen and checked
        self.replayed: set[str] = set()
        self.malformed: set[str] = set()
        self.reported: set[str] = set()
        self.graphql: dict[str, str] = {}  # GraphQL endpoint address -> the page that called it

    @staticmethod
    def of(ctx: RunContext) -> ApiChecks:
        if ctx.api_checks is None:
            ctx.api_checks = ApiChecks(ctx)
        return ctx.api_checks

    def enabled(self) -> bool:
        return self.ctx.wants("api") and self.ctx.option("check_api", True) is not False

    # --- passive ---------------------------------------------------------------------------------------------
    def observe(self, monitor: PageMonitor, request: Request, response: Response) -> asyncio.Future[Any] | None:
        """Called by the monitor for every answer; returns the inspection task for API calls of this app."""
        if request.resource_type not in ("xhr", "fetch") or not self.ctx.same_origin(response.url):
            return None
        if monitor.muted or not self.enabled():
            return None
        key = f"{request.method} {url_pattern(response.url.split('?')[0])}"
        entry = self.endpoints.setdefault(key, {"method": request.method, "url": response.url.split("?")[0],
                                                "statuses": [], "pages": [], "checks": set(), "count": 0,
                                                "errors_5xx": 0, "errors_4xx": 0, "times": [], "samples": {}})
        if response.status not in entry["statuses"]:
            entry["statuses"].append(response.status)
        entry["count"] += 1
        if response.status >= 500 and not _asks_to_wait(response):
            entry["errors_5xx"] += 1
        elif 400 <= response.status < 500 and response.status != 429:
            entry["errors_4xx"] += 1
        page_url = monitor.page.url
        if page_url not in entry["pages"] and len(entry["pages"]) < 5:
            entry["pages"].append(page_url)
        self.ctx.cover(page_url, "api")
        return asyncio.ensure_future(self._inspect(monitor, request, response, key, page_url))

    async def _inspect(self, monitor: PageMonitor, request: Request, response: Response, key: str,
                       page_url: str) -> None:
        from .monitor import Finding

        entry = self.endpoints[key]
        status = response.status
        try:
            headers = {k.lower(): v for k, v in response.headers.items()}
        except Exception:
            headers = {}
        if int(headers.get("content-length") or 0) > MAX_BODY:
            return
        try:
            body = (await response.body())[:MAX_BODY].decode("utf-8", "replace")
        except Exception:
            return  # redirects and aborted calls have no body
        entry["checks"].update({"leaks", "secrets", "json"})
        endpoint = f"{request.method} {response.url.split('?')[0]}"

        leak = LEAK.search(body)
        if leak and status != 429:
            snippet = body[max(0, leak.start() - 80): leak.end() + 200].strip()
            monitor.pending.append(Finding(
                "security", "medium", f"API answer reveals server internals: {endpoint[:110]}",
                f"The answer to {endpoint} (HTTP {status}) contains a stack trace, a database error or a server file "
                "path. It tells an attacker which software, queries and folders the server uses. Return a generic "
                f"error and log the detail on the server instead (turn off debug mode).\n\nExcerpt:\n{snippet[:600]}",
                page_url, {"resource": response.url, "status": status, "method": request.method, "endpoint": key},
                fingerprint=f"api|leak|{key}",
            ))

        content_type = headers.get("content-type", "")
        data: Any = None
        if "json" in content_type and body.strip():
            try:
                data = json.loads(body)
            except ValueError:
                monitor.pending.append(Finding(
                    "network", "medium", f"API answer is not valid JSON: {endpoint[:110]}",
                    f"{endpoint} says it answers JSON ({content_type}) but the body cannot be parsed, so the page's "
                    f"code that reads it fails. Start of the answer:\n{body[:300]}",
                    page_url, {"resource": response.url, "status": status, "endpoint": key},
                    fingerprint=f"api|badjson|{key}",
                ))
        if data is not None:
            self._keep_sample(entry, response.url, status, data, len(body))
            if _is_graphql(request, response.url):
                self._graphql_answer(monitor, request, response, key, endpoint, data, page_url)
            collect_names(data, self.ctx.data_names)
            found = _secret_fields(data)
            if found:
                monitor.pending.append(Finding(
                    "security", "high", f"API answer contains secrets: {endpoint[:110]}",
                    f"The JSON answer of {endpoint} includes {', '.join(sorted(found)[:6])}. Anyone who can open the "
                    "page can read them in the browser's network panel. Remove these fields from the response "
                    "(hide them in the model's serialisation).",
                    page_url, {"resource": response.url, "fields": sorted(found)[:20], "endpoint": key},
                    fingerprint=f"api|secret|{key}",
                ))
            if 200 <= status < 300 and _error_with_ok(data, body):
                monitor.pending.append(Finding(
                    "network", "low", f"API reports an error with HTTP {status}: {endpoint[:110]}",
                    f"{endpoint} answered HTTP {status} (success) with an error in the body. Clients, caches and "
                    "monitoring that look at the status miss the failure. Answer with a 4xx/5xx status.\n\n"
                    f"Answer: {body[:300]}",
                    page_url, {"resource": response.url, "status": status, "endpoint": key},
                    fingerprint=f"api|error200|{key}",
                ))

        await self._timing(monitor, request, response, key, endpoint, page_url)
        if request.method == "GET" and 200 <= status < 300 and data is not None:
            await self._replay_signed_out(monitor, request, response, key, endpoint, body, page_url)
        elif request.method in ("POST", "PUT", "PATCH") and status < 500:
            await self._malformed(monitor, request, key, endpoint, page_url)

    async def _timing(self, monitor: PageMonitor, request: Request, response: Response, key: str, endpoint: str,
                      page_url: str) -> None:
        from .monitor import Finding

        try:
            await asyncio.wait_for(response.finished(), 10)
            timing = request.timing
            took = timing.get("responseEnd", -1)
        except Exception:
            return
        if not took or took < 0:
            return
        times = self.endpoints[key].setdefault("times", [])
        if len(times) < MAX_TIMES:
            times.append(int(took))
        self.endpoints[key]["ms"] = max(self.endpoints[key].get("ms", 0), int(took))
        if took < SLOW_MS[0] or self.ctx.throttled_until > time.time():
            return
        # One call is one sample: a busy machine or a stall makes a call slow that answers fast the next time. A
        # slow read is asked again, and what is judged is the median; a write is never sent twice.
        samples = [int(took)]
        note = ""
        if request.method != "GET":
            note = " (measured once: a write is not sent again)"
            self.ctx.log(f"api: {endpoint} took {samples[0]}ms; not asked again, a write is not sent twice")
        else:
            monitor.remeasuring += 1  # flush waits a little longer for the finding (see PageMonitor.settle)
            try:
                again = await self._ask_again(monitor, request, response, endpoint)
            finally:
                monitor.remeasuring -= 1
            if again is None:
                note = " (could not be measured again)"
            else:
                samples += again
        typical = statistics.median_low(samples)
        if len(samples) > 1 and min(samples) >= SLOW_MS[0]:
            # Slow every time; the asks after the first stop at the cap, so the first one says how slow.
            typical = max(typical, samples[0])
        if typical < SLOW_MS[0]:
            self.ctx.log(f"api: {endpoint} took {samples[0]}ms once and "
                         f"{', '.join(f'{ms}' for ms in samples[1:])}ms when asked again: not filed")
            return
        severity = "medium" if typical >= SLOW_MS[1] else "low"
        details: dict[str, Any] = {"resource": response.url, "ms": typical, "endpoint": key, "samples": samples}
        text = (f"{endpoint} took {typical / 1000:.1f}s to answer. The page waits for it, so visitors see a spinner "
                "or an empty area. Check its queries (indexes, N+1) or cache the result.")
        if len(samples) > 1:
            text += f" Median of {len(samples)} calls ({', '.join(f'{ms}ms' for ms in samples)})."
        text += note
        host = hostload.note(self.ctx)
        if host is not None:
            details["host_load"] = host
            if host["busy"]:
                # The machine, not the app, may be what made it slow: information only.
                severity, details["busy_host"] = "info", True
                text += hostload.busy_sentence(host)
                self.ctx.log(f"api: {endpoint} filed as info: this machine was busy (load {host['load1']:g} on "
                             f"{host['cpus']} CPUs)")
                hostload.busy_notice(self.ctx)
        self.ctx.log(f"api: {endpoint} filed at {severity}: samples {', '.join(f'{ms}ms' for ms in samples)}")
        monitor.pending.append(Finding(
            "perf", severity, f"Slow API call ({typical / 1000:.1f}s): {endpoint[:110]}", text, page_url, details,
            fingerprint=f"api|slow|{key}",
        ))

    async def _ask_again(self, monitor: PageMonitor, request: Request, response: Response,
                         endpoint: str) -> list[int] | None:
        """The milliseconds of ``REMEASURE`` more GETs of the same address with the page's own headers (the browser
        context's request client carries its cookies). None when one cannot be timed: the first measure stands."""
        try:
            sent = await request.all_headers()
        except Exception:
            sent = dict(request.headers)
        headers = {k: v for k, v in sent.items()
                   if not k.startswith(":") and k.lower() not in ("host", "cookie", "content-length", "connection")}

        async def once() -> int | None:
            began = time.monotonic()
            try:
                answer = await monitor.page.context.request.get(response.url, headers=headers,
                                                                timeout=REMEASURE_CAP_MS)
                try:
                    await answer.body()
                    ok, status = answer.ok, answer.status
                finally:
                    await answer.dispose()
            except Exception as exc:
                if "timeout" in str(exc).lower():
                    return REMEASURE_CAP_MS  # still not answered at the cap: slow again
                self.ctx.log(f"api: {endpoint} could not be asked again ({str(exc).splitlines()[0][:160]}): the "
                             "first measure stands", "warning")
                return None
            if not ok:
                self.ctx.log(f"api: {endpoint} answered HTTP {status} when asked again: the first measure "
                             "stands", "warning")
                return None
            return int((time.monotonic() - began) * 1000)

        out = await asyncio.gather(*(once() for _ in range(REMEASURE)))
        return None if any(ms is None for ms in out) else [int(ms) for ms in out if ms is not None]

    # --- kept for the end of the run ----------------------------------------------------------------------------
    def _keep_sample(self, entry: dict[str, Any], url: str, status: int, data: Any, size: int) -> None:
        """Keep a few parsed JSON answers per endpoint and status: the description that says what they must look like
        is read at the end of the run, when the browser is gone."""
        if size > MAX_SCHEMA_BODY:
            return
        kept = entry.setdefault("samples", {}).setdefault(status, [])
        if len(kept) < SCHEMA_SAMPLES:
            kept.append((urlsplit(url).path, data))

    def _graphql_answer(self, monitor: PageMonitor, request: Request, response: Response, key: str, endpoint: str,
                        data: Any, page_url: str) -> None:
        from .monitor import Finding

        address = response.url.split("?")[0]
        if address not in self.graphql and len(self.graphql) < MAX_GRAPHQL_ENDPOINTS:
            self.graphql[address] = page_url
            self.ctx.log(f"api: {endpoint} is a GraphQL endpoint; its schema is asked for once at the end of the run")
        if response.status != 200:
            return
        parts = data if isinstance(data, list) else [data]  # a batch answers with a list
        failed = [p for p in parts[:20] if isinstance(p, dict) and isinstance(p.get("errors"), list) and p["errors"]]
        if not failed:
            return
        operation = _operation_name(request)
        first = failed[0]["errors"][0]
        message = str(first.get("message") if isinstance(first, dict) else first)[:300]
        empty = failed[0].get("data") in (None, {})
        self.ctx.log(f"api: {endpoint} ({operation}) answered HTTP 200 with {len(failed[0]['errors'])} GraphQL "
                     f"error(s){' and no data' if empty else ''}: filed")
        monitor.pending.append(Finding(
            "network", GRAPHQL_ERROR_SEVERITY, f"GraphQL reports an error with HTTP 200: {endpoint[:90]}",
            f"The GraphQL operation {operation} on {endpoint} answered HTTP 200 (success) with an errors list"
            f"{' and no data' if empty else ''}. Clients, caches and monitoring that look at the status miss the "
            f"failure. Answer with a 4xx/5xx status when the operation cannot run, or make sure the page shows "
            f"the error.\n\nFirst error: {message}",
            page_url, {"resource": response.url, "status": response.status, "endpoint": key, "operation": operation,
                       "errors": len(failed[0]["errors"])},
            fingerprint=f"api|graphql-errors|{key}|{operation}",
        ))

    # --- active, safe ----------------------------------------------------------------------------------------
    async def _replay_signed_out(self, monitor: PageMonitor, request: Request, response: Response, key: str,
                                 endpoint: str, body: str, page_url: str) -> None:
        """A GET made while signed in, repeated without the session. Reported only when the anonymous answer still
        contains the signed-in account's identifier: public data (a product list) is never reported."""
        from .monitor import Finding

        if not self.ctx.signed_in or key in self.replayed or len(self.replayed) >= MAX_REPLAYS:
            return
        identifier = _identifier(self.ctx)
        if not identifier or identifier.lower() not in body.lower():
            return
        try:
            sent = await request.all_headers()
        except Exception:
            sent = dict(request.headers)
        if not any(k.lower() in ("cookie", "authorization") for k in sent):
            return
        self.replayed.add(key)
        self.endpoints[key]["checks"].add("without sign-in")
        headers = {k: v for k, v in sent.items() if k.lower() not in ("cookie", "authorization", "x-xsrf-token",
                                                                      "x-csrf-token") and not k.startswith(":")}
        import httpx

        try:
            async with httpx.AsyncClient(verify=False, follow_redirects=False, timeout=10) as client:
                answer = await client.get(response.url, headers=headers)
        except Exception:
            return
        if answer.status_code < 300 and identifier.lower() in answer.text.lower():
            monitor.pending.append(Finding(
                "security", "high", f"API gives the account's data without signing in: {endpoint[:100]}",
                f"{endpoint} was called again with no cookie and no Authorization header, and it still answered "
                f"HTTP {answer.status_code} with the signed-in account's data (it contains {_mask(identifier)}). "
                "Anyone who knows the address can read it. Require authentication on this endpoint.",
                page_url, {"resource": response.url, "status": answer.status_code, "endpoint": key},
                fingerprint=f"api|noauth|{key}",
            ))

    # --- active, with consent ----------------------------------------------------------------------------------
    async def _malformed(self, monitor: PageMonitor, request: Request, key: str, endpoint: str,
                         page_url: str) -> None:
        from .monitor import Finding

        if key in self.malformed or len(self.malformed) >= MAX_MALFORMED or self.ctx.forms_allowed is not True:
            return
        content_type = (request.headers.get("content-type") or "").lower()
        if "json" not in content_type:
            return
        self.malformed.add(key)
        self.endpoints[key]["checks"].add("malformed body")
        try:
            headers = {k: v for k, v in (await request.all_headers()).items() if not k.startswith(":")
                       and k.lower() not in ("content-length", "host")}
            answer = await monitor.page.context.request.fetch(
                request.url, method=request.method, headers=headers, data='{"leanqa": ', timeout=10000,
                fail_on_status_code=False, max_redirects=0,
            )
            status = answer.status
            text = (await answer.text())[:400]
        except Exception:
            return
        if status >= 500:
            monitor.pending.append(Finding(
                "network", "high", f"API crashes on a malformed request (HTTP {status}): {endpoint[:100]}",
                f"{endpoint} was sent a broken JSON body (`{{\"leanqa\": `) and answered HTTP {status}. Bad input "
                "must be answered with 400, not a server error: a crash on input is often a way in for attacks "
                f"and fills the error logs.\n\nAnswer: {text}",
                page_url, {"resource": request.url, "status": status, "endpoint": key},
                fingerprint=f"api|malformed|{key}",
            ))

    # --- end of the run --------------------------------------------------------------------------------------
    async def finish(self) -> None:
        """What only the whole run can say: endpoints that fail often, open GraphQL introspection, the answers
        checked against the app's OpenAPI description (if it serves one), and the endpoints no page called."""
        ctx = self.ctx
        if not self.enabled() or not ctx.base_url.startswith("http"):
            return
        for step in (self._error_rates, self._introspection):
            try:
                await step()
            except Exception as exc:
                ctx.log(f"api: {step.__name__.strip('_')} stopped: {str(exc).splitlines()[0][:160]}", "warning")
        spec = await _openapi(ctx.base_url)
        if spec is None:
            ctx.log("api: no OpenAPI description found: the answers were not checked against a schema")
            return
        try:
            await self._validate(spec)
        except Exception as exc:
            ctx.log(f"api: the schema check stopped: {str(exc).splitlines()[0][:160]}", "warning")
        documented = _documented(spec)
        if not documented:
            return
        seen = {(e["method"], urlsplit(e["url"]).path) for e in self.endpoints.values()}
        untested = []
        for method, path in documented:
            pattern = re.compile("^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path)) + "/?$")
            if not any(m == method and pattern.match(p) for m, p in seen):
                untested.append(f"{method} {path}")
        ctx.api_untested = untested
        ctx.log(f"API description found: {len(documented)} endpoints documented, {len(documented) - len(untested)} "
                f"called by the pages that were opened, {len(untested)} not called (listed in the coverage)")

    async def _error_rates(self) -> None:
        """An endpoint that answers a server error in many of its calls, and succeeds in the others. One that never
        succeeds is already an issue of its own (the 5xx the monitor reports), so it is not filed twice."""
        for key, entry in self.endpoints.items():
            calls, bad = entry.get("count", 0), entry.get("errors_5xx", 0)
            if not bad:
                continue
            name = f"{entry.get('method', '')} {_template(key)}"
            if calls < ERROR_RATE_MIN_CALLS:
                self.ctx.log(f"api: {name} answered a server error in {bad} of {calls} calls: too few calls to judge "
                             f"(the rule needs {ERROR_RATE_MIN_CALLS}), not filed")
                continue
            rate = bad / calls
            severity = next((level for floor, level in ERROR_RATE_LEVELS if rate >= floor), None)
            if severity is None:
                self.ctx.log(f"api: {name} answered a server error in {bad} of {calls} calls ({rate:.0%}): below "
                             f"{ERROR_RATE_LEVELS[-1][0]:.0%}, not filed")
                continue
            if bad == calls:
                self.ctx.log(f"api: {name} failed in all {calls} calls: reported as a server error already")
                continue
            times = entry.get("times") or []
            page_url = (entry.get("pages") or [self.ctx.base_url])[0]
            self.ctx.log(f"api: {name} answered a server error in {bad} of {calls} calls ({rate:.0%}): filed at "
                         f"{severity}")
            await self.ctx.add_issue(
                "network", severity, f"API endpoint fails in many calls: {name}",
                f"{name} answered a server error (HTTP 5xx) in {bad} of {calls} calls ({rate:.0%}) and succeeded in "
                f"the others, so a page that uses it breaks every few visits. It is filed from {ERROR_RATE_MIN_CALLS} "
                f"calls when at least {ERROR_RATE_LEVELS[-1][0]:.0%} of them fail (an endpoint that always fails is "
                "reported as a server error). Look for a dependency that times out, a race, or one bad instance behind "
                "a load balancer.",
                url=page_url,
                details={"endpoint": key, "calls": calls, "errors_5xx": bad, "errors_4xx": entry.get("errors_4xx", 0),
                         "rate": round(rate, 2), "p50_ms": percentile(times, 50), "p95_ms": percentile(times, 95)},
                fingerprint=f"api|failrate|{key}",
            )

    async def _introspection(self) -> None:
        """Ask each GraphQL endpoint the pages used for its schema, once. A GET (``?query=``) is a plain read; a POST
        is sent only when side effects were approved, the same rule as every other request LeanQA makes that is not
        a GET."""
        import httpx

        ctx = self.ctx
        for address, page_url in list(self.graphql.items()):
            if not ctx.allowed(address):
                ctx.log(f"api: introspection of {address} skipped: the address is outside the allowed hosts")
                continue
            open_schema: bool | None = None
            via = "GET"
            try:
                async with httpx.AsyncClient(verify=False, follow_redirects=False, timeout=10) as client:
                    answer = await client.get(address, params={"query": INTROSPECTION},
                                              headers={"Accept": "application/json"})
                    open_schema = _introspection_verdict(answer)
                    if open_schema is None:
                        if not sidefx.approved(ctx):
                            ctx.log(f"api: {address} does not answer GET (HTTP {answer.status_code}); introspection "
                                    f"not sent as POST: {sidefx.NOT_APPROVED}")
                            continue
                        via = "POST"
                        answer = await client.post(address, json={"query": INTROSPECTION})
                        open_schema = _introspection_verdict(answer)
            except Exception as exc:
                ctx.log(f"api: introspection of {address} failed ({str(exc).splitlines()[0][:120]})", "warning")
                continue
            if not open_schema:
                ctx.log(f"api: {address} answered the introspection query by {via} without a schema: closed")
                continue
            where = "local" if _local_host(urlsplit(address).hostname or "") else "public"
            severity = INTROSPECTION_SEVERITY[where]
            ctx.log(f"api: {address} gave its schema to an introspection query by {via}: filed at {severity}")
            path = urlsplit(address).path or "/"
            await ctx.add_issue(
                "security", severity, f"GraphQL introspection is open: {path[:100]}",
                f"{address} answered an introspection query ({via}, no cookie, no sign-in) with its schema. Anyone "
                "can list every type, field and argument, which saves an attacker the guesswork. Turn introspection "
                "off outside development (or restrict it to signed-in developers)."
                + (" This address is on this machine or a private network, so it is information only."
                   if where == "local" else ""),
                url=page_url, details={"endpoint": address, "via": via, "host": where},
                fingerprint=f"api|introspection|{url_pattern(address)}",
            )

    async def _validate(self, spec: dict[str, Any]) -> None:
        """The JSON answers kept from the run, checked against the response schema the description gives for the
        same method, path and status. An answer with a status the description does not list is not a finding."""
        ctx = self.ctx
        groups: dict[tuple[str, str, int], dict[str, Any]] = {}
        operations = _operations(spec)
        shared = _shared_schemas(spec)
        checked = 0
        for key, entry in self.endpoints.items():
            for status, samples in (entry.get("samples") or {}).items():
                for path, data in samples:
                    if checked >= MAX_VALIDATIONS:
                        break
                    operation = _find_operation(operations, entry.get("method", ""), path)
                    if operation is None:
                        continue
                    method, template, op = operation
                    found = _answer_schema(spec, op, status)
                    if found is None:
                        ctx.log(f"api: {method} {template} answered HTTP {status}, which the description does not "
                                "give a JSON schema for: not checked")
                        continue
                    checked += 1
                    group = groups.setdefault((method, template, status), {
                        "schema": found, "key": key, "answers": 0, "wrong": 0, "errors": [],
                        "page": (entry.get("pages") or [ctx.base_url])[0], "url": entry.get("url", "")})
                    group["answers"] += 1
                    try:
                        errors = schema_errors(shared, group["schema"], data)
                    except Exception as exc:
                        ctx.log(f"api: {method} {template} HTTP {status}: the schema could not be applied "
                                f"({type(exc).__name__}: {str(exc).splitlines()[0][:120]}): not checked", "warning")
                        group["broken"] = True
                        continue
                    if errors:
                        group["wrong"] += 1
                        group["errors"] += [e for e in errors if e not in group["errors"]]
        ctx.log(f"api: {checked} answer(s) of {len(groups)} documented endpoint(s) checked against the OpenAPI "
                "description")
        for (method, template, status), group in groups.items():
            if group.get("broken") or not group["errors"]:
                if not group.get("broken"):
                    ctx.log(f"api: {method} {template} HTTP {status}: {group['answers']} answer(s) match the schema")
                continue
            listed = group["errors"][:LISTED_ERRORS]
            ctx.log(f"api: {method} {template} HTTP {status}: {group['wrong']} of {group['answers']} answer(s) "
                    f"break the schema ({listed[0]}): filed")
            await ctx.add_issue(
                "network", SCHEMA_SEVERITY, f"API answer does not match its OpenAPI schema: {method} {template}"[:140],
                f"{method} {template} answered HTTP {status} {group['wrong']} time(s) out of {group['answers']} "
                "checked with a body that does not match the schema the app's own API description gives for it. "
                "Clients written from the description read these fields by their documented type. Fix the answer "
                "or the description, whichever is stale.\n\nFirst wrong fields:\n- " + "\n- ".join(listed),
                url=group["page"],
                details={"endpoint": group["key"], "path": template, "status": status, "wrong": group["wrong"],
                         "answers": group["answers"], "errors": group["errors"][:20]},
                fingerprint=f"api|schema|{method} {template}|{status}",
            )

    def table(self) -> list[dict[str, Any]]:
        """Per endpoint (method and path template): calls, server and client errors, median and p95 time in ms.
        The slowest (p95) first, at most ``TABLE_ROWS``."""
        rows = []
        for key, entry in self.endpoints.items():
            if not entry.get("count"):
                continue
            times = entry.get("times") or []
            rows.append({"endpoint": f"{entry.get('method', '')} {_template(key)}", "count": entry["count"],
                         "errors_5xx": entry.get("errors_5xx", 0), "errors_4xx": entry.get("errors_4xx", 0),
                         "p50_ms": percentile(times, 50), "p95_ms": percentile(times, 95)})
        rows.sort(key=lambda r: (-r["p95_ms"], -r["count"], r["endpoint"]))
        return rows[:TABLE_ROWS]

    def summary(self) -> dict[str, Any]:
        return {
            "called": [{"endpoint": k, "statuses": e["statuses"], "checks": sorted(e["checks"]),
                        "ms": e.get("ms")} for k, e in list(self.endpoints.items())[:200]],
            "untested": (self.ctx.api_untested or [])[:200],
            "endpoint_table": self.table(),
        }


# Objects that describe fields rather than hold their values: validation errors, rules, labels.
DESCRIBING = re.compile(r"^(errors?|messages?|rules|validation(_?errors)?|violations|constraints|labels|"
                        r"placeholders|hints|help|fields|schema|schemas|properties|parameters|definitions|"
                        r"components|descriptions?|translations?|i18n|lang)$", re.I)
RULE_TEXT = re.compile(r"^[a-z_]+(:[^\s|]+)?(\|[a-z_]+(:[^\s|]+)?)+$|^(required|nullable|string|confirmed)$", re.I)


# Keys that make an object a description of a field (a form schema, an OpenAPI parameter), not a record.
DESCRIPTOR_KEYS = {"type", "label", "description", "placeholder", "required", "format", "title", "hint", "help",
                   "input", "inputtype", "component", "widget", "validation", "rules", "example", "examples"}
# Values that name a kind of field or hide one, never a secret themselves.
FIELD_WORDS = {"string", "text", "password", "secret", "hidden", "required", "nullable", "null", "none", "true",
               "false", "masked", "redacted", "encrypted", "hash", "hashed", "sensitive", "confidential"}
# Shapes a stored secret has: password hashes, tokens and keys.
SECRET_FORMATS = re.compile(
    r"^\$(2[abxy]?|argon2(id|i|d)|pbkdf2[\w-]*|scrypt|[156])\$"  # bcrypt, argon2, pbkdf2, crypt(3) hashes
    r"|^eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}$"  # a JWT
    r"|^(sk|pk|rk)_(live|test)_[\w]{8,}$|^AKIA[0-9A-Z]{16}$|^gh[pousr]_[A-Za-z0-9]{30,}$|^xox[abpr]-[\w-]{10,}$"
    r"|^[a-f0-9]{32,}$|^[A-Za-z0-9+/_-]{32,}={0,2}$"  # hex digests, long random tokens
)


# A column or schema type ("varchar(255)", "bigint", "decimal(10,2)", "string"): what a field is, not what it holds.
SCHEMA_TYPE = re.compile(
    r"^((var)?char|character varying|n?varchar2?|(tiny|small|medium|big)?int(eger)?|(tiny|medium|long)?text|"
    r"date|time|datetime|timestamp(tz)?|decimal|numeric|float|double|real|bool(ean)?|jsonb?|uuid|"
    r"(tiny|medium|long)?blob|(var)?binary|enum|set|string|number|array|object|email|url|password|hashed|encrypted)"
    r"(\([\w\s,'\"]*\))?(\[\])?\??$", re.I)
# A name written as code: words joined by _ or . ("client_secret", "users.api_key"). A field's name, not its value.
IDENTIFIER = re.compile(r"^[a-z]+([_.][a-z]+)+$")
NAME_KEYS = re.compile(r"^(name|full_?name|display_?name|first_?name|last_?name|user_?name|nick_?name|title)$", re.I)


def _entropy(value: str) -> float:
    """Bits per character: "aaaaa1" is low, a password or a token is not."""
    import math

    counts = {ch: value.count(ch) for ch in set(value)}
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def _schema_listing(data: dict[str, Any]) -> bool:
    """An object that lists fields with their types ({"id": "bigint", "client_secret": "varchar(255)"}) or maps
    names to names ({"client_secret": "client_secret"}): a description of the data, holding none of it."""
    values = [v.strip() for v in data.values() if isinstance(v, str) and v.strip()]
    if len(values) < 2:
        return False
    plain = [v for v in values if SCHEMA_TYPE.match(v) or v.lower() in FIELD_WORDS]
    named = [k for k, v in data.items() if isinstance(v, str) and str(k).strip().lower() == v.strip().lower()]
    return len(plain) >= max(2, len(values) * 0.6) or len(named) >= max(2, len(values) * 0.6)


def collect_names(data: Any, into: set[str], depth: int = 0) -> None:
    """Names of people and records in an API answer, kept so that a name shown on a page is read as data."""
    if depth > 5 or len(into) >= 2000:
        return
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, str) and NAME_KEYS.match(str(key)) and 2 <= len(value.strip()) <= 80:
                into.add(value.strip())
            elif isinstance(value, dict | list):
                collect_names(value, into, depth + 1)
    elif isinstance(data, list):
        for item in data[:100]:
            collect_names(item, into, depth + 1)


def _looks_like_text(value: str) -> bool:
    """A sentence ("The password must be at least 8 characters.") or a rule ("required|min:8"), not a secret."""
    return value.count(" ") >= 2 or bool(RULE_TEXT.match(value))


def _secret_value(value: str) -> bool:
    """Whether a value looks like a real secret, judged on the value alone: a known hash or token format, or a
    single word of 6+ characters that mixes letters with digits or symbols (``hunter22``). A label ("Password",
    "Your password"), a type name ("string") or a mask ("********") is not."""
    value = value.strip()
    if len(value) < 6 or any(ch.isspace() for ch in value) or RULE_TEXT.match(value):
        return False
    if value.lower() in FIELD_WORDS or len(set(value)) <= 2:  # "password", "********", "xxxxxx"
        return False
    if SCHEMA_TYPE.match(value) or IDENTIFIER.match(value):  # "varchar(255)", "client_secret": about a field
        return False
    if SECRET_FORMATS.match(value):
        return True
    letters = any(ch.isalpha() for ch in value)
    others = any(ch.isdigit() for ch in value) or any(not ch.isalnum() for ch in value)
    return letters and others and _entropy(value) >= 2.2


def _is_descriptor(data: dict[str, Any]) -> bool:
    """A description of a field ({"type": "password", "label": "Password", "required": true}), not a record."""
    keys = {str(k).lower().replace("_", "") for k in data}
    return len(keys & DESCRIPTOR_KEYS) >= 2 or ("type" in keys and "name" in keys)


def _secret_fields(data: Any, depth: int = 0, found: set[str] | None = None, describing: bool = False) -> set[str]:
    found = set() if found is None else found
    if depth > 6 or len(found) > 20:
        return found
    if isinstance(data, dict):
        describing = describing or _is_descriptor(data) or _schema_listing(data)
        for key, value in data.items():
            if SECRET_KEYS.match(str(key)) and isinstance(value, str):
                same = re.sub(r"[\W_]", "", value).lower() == re.sub(r"[\W_]", "", str(key)).lower()
                if not describing and not same and not _looks_like_text(value) and _secret_value(value):
                    found.add(str(key))
            elif isinstance(value, (dict, list)):
                _secret_fields(value, depth + 1, found, describing or bool(DESCRIBING.match(str(key))))
    elif isinstance(data, list):
        for item in data[:50]:
            _secret_fields(item, depth + 1, found, describing)
    return found


def _error_with_ok(data: Any, body: str) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("success") is False or str(data.get("status", "")).lower() in ("error", "fail", "failed"):
        return True
    return bool(ERROR_BODY.match(body)) and len(data) <= 3 and bool(data.get("error") or data.get("exception"))


def _identifier(ctx: RunContext) -> str:
    state = ctx.auth
    values = getattr(state, "values", None) or {}
    value = str(values.get("identifier") or "").strip()
    return value if len(value) >= 4 else ""


def _mask(value: str) -> str:
    return value[:2] + "…" + value[-2:] if len(value) > 6 else "•••"


async def _openapi(base_url: str) -> dict[str, Any] | None:
    import httpx

    try:
        async with httpx.AsyncClient(verify=False, timeout=5, follow_redirects=True) as client:
            for path in OPENAPI_PATHS:
                try:
                    answer = await client.get(base_url.rstrip("/") + path)
                except Exception:
                    continue
                if answer.status_code == 200 and "json" in answer.headers.get("content-type", ""):
                    try:
                        data = answer.json()
                    except ValueError:
                        continue
                    if isinstance(data, dict) and isinstance(data.get("paths"), dict):
                        return data
    except Exception:
        return None
    return None


def _server_prefix(spec: dict[str, Any]) -> str:
    servers = spec.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        return urlsplit(str(servers[0].get("url") or "")).path.rstrip("/")
    return str(spec["basePath"]).rstrip("/") if spec.get("basePath") else ""


def _documented(spec: dict[str, Any]) -> list[tuple[str, str]]:
    prefix = _server_prefix(spec)
    out = []
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            if method in item:
                out.append((method.upper(), prefix + str(path)))
    return out[:1000]


# --- answers, GraphQL and hosts ---------------------------------------------------------------------------------
def _asks_to_wait(response: Response) -> bool:
    """A 503 with Retry-After is the server asking the client to slow down (the monitor treats it that way too)."""
    try:
        return response.status == 503 and "retry-after" in response.headers
    except Exception:
        return False


def _template(key: str) -> str:
    """The path template of an endpoint key ("GET host:port/api/items/{id}" -> "/api/items/{id}")."""
    return urlsplit("//" + key.partition(" ")[2]).path or "/"


def _graphql_request(request: Request) -> dict[str, Any] | None:
    """The GraphQL request a call carries: the JSON body (or the first of a batch), or the query string of a GET."""
    if request.method == "GET":
        query = parse_qs(urlsplit(request.url).query)
        return {"query": query["query"][0], "operationName": (query.get("operationName") or [""])[0]} \
            if query.get("query") else None
    try:
        body = json.loads(request.post_data or "")
    except Exception:  # no body, a binary body, a form
        return None
    if isinstance(body, list):
        body = body[0] if body else None
    return body if isinstance(body, dict) else None


def _is_graphql(request: Request, url: str) -> bool:
    """A call to an address ending in /graphql, or one that carries a GraphQL document in its ``query``. A search box
    that sends {"query": "shoes"} is neither."""
    if GRAPHQL_PATH.search(urlsplit(url).path):
        return True
    body = _graphql_request(request)
    return bool(body and isinstance(body.get("query"), str) and GRAPHQL_DOCUMENT.match(body["query"]))


def _operation_name(request: Request) -> str:
    body = _graphql_request(request) or {}
    name = body.get("operationName")
    if isinstance(name, str) and name:
        return name[:60]
    document = str(body.get("query") or "")
    named = re.match(r"\s*(?:query|mutation|subscription)\s+(\w+)", document)
    if named:
        return named.group(1)
    field = re.match(r"\s*(?:query\s*|mutation\s*|subscription\s*)?(?:\([^)]*\)\s*)?\{\s*(\w+)", document)
    return field.group(1) if field else "anonymous"


def _introspection_verdict(answer: Any) -> bool | None:
    """True: the answer carries the schema. False: a GraphQL answer without it (introspection is off). None: this is
    not a usable GraphQL answer (a status other than 200, not JSON), so the method is not accepted."""
    if answer.status_code != 200:
        return None
    try:
        data = answer.json()
    except ValueError:
        return None
    if not isinstance(data, dict) or not ("data" in data or "errors" in data):
        return None
    inner = data.get("data")
    return isinstance(inner, dict) and isinstance(inner.get("__schema"), dict)


PRIVATE_SUFFIXES = (".localhost", ".local", ".test", ".internal", ".lan", ".home.arpa", ".example")


def _local_host(host: str) -> bool:
    """On this machine or a private network (not a site the public can reach)."""
    import ipaddress

    host = host.lower().strip("[].")
    if host == "localhost" or host.endswith(PRIVATE_SUFFIXES) or "." not in host and ":" not in host:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local


# --- OpenAPI answers ----------------------------------------------------------------------------------------------
SCHEMA_MAPS = ("properties", "patternProperties", "definitions", "$defs", "dependentSchemas")
SCHEMA_ONE = ("items", "additionalProperties", "not", "if", "then", "else", "contains", "propertyNames",
              "unevaluatedProperties", "unevaluatedItems")
SCHEMA_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")


def _plain(node: Any, depth: int = 0) -> Any:
    """An OpenAPI 3.0 / Swagger 2 schema as JSON Schema: ``nullable`` becomes an anyOf with null, and the boolean
    exclusiveMinimum/Maximum of that dialect becomes the number form. Walks the places that hold schemas only: a
    property that is called "type" or "nullable" is a name, not a keyword."""
    if not isinstance(node, dict) or depth > 40:
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: _plain(sub, depth + 1) for name, sub in value.items()}
        elif key in SCHEMA_ONE and isinstance(value, dict):
            out[key] = _plain(value, depth + 1)
        elif key in SCHEMA_LISTS and isinstance(value, list):
            out[key] = [_plain(sub, depth + 1) for sub in value]
        else:
            out[key] = value
    for bound, flag in (("minimum", "exclusiveMinimum"), ("maximum", "exclusiveMaximum")):
        if isinstance(out.get(flag), bool):
            if out.pop(flag) and bound in out:
                out[flag] = out.pop(bound)
    if out.pop("nullable", False) is True:
        return {"anyOf": [out, {"type": "null"}]}
    return out


def _shared_schemas(spec: dict[str, Any]) -> dict[str, Any]:
    """The places a ``$ref`` of a response schema points to, converted once for the whole run."""
    modern = str(spec.get("openapi", "")).startswith("3.1")
    convert = (lambda node: node) if modern else _plain
    out: dict[str, Any] = {}
    components = spec.get("components")
    if isinstance(components, dict) and isinstance(components.get("schemas"), dict):
        out["components"] = {"schemas": {name: convert(sub) for name, sub in components["schemas"].items()}}
    if isinstance(spec.get("definitions"), dict):
        out["definitions"] = {name: convert(sub) for name, sub in spec["definitions"].items()}
    return out


def _operations(spec: dict[str, Any]) -> list[tuple[str, str, re.Pattern[str], dict[str, Any]]]:
    prefix = _server_prefix(spec)
    out = []
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            if isinstance(item.get(method), dict):
                template = prefix + str(path)
                pattern = re.compile("^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template)) + "/?$")
                out.append((method.upper(), template, pattern, item[method]))
    return out


def _find_operation(operations: list[Any], method: str, path: str) -> tuple[str, str, dict[str, Any]] | None:
    """The documented operation for a call: /items/me before /items/{id}, which also matches it."""
    found = [(template.count("{"), method_, template, op) for method_, template, pattern, op in operations
             if method_ == method and pattern.match(path)]
    if not found:
        return None
    _, name, template, op = min(found, key=lambda f: (f[0], f[2]))
    return name, template, op


def _deref(spec: dict[str, Any], node: Any) -> Any:
    """Follow local ``$ref`` pointers ("#/components/responses/NotFound"); anything else is left as it is."""
    for _ in range(10):
        if not (isinstance(node, dict) and isinstance(node.get("$ref"), str) and node["$ref"].startswith("#/")):
            return node
        target: Any = spec
        for part in node["$ref"][2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            target = target.get(part) if isinstance(target, dict) else None
        node = target
    return None


def _answer_schema(spec: dict[str, Any], operation: dict[str, Any], status: int) -> dict[str, Any] | None:
    """The JSON schema the description gives for this status (exact, or a 4XX style range), or None when the status
    is not listed ("default" is not used: it names what is not listed) or has no JSON schema."""
    responses = operation.get("responses")
    if not isinstance(responses, dict):
        return None
    chosen = next((responses[code] for code in (str(status), f"{status // 100}XX", f"{status // 100}xx")
                   if code in responses), None)
    response = _deref(spec, chosen)
    if not isinstance(response, dict):
        return None
    schema = response.get("schema")  # Swagger 2
    content = response.get("content")
    if isinstance(content, dict):
        media = next((content[m] for m in content if m.split(";")[0].strip().lower() == "application/json"), None) \
            or next((content[m] for m in content if "json" in m.lower()), None)
        schema = media.get("schema") if isinstance(media, dict) else None
    if not isinstance(schema, dict):
        return None
    return _plain(schema) if not str(spec.get("openapi", "")).startswith("3.1") else schema


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    return {int: "integer", float: "number", str: "string", list: "array", dict: "object",
            type(None): "null"}.get(type(value), type(value).__name__)


def _describe(error: Any) -> str:
    """One wrong field in words that carry no value from the answer (it may be personal data)."""
    path = "$" + "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in error.absolute_path)
    rule = error.validator
    if rule == "type":
        wanted = error.validator_value
        return f"{path}: expected {' or '.join(wanted) if isinstance(wanted, list) else wanted}, " \
               f"got {_type_name(error.instance)}"
    if rule == "required":
        missing = re.search(r"'([^']+)' is a required property", error.message)
        return f"{path}.{missing.group(1)}: required field is missing" if missing else f"{path}: required field missing"
    if rule in ("enum", "const"):
        return f"{path}: value is not one of {json.dumps(error.validator_value)[:80]}"
    if rule in ("anyOf", "oneOf"):
        return f"{path}: matches none of the allowed shapes"
    if rule == "additionalProperties":
        return f"{path}: {error.message[:100]}"
    return f"{path}: breaks {rule} {json.dumps(error.validator_value, default=str)[:60]}"


def schema_errors(shared: dict[str, Any], schema: dict[str, Any], data: Any) -> list[str]:
    """What is wrong with ``data`` under ``schema`` (a JSON Schema whose local ``$ref``s point into ``shared``), as
    short sentences, the first few by position. Raises when the schema cannot be used (a reference that does not
    resolve, a rule that is not a rule): the caller skips that endpoint."""
    import itertools

    from jsonschema import Draft202012Validator

    root = {**shared, "$ref": "#/__answer", "__answer": schema}
    found = list(itertools.islice(Draft202012Validator(root).iter_errors(data), 40))
    found.sort(key=lambda e: [str(p) for p in e.absolute_path])
    out: list[str] = []
    for error in found:
        text = _describe(error)
        if text not in out:
            out.append(text)
    return out
