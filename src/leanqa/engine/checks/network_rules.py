"""What the request log says about how a page is sent over the wire (the ``network`` audit).

Each rule is a pure function: the log entries of one page in, one ``Finding`` or ``None`` out. It reads numbers the
log already holds (sizes, timings, headers) and never asks the browser or the server for anything. An entry value
that is not known is ``None``, and a rule never judges an unknown (no size: not flagged).

Every threshold is a constant here. The findings are improvements, not defects, so severities stay modest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

MAX_LISTED = 8  # requests named in one finding; the total says how many there are

COMPRESS_MIN_BYTES = 2 * 1024  # a text answer smaller than this costs little uncompressed
COMPRESS_MEDIUM_BYTES = 100 * 1024  # uncompressed text in total at or above this is medium, below it low
TEXT_RESOURCE_TYPES = ("document", "stylesheet", "script", "fetch", "xhr")
TEXT_CONTENT_WORDS = ("html", "css", "javascript", "json", "xml", "svg", "plain")
STATIC_RESOURCE_TYPES = ("stylesheet", "script", "image", "font", "media")
SLOW_LOW_MS = 1000  # time to first byte at or above this is low
SLOW_MEDIUM_MS = 3000  # ... at or above this medium
REDIRECT_HOPS = 2  # redirects in a row from which a chain is reported; one is normal
MAX_CHAIN = 20  # a loop in the log must not make the walk endless
REPEAT_MIN = 3  # the same GET this many times by one page; twice can be a preload plus a use
IMAGE_LOW_BYTES = 500 * 1024
IMAGE_MEDIUM_BYTES = 1536 * 1024
THIRD_PARTY_SHARE = 0.5  # third-party share of the page's bytes above which it is reported ...
THIRD_PARTY_MIN_BYTES = 500 * 1024  # ... when they are also more than this
OLD_PROTOCOL = "http/1.1"
OLD_PROTOCOL_MIN_REQUESTS = 20  # own requests over HTTP/1.1 from which multiplexing would help


@dataclass
class Finding:
    """One issue of one page: ``requests`` is the listing (at most MAX_LISTED), ``total`` how many there are."""

    rule: str
    severity: str
    title: str
    detail: str
    requests: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    numbers: dict[str, Any] = field(default_factory=dict)
    dev_sensitive: bool = False  # a development server does not compress, cache or multiplex on purpose: info there
    timing: bool = False  # a busy machine makes it slower: info there
    site_wide: bool = False  # the server's or the site's setup rather than this page's own markup


# --- small helpers -----------------------------------------------------------------------------------------------
def kb(size: float) -> str:
    """12 KB, 1.4 MB."""
    return f"{size / (1024 * 1024):.1f} MB" if size >= 1024 * 1024 else f"{max(round(size / 1024), 1)} KB"


def seconds(ms: float) -> str:
    return f"{ms / 1000:.1f} s"


def _plural(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def short_url(url: str, limit: int = 120) -> str:
    """The path and query of an address (the host is the page's own, or named separately)."""
    parts = urlsplit(url)
    text = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def usable(entry: dict[str, Any]) -> bool:
    """An answer that came: not blocked, not failed, a status below 400. Failures and bad statuses are the passive
    monitor's findings and are not repeated here."""
    status = entry.get("status")
    return (not entry.get("blocked") and not entry.get("failure") and isinstance(status, int)
            and 0 < status < 400)


def is_own(entry: dict[str, Any]) -> bool:
    return entry.get("third_party") is False


def _known(value: Any) -> bool:
    return value is not None


def _list(entries: list[dict[str, Any]], number: str, value: Any, limit: int = MAX_LISTED) -> list[dict[str, Any]]:
    return [{"path": short_url(e["url"]), "type": e.get("resource_type") or "", number: value(e)}
            for e in entries[:limit]]


def _bullets(listed: list[dict[str, Any]], number: str, render: Any, total: int) -> str:
    lines = [f"- {render(item[number])}  {item['path']} ({item['type'] or 'other'})" for item in listed]
    if total > len(listed):
        lines.append(f"- and {total - len(listed)} more")
    return "\n".join(lines)


def wire_size(entry: dict[str, Any]) -> int | None:
    """What the answer's body weighed on the wire (the headers are not text), else what the browser counted."""
    for key in ("encoded_bytes", "response_bytes"):
        if _known(entry.get(key)):
            return int(entry[key])
    return None


# --- rules -------------------------------------------------------------------------------------------------------
def _is_text(entry: dict[str, Any]) -> bool:
    kind = (entry.get("content_type") or "").lower()
    return entry.get("resource_type") in TEXT_RESOURCE_TYPES or any(word in kind for word in TEXT_CONTENT_WORDS)


def uncompressed_text(entries: list[dict[str, Any]]) -> Finding | None:
    hits = [(e, wire_size(e)) for e in entries
            if is_own(e) and e.get("status") == 200 and not e.get("content_encoding") and _is_text(e)]
    hits = [(e, size) for e, size in hits if size is not None and size >= COMPRESS_MIN_BYTES]
    if not hits:
        return None
    hits.sort(key=lambda pair: -pair[1])
    total = sum(size for _e, size in hits)
    listed = _list([e for e, _s in hits], "bytes", lambda e: wire_size(e))
    count = len(hits)
    detail = (f"{count} text {_plural(count, 'answer was', 'answers were')} sent without compression, "
              f"{kb(total)} in all. Text shrinks to a fraction with gzip or brotli, so the page loads faster and "
              "costs less bandwidth. Turn on compression for HTML, CSS, JavaScript, JSON and SVG in the web server "
              "or CDN.\n\n" + _bullets(listed, "bytes", kb, count))
    return Finding("uncompressed-text", "medium" if total >= COMPRESS_MEDIUM_BYTES else "low",
                   f"{count} text {_plural(count, 'file is', 'files are')} sent uncompressed ({kb(total)})", detail,
                   listed, count, {"bytes": total}, dev_sensitive=True, site_wide=True)


def _not_cacheable(entry: dict[str, Any]) -> bool:
    control = (entry.get("cache_control") or "").lower()
    if "no-store" in control:
        return True
    # None (not known) is not "no ETag". A Last-Modified date is a validator as well: browsers cache on it and ask
    # the server whether the file changed, so such a file is not without caching.
    return not control and entry.get("etag") is False and not entry.get("last_modified")


def uncached_static(entries: list[dict[str, Any]]) -> Finding | None:
    hits = [e for e in entries if is_own(e) and e.get("status") == 200 and e.get("method") == "GET"
            and e.get("resource_type") in STATIC_RESOURCE_TYPES and _not_cacheable(e)]
    if not hits:
        return None
    count = len(hits)
    listed = _list(hits, "cache_control", lambda e: e.get("cache_control") or "none")
    detail = (f"{count} static {_plural(count, 'file is', 'files are')} sent with no way for the browser to keep "
              "or revalidate them (no Cache-Control lifetime and no ETag, or Cache-Control: no-store), so every "
              "visit downloads them again. Send Cache-Control: max-age (with immutable for files whose name "
              "changes when their content does) or at least an ETag.\n\n"
              + _bullets(listed, "cache_control", lambda v: v, count))
    return Finding("uncached-static", "low",
                   f"{count} static {_plural(count, 'file is', 'files are')} served without caching", detail, listed,
                   count, dev_sensitive=True, site_wide=True)


def slow_requests(entries: list[dict[str, Any]]) -> Finding | None:
    # The page's own document is perf's time to first byte; it is not repeated here.
    hits = [e for e in entries if is_own(e) and usable(e) and e.get("resource_type") != "document"
            and _known(e.get("wait")) and e["wait"] >= SLOW_LOW_MS]
    if not hits:
        return None
    hits.sort(key=lambda e: -e["wait"])
    worst = hits[0]["wait"]
    count = len(hits)
    listed = _list(hits, "wait_ms", lambda e: e["wait"])
    detail = (f"{count} {_plural(count, 'request waited', 'requests waited')} at least {seconds(SLOW_LOW_MS)} for the "
              "server's first byte, so whatever needs the answer is late. Look at what the server does before "
              "answering (queries, calls to other services), cache what does not change, or answer with a "
              "placeholder first.\n\n" + _bullets(listed, "wait_ms", lambda v: f"{v:.0f} ms", count))
    return Finding("slow-requests", "medium" if worst >= SLOW_MEDIUM_MS else "low",
                   f"{count} {_plural(count, 'request takes', 'requests take')} over {seconds(SLOW_LOW_MS)} to start "
                   f"answering (slowest {seconds(worst)})", detail, listed, count, {"slowest_ms": worst}, timing=True)


def redirect_chains(entries: list[dict[str, Any]], log: list[dict[str, Any]]) -> Finding | None:
    """Requests reached through ``REDIRECT_HOPS`` or more redirects in a row. ``log`` is every entry of the run: the
    hops of a chain belong to other paths than the page they lead to."""
    redirects: dict[str, list[dict[str, Any]]] = {}
    for item in log:
        if 300 <= (item.get("status") or 0) < 400:
            redirects.setdefault(item["url"], []).append(item)

    def hops(entry: dict[str, Any]) -> int:
        count, current, seen = 0, entry, set()
        while current.get("redirected_from") and count < MAX_CHAIN:
            before = [r for r in redirects.get(current["redirected_from"], [])
                      if id(r) not in seen and r["started_ms"] <= current["started_ms"]]
            count += 1
            if not before:
                break  # the first hop is not in the log (dropped): what is known is counted
            current = max(before, key=lambda r: r["started_ms"])
            seen.add(id(current))
        return count

    chains = [(e, hops(e)) for e in entries if usable(e) and e.get("redirected_from")]
    chains = [(e, n) for e, n in chains if n >= REDIRECT_HOPS]
    if not chains:
        return None
    chains.sort(key=lambda pair: -pair[1])
    count = len(chains)
    hops_of = {id(e): n for e, n in chains}
    listed = _list([e for e, _n in chains], "redirects", lambda e: hops_of[id(e)])
    detail = (f"{count} {_plural(count, 'request is', 'requests are')} sent through {REDIRECT_HOPS} or more redirects "
              "in a row; each one costs a full round trip before the real answer starts. Link or request the final "
              "address directly, and make the redirects of the server go to it in one step.\n\n"
              + _bullets(listed, "redirects", lambda v: f"{v} redirects", count))
    return Finding("redirect-chains", "low",
                   f"{count} {_plural(count, 'request goes', 'requests go')} through a chain of redirects "
                   f"(longest: {chains[0][1]} in a row)", detail, listed, count, {"longest": chains[0][1]})


def repeated_requests(entries: list[dict[str, Any]]) -> Finding | None:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for e in entries:
        if (is_own(e) and usable(e) and e.get("method") == "GET" and e.get("resource_type") != "document"):
            groups.setdefault((e["method"], e["url"]), []).append(e)
    repeated = sorted(((key, items) for key, items in groups.items() if len(items) >= REPEAT_MIN),
                      key=lambda pair: (-len(pair[1]), pair[0][1]))
    if not repeated:
        return None
    count = len(repeated)
    listed = [{"path": short_url(url), "type": items[0].get("resource_type") or "", "times": len(items)}
              for (_method, url), items in repeated[:MAX_LISTED]]
    most = len(repeated[0][1])
    detail = (f"{count} {_plural(count, 'address was', 'addresses were')} requested {REPEAT_MIN} or more times by "
              "this page, with the same method and query. Fetch it once and share the result (a cache in the "
              "script, one shared request); if it is a poll on purpose, ignore this.\n\n"
              + _bullets(listed, "times", lambda v: f"{v} times", count))
    return Finding("repeated-requests", "low",
                   f"{count} {_plural(count, 'request is', 'requests are')} sent {REPEAT_MIN} or more times "
                   f"(most often {most} times)", detail, listed, count, {"most": most})


def heavy_images(entries: list[dict[str, Any]]) -> Finding | None:
    hits = [e for e in entries if e.get("resource_type") == "image" and usable(e) and _known(e.get("response_bytes"))
            and e["response_bytes"] >= IMAGE_LOW_BYTES]
    if not hits:
        return None
    hits.sort(key=lambda e: -e["response_bytes"])
    total = sum(e["response_bytes"] for e in hits)
    count = len(hits)
    listed = _list(hits, "bytes", lambda e: e["response_bytes"])
    detail = (f"{count} {_plural(count, 'image weighs', 'images weigh')} {kb(IMAGE_LOW_BYTES)} or more on the wire "
              f"({kb(total)} in all). Resize it to the size it is shown at, use a modern format (WebP or AVIF) and "
              "load it lazily when it is below the fold.\n\n" + _bullets(listed, "bytes", kb, count))
    worst = hits[0]["response_bytes"]
    return Finding("heavy-images", "medium" if worst >= IMAGE_MEDIUM_BYTES else "low",
                   f"{count} {_plural(count, 'image is', 'images are')} heavy on the wire ({kb(total)})", detail,
                   listed, count, {"bytes": total})


def third_party_weight(entries: list[dict[str, Any]]) -> Finding | None:
    sized = [e for e in entries if usable(e) and _known(e.get("response_bytes"))]
    total = sum(e["response_bytes"] for e in sized)
    third = [e for e in sized if e.get("third_party") is True]
    other = sum(e["response_bytes"] for e in third)
    if not total or other <= THIRD_PARTY_MIN_BYTES or other / total <= THIRD_PARTY_SHARE:
        return None
    third.sort(key=lambda e: -e["response_bytes"])
    share = round(other / total * 100)
    listed = [{"path": f"{urlsplit(e['url']).hostname or ''}{short_url(e['url'], 80)}",
               "type": e.get("resource_type") or "", "bytes": e["response_bytes"]} for e in third[:MAX_LISTED]]
    detail = (f"Requests to other sites make up {share}% of what this page transfers ({kb(other)} of {kb(total)}). "
              "What it loads from outside is out of the team's hands when it is slow or down. Check what each "
              "service earns its weight, load the heavy ones after the page is usable, or host the files yourself."
              "\n\n" + _bullets(listed, "bytes", kb, len(third)))
    return Finding("third-party-weight", "info",
                   f"Third-party requests are {share}% of the page's weight ({kb(other)})", detail, listed,
                   len(third), {"bytes": other, "share_percent": share, "page_bytes": total}, site_wide=True)


def old_protocol(entries: list[dict[str, Any]], *, https: bool) -> Finding | None:
    """``https`` is true only for a public https page: a local address or a development server speaks what it
    speaks."""
    if not https:
        return None
    own = [e for e in entries if is_own(e) and usable(e) and e.get("protocol")]
    if len(own) < OLD_PROTOCOL_MIN_REQUESTS or any(e["protocol"] != OLD_PROTOCOL for e in own):
        return None
    detail = (f"All {len(own)} requests to this site used HTTP/1.1, which sends only a few at a time per connection. "
              "HTTP/2 (or HTTP/3) sends them side by side over one connection and compresses the headers. Turn it "
              "on in the web server, load balancer or CDN.")
    return Finding("old-protocol", "info", f"The page's {len(own)} requests all use HTTP/1.1", detail,
                   [], len(own), {"request_count": len(own)}, dev_sensitive=True, site_wide=True)
