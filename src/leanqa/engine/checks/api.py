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
endpoints no page used are listed as untested, so the report never implies they were checked.
"""

from __future__ import annotations

import asyncio
import json
import re
import statistics
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .. import hostload
from ..context import url_pattern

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


class ApiChecks:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.endpoints: dict[str, dict[str, Any]] = {}  # "GET host/path/{id}" -> what was seen and checked
        self.replayed: set[str] = set()
        self.malformed: set[str] = set()
        self.reported: set[str] = set()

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
                                                "statuses": [], "pages": [], "checks": set()})
        if response.status not in entry["statuses"]:
            entry["statuses"].append(response.status)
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
        """Compare an OpenAPI description, if the app serves one, with the endpoints the pages called."""
        ctx = self.ctx
        if not self.enabled() or not ctx.base_url.startswith("http"):
            return
        spec = await _openapi(ctx.base_url)
        if spec is None:
            return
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

    def summary(self) -> dict[str, Any]:
        return {
            "called": [{"endpoint": k, "statuses": e["statuses"], "checks": sorted(e["checks"]),
                        "ms": e.get("ms")} for k, e in list(self.endpoints.items())[:200]],
            "untested": (self.ctx.api_untested or [])[:200],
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


def _documented(spec: dict[str, Any]) -> list[tuple[str, str]]:
    prefix = ""
    servers = spec.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        prefix = urlsplit(str(servers[0].get("url") or "")).path.rstrip("/")
    elif spec.get("basePath"):
        prefix = str(spec["basePath"]).rstrip("/")
    out = []
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method in METHODS:
            if method in item:
                out.append((method.upper(), prefix + str(path)))
    return out[:1000]
