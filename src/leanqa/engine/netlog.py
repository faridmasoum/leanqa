"""A log of the requests a run's pages made, so a report can say where the time and the bytes went (round 20).

One context-level record: the listeners sit on the browser context, so every page and popup of the run is covered.
It is separate from ``checks.monitor.PageMonitor`` (failed requests of one page, for issues) and ``NetWatch``
(in-flight xhr/fetch): those stay as they are.

What it never does: make a request of its own, read a response body, store a request header or post data, or raise
into Playwright. The handlers do constant work; the size and protocol reads (they are protocol calls) happen once, in
``requestfinished``. A value the browser does not give is ``None`` in the entry, never 0.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_ENTRIES = 5000
SUMMARY_LIMIT = 4096  # bytes of JSON the summary aims at
REDACTED = "REDACTED"
EVENTS = ("request", "response", "requestfinished", "requestfailed")
API_TYPES = ("xhr", "fetch")

# A query parameter whose name ends in one of these words (api_key, access_token, X-Auth, sessionId) carries a secret.
SECRET_WORDS = {"token", "key", "secret", "password", "passwd", "auth", "signature", "sig", "code", "session", "sid",
                "jwt"}
SECRET_COMPOUNDS = ("apikey", "accesskey", "accesstoken", "refreshtoken", "idtoken", "clientsecret", "sessionid",
                    "authorization")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_HEX = re.compile(r"^[0-9a-f]{8,}$", re.I)


def looks_secret(name: str) -> bool:
    """Does a query parameter name look like it holds a secret (token, api_key, access_token, sessionId, ...)?"""
    flat = re.sub(r"[^a-z0-9]", "", name.lower())
    if not flat:
        return False
    if flat in SECRET_WORDS or flat.endswith(SECRET_COMPOUNDS):
        return True
    words = [w.lower() for w in _WORDS.findall(name)]
    return bool(words) and words[-1] in SECRET_WORDS


def redact_url(url: str, redact: Callable[[Any], Any] | None = None) -> str:
    """``url`` with the value of every secret-looking query parameter, and of every parameter equal to one of the
    run's secrets (``redact`` is the run context's), replaced by REDACTED. The rest of the address is kept as sent."""
    base, sep, query = url.partition("?")
    base = base.split("#", 1)[0]
    if not sep:
        return _redact_whole(base, redact)
    query, _, _fragment = query.partition("#")
    from urllib.parse import unquote_plus

    parts = []
    for piece in query.split("&"):
        name, eq, value = piece.partition("=")
        if eq and value and (looks_secret(unquote_plus(name)) or _is_secret(unquote_plus(value), redact)):
            piece = f"{name}={REDACTED}"
        parts.append(piece)
    return _redact_whole(f"{base}?{'&'.join(parts)}", redact)


def _is_secret(value: str, redact: Callable[[Any], Any] | None) -> bool:
    return redact is not None and redact(value) != value


def _redact_whole(url: str, redact: Callable[[Any], Any] | None) -> str:
    """A secret in the path or the host part, not only in a value."""
    return url if redact is None else str(redact(url))


def endpoint_path(path: str) -> str:
    """The path with numeric and id-like segments replaced by ``:id`` (/api/orders/1042/items -> /api/orders/:id/items)."""
    out = []
    for segment in path.split("/"):
        if segment and (segment.isdigit() or _UUID.match(segment) or _HEX.match(segment)
                        or (len(segment) >= 8 and re.search(r"\d", segment) and re.search(r"[A-Za-z]", segment))):
            segment = ":id"
        out.append(segment)
    return "/".join(out)


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile (the smallest value at least p percent of the values are at or below)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(math.ceil(p / 100 * len(ordered)), 1)
    return ordered[min(rank, len(ordered)) - 1]


def _path_of(url: str) -> str:
    return urlsplit(url).path or "/"


def _short(text: str, limit: int = 90) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _protocol(raw: str) -> str:
    """http/1.1, h2 or h3 from what the browser reports (HTTP/1.1, HTTP/2.0, h2, h3-29); anything else is unknown."""
    text = (raw or "").strip().lower()
    if text in ("h2", "http/2", "http/2.0", "h2c"):
        return "h2"
    if text.startswith("h3") or text in ("http/3", "http/3.0"):
        return "h3"
    if text in ("http/1.1", "http/1.0", "http/0.9"):
        return text
    return ""


def _ms(value: float | None) -> float | None:
    return None if value is None else round(max(value, 0.0), 1)


class NetLog:
    """The request log of one run. ``is_own(host)`` tells the run's own hosts (everything else is third party),
    ``redact`` is the run context's secrets redaction, ``is_blocked(request, failure)`` tells that the run's network
    guard stopped a request."""

    def __init__(self, *, is_own: Callable[[str], bool] | None = None,
                 redact: Callable[[Any], Any] | None = None,
                 is_blocked: Callable[[Any, str], bool] | None = None,
                 max_entries: int = MAX_ENTRIES) -> None:
        self.is_own = is_own
        self.redact = redact
        self.is_blocked = is_blocked
        self.max_entries = max_entries
        self.entries: list[dict[str, Any]] = []
        self.dropped: Counter[str] = Counter()
        self.handler_errors = 0
        self._epoch_ms = time.time() * 1000
        self._mono = time.monotonic()
        self._live: dict[Any, list[Any]] = {}  # request -> [entry, response, started monotonic]
        self._tasks: set[asyncio.Task] = set()
        self._attached: list[tuple[Any, str, Callable]] = []

    # --- attaching ---------------------------------------------------------
    def attach(self, context: Any) -> None:
        """Listen on ``context`` (once): its pages and popups, present and future."""
        if any(c is context for c, _, _ in self._attached):
            return
        handlers = {"request": self._on_request, "response": self._on_response,
                    "requestfinished": self._on_finished, "requestfailed": self._on_failed}
        for event, handler in handlers.items():
            context.on(event, handler)
            self._attached.append((context, event, handler))

    def detach(self) -> None:
        for context, event, handler in self._attached:
            try:
                context.remove_listener(event, handler)
            except Exception:
                pass
        self._attached.clear()

    async def settle(self, timeout: float = 2.0) -> None:
        """Wait for the size reads of requests that finished just before the run ended."""
        pending = [t for t in self._tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=timeout)

    def finish(self) -> int:
        """Close the log at the end of the run: requests still open stay in it with an unknown status. Returns how
        many were open."""
        open_now = [entry for entry, _resp, _t in self._live.values()]
        for entry in open_now:
            entry["failure"] = entry["failure"] or "never finished"
        self._live.clear()
        return len(open_now)

    # --- handlers (never raise into Playwright) ----------------------------
    def _on_request(self, request: Any) -> None:
        try:
            self._request(request)
        except Exception:
            self.handler_errors += 1

    def _on_response(self, response: Any) -> None:
        try:
            self._response(response)
        except Exception:
            self.handler_errors += 1

    def _on_failed(self, request: Any) -> None:
        try:
            self._failed(request)
        except Exception:
            self.handler_errors += 1

    def _on_finished(self, request: Any) -> None:
        try:
            task = asyncio.get_running_loop().create_task(self._finished(request))
        except Exception:
            self.handler_errors += 1
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _request(self, request: Any) -> None:
        resource_type = str(request.resource_type or "")
        if len(self.entries) >= self.max_entries:
            self.dropped[resource_type or "other"] += 1
            return
        url = str(request.url)
        previous = request.redirected_from
        entry: dict[str, Any] = {
            "url": redact_url(url, self.redact), "method": str(request.method), "resource_type": resource_type,
            "status": None, "failure": "", "page_path": self._page_path(request, url),
            "started_ms": round((time.monotonic() - self._mono) * 1000, 1), "duration_ms": None,
            "dns": None, "connect": None, "tls": None, "wait": None, "receive": None,
            "request_bytes": None, "response_bytes": None, "body_bytes": None, "encoded_bytes": None,
            "content_type": "", "content_encoding": "", "cache_control": "", "etag": None, "last_modified": None, "protocol": "",
            "from_cache": None, "redirected_from": redact_url(str(previous.url), self.redact) if previous else "",
            "third_party": self._third_party(url), "blocked": False,
        }
        self.entries.append(entry)
        self._live[request] = [entry, None, time.monotonic()]

    def _page_path(self, request: Any, url: str) -> str:
        try:
            page_url = url if request.is_navigation_request() else request.frame.page.url
        except Exception:  # a service worker's request has no frame
            return ""
        parts = urlsplit(page_url or "")
        return (parts.path or "/") if parts.scheme in ("http", "https") else ""

    def _third_party(self, url: str) -> bool | None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https", "ws", "wss") or self.is_own is None:
            return None
        return not self.is_own(parts.hostname or "")

    def _response(self, response: Any) -> None:
        live = self._live.get(response.request)
        if live is None:
            return
        entry = live[0]
        live[1] = response
        headers = response.headers  # lower-cased names; no cookie or other security headers, which are not wanted
        entry["status"] = int(response.status)
        entry["content_type"] = (headers.get("content-type") or "").split(";")[0].strip().lower()
        entry["content_encoding"] = (headers.get("content-encoding") or "").strip().lower()
        entry["cache_control"] = (headers.get("cache-control") or "").strip()
        entry["etag"] = "etag" in headers
        entry["last_modified"] = "last-modified" in headers  # a validator too: the browser can ask "changed?"
        if response.from_service_worker:
            entry["from_cache"] = True

    def _failed(self, request: Any) -> None:
        live = self._live.pop(request, None)
        if live is None:
            return
        entry, _response, started = live
        failure = str(request.failure or "failed")
        entry["failure"] = failure
        entry["status"] = 0
        entry["duration_ms"] = _ms((time.monotonic() - started) * 1000)
        if self.is_blocked is not None:
            entry["blocked"] = bool(self.is_blocked(request, failure))

    async def _finished(self, request: Any) -> None:
        try:
            await self._finish(request)
        except Exception:
            self.handler_errors += 1

    async def _finish(self, request: Any) -> None:
        live = self._live.pop(request, None)
        if live is None:
            return
        entry, response, started = live
        entry["duration_ms"] = _ms((time.monotonic() - started) * 1000)  # replaced below when the browser timed it
        self._timing(entry, request.timing)
        sizes: dict[str, Any] | None = None
        try:
            sizes = await asyncio.wait_for(request.sizes(), 2)
        except Exception:
            pass
        if response is None:
            try:
                response = await asyncio.wait_for(request.response(), 2)
            except Exception:
                response = None
        if sizes is not None:
            self._sizes(entry, sizes)
        if response is not None:
            try:
                entry["protocol"] = _protocol(await asyncio.wait_for(response.http_version(), 2))
            except Exception:
                pass
            if entry["status"] is None:
                entry["status"] = int(response.status)

    def _timing(self, entry: dict[str, Any], timing: dict[str, float]) -> None:
        """Phases in ms; the browser gives -1 for a phase that did not happen (a reused connection, a cache hit)."""

        def have(key: str) -> bool:
            return timing.get(key, -1) is not None and timing.get(key, -1) >= 0

        start = timing.get("startTime") or 0
        if start > 0:
            entry["started_ms"] = round(max(start - self._epoch_ms, 0.0), 1)
        if have("responseEnd"):
            entry["duration_ms"] = _ms(timing["responseEnd"])
        if have("domainLookupStart") and have("domainLookupEnd"):
            entry["dns"] = _ms(timing["domainLookupEnd"] - timing["domainLookupStart"])
        if have("connectStart") and have("connectEnd"):
            tls_at = timing["secureConnectionStart"] if have("secureConnectionStart") else None
            entry["connect"] = _ms((tls_at if tls_at is not None else timing["connectEnd"]) - timing["connectStart"])
            if tls_at is not None:
                entry["tls"] = _ms(timing["connectEnd"] - tls_at)
        if have("requestStart") and have("responseStart"):
            entry["wait"] = _ms(timing["responseStart"] - timing["requestStart"])
        if have("responseStart") and have("responseEnd"):
            entry["receive"] = _ms(timing["responseEnd"] - timing["responseStart"])

    def _sizes(self, entry: dict[str, Any], sizes: dict[str, Any]) -> None:
        def number(key: str) -> int | None:
            value = sizes.get(key)
            return int(value) if isinstance(value, int | float) and value >= 0 else None

        res_raw = sizes.get("responseBodySize")
        if isinstance(res_raw, int | float) and res_raw < 0:
            # Chromium reports a negative body (minus the headers) for an answer from its own cache: nothing came
            # over the wire and no request was sent.
            entry.update(from_cache=True, response_bytes=0, encoded_bytes=0, request_bytes=None)
            return
        req_body, req_head = number("requestBodySize"), number("requestHeadersSize")
        res_body, res_head = number("responseBodySize"), number("responseHeadersSize")
        if req_body is not None or req_head is not None:
            entry["request_bytes"] = (req_body or 0) + (req_head or 0)
        if res_body is not None or res_head is not None:
            entry["response_bytes"] = (res_body or 0) + (res_head or 0)
            if not entry["from_cache"]:
                entry["from_cache"] = False
        entry["encoded_bytes"] = res_body
        # The decoded size needs the body, which is never read: only a body sent as it is has a known size.
        entry["body_bytes"] = res_body if res_body is not None and not entry["content_encoding"] else None

    # --- reading the log ---------------------------------------------------
    @staticmethod
    def is_error(entry: dict[str, Any]) -> bool:
        """Failed means: the browser could not complete the request, or the answer was 400 or above. A request the
        run's network guard stopped on purpose is not a failure (it is counted as ``blocked``)."""
        if entry["blocked"]:
            return False
        return bool(entry["failure"]) or (entry["status"] or 0) >= 400

    def summary(self) -> dict[str, Any]:
        entries = self.entries
        by_type: dict[str, dict[str, int]] = {}
        third = {"count": 0, "bytes": 0}
        pages: dict[str, dict[str, Any]] = {}
        groups: dict[str, dict[str, Any]] = {}
        for entry in entries:
            size = entry["response_bytes"] or 0
            slot = by_type.setdefault(entry["resource_type"] or "other", {"count": 0, "bytes": 0})
            slot["count"] += 1
            slot["bytes"] += size
            if entry["third_party"]:
                third["count"] += 1
                third["bytes"] += size
            page = pages.setdefault(entry["page_path"] or "(unknown)", {"path": entry["page_path"] or "(unknown)",
                                                                         "requests": 0, "bytes": 0})
            page["requests"] += 1
            page["bytes"] += size
            if entry["resource_type"] in API_TYPES:
                key = f"{entry['method']} {endpoint_path(_path_of(entry['url']))}"
                group = groups.setdefault(key, {"endpoint": _short(key), "count": 0, "errors": 0, "times": []})
                group["count"] += 1
                group["errors"] += self.is_error(entry)
                if entry["duration_ms"] is not None:
                    group["times"].append(entry["duration_ms"])

        def top(key: str, field: str, label: str) -> list[dict[str, Any]]:
            ranked = sorted((e for e in entries if e[key] is not None), key=lambda e: -e[key])[:5]
            return [{"path": _short(_path_of(e["url"])), label: e[key], "type": e["resource_type"],
                     **({"host": urlsplit(e["url"]).hostname or ""} if e["third_party"] else {})} for e in ranked]

        endpoints = []
        for group in sorted(groups.values(), key=lambda g: (-g["count"], g["endpoint"]))[:20]:
            times = group.pop("times")
            endpoints.append({**group, "p50_ms": percentile(times, 50), "p95_ms": percentile(times, 95),
                              "max_ms": max(times, default=0.0)})
        blocked = sum(1 for e in entries if e["blocked"])
        unfinished = sum(1 for e in entries if e["failure"] == "never finished")
        result: dict[str, Any] = {
            "requests": len(entries),
            "failed": sum(self.is_error(e) for e in entries),
            "transfer_bytes": sum(e["response_bytes"] or 0 for e in entries),
            "by_type": by_type,
            "third_party": third,
            "slowest": top("duration_ms", "duration_ms", "ms"),
            "largest": top("response_bytes", "response_bytes", "bytes"),
            "per_page": sorted(pages.values(), key=lambda p: (-p["bytes"], -p["requests"], p["path"]))[:20],
            "endpoints": endpoints,
            "dropped": dict(self.dropped),
            **({"blocked": blocked} if blocked else {}),
            **({"unfinished": unfinished} if unfinished else {}),
            **({"handler_errors": self.handler_errors} if self.handler_errors else {}),
        }
        for entry in result["per_page"]:
            entry["path"] = _short(entry["path"])
        while len(json.dumps(result)) > SUMMARY_LIMIT and (result["per_page"] or result["endpoints"]):
            longer = max(("per_page", "endpoints"), key=lambda k: len(result[k]))
            result[longer].pop()
        return result

    # --- files -------------------------------------------------------------
    def write_jsonl(self, path: Path) -> int:
        """One JSON object per request; returns the bytes written."""
        data = "".join(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n" for entry in self.entries)
        path.write_text(data, encoding="utf-8")
        return len(data.encode("utf-8"))

    def write_har(self, path: Path) -> int:
        data = json.dumps(self.to_har(), ensure_ascii=False)
        path.write_text(data, encoding="utf-8")
        return len(data.encode("utf-8"))

    def to_har(self) -> dict[str, Any]:
        """The log as a HAR 1.2 document (every key a viewer requires; -1 where a value is unknown)."""
        from .. import __version__

        def stamp(ms: float) -> str:
            moment = datetime.fromtimestamp((self._epoch_ms + ms) / 1000, tz=UTC)
            return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")

        page_ids: dict[str, str] = {}
        pages: list[dict[str, Any]] = []
        entries: list[dict[str, Any]] = []
        for entry in self.entries:
            path = entry["page_path"]
            if path not in page_ids:
                page_ids[path] = f"page_{len(page_ids) + 1}"
                pages.append({"startedDateTime": stamp(entry["started_ms"]), "id": page_ids[path],
                              "title": path or "(unknown)", "pageTimings": {"onContentLoad": -1, "onLoad": -1}})
            query = [{"name": k, "value": v} for k, v in
                     (piece.partition("=")[::2] for piece in urlsplit(entry["url"]).query.split("&") if piece)]
            version = {"h2": "h2", "h3": "h3"}.get(entry["protocol"], entry["protocol"].upper() or "HTTP/1.1")
            body = entry["encoded_bytes"] if entry["encoded_bytes"] is not None else -1
            wire = ({"name": "content-type", "value": entry["content_type"]},
                    {"name": "content-encoding", "value": entry["content_encoding"]},
                    {"name": "cache-control", "value": entry["cache_control"]})
            dns, connect, tls = entry["dns"], entry["connect"], entry["tls"]
            timings = {
                "blocked": -1, "dns": -1 if dns is None else dns,
                # HAR counts the TLS handshake inside connect
                "connect": -1 if connect is None else round(connect + (tls or 0), 1),
                "ssl": -1 if tls is None else tls, "send": -1,
                "wait": -1 if entry["wait"] is None else entry["wait"],
                "receive": -1 if entry["receive"] is None else entry["receive"],
            }
            entries.append({
                "pageref": page_ids[path],
                "startedDateTime": stamp(entry["started_ms"]),
                "time": entry["duration_ms"] if entry["duration_ms"] is not None else 0,
                "request": {"method": entry["method"], "url": entry["url"], "httpVersion": version, "headers": [],
                            "queryString": query, "cookies": [], "headersSize": -1,
                            "bodySize": entry["request_bytes"] if entry["request_bytes"] is not None else -1},
                "response": {"status": entry["status"] or 0, "statusText": "", "httpVersion": version,
                             "headers": [h for h in wire if h["value"]], "cookies": [],
                             "content": {"size": entry["body_bytes"] if entry["body_bytes"] is not None else -1,
                                         "mimeType": entry["content_type"]},
                             "redirectURL": "", "headersSize": -1, "bodySize": body},
                "cache": {}, "timings": timings,
                **({"_failure": entry["failure"]} if entry["failure"] else {}),
            })
        return {"log": {"version": "1.2", "creator": {"name": "LeanQA", "version": __version__},
                        "pages": pages, "entries": entries}}
