"""A small site built for known numbers: one page that loads exactly one stylesheet, one script, one image of a known
size and one fetch; a slow endpoint; failing requests; a redirect; a request whose query carries a secret-looking
value; and a gzip answer with cache headers."""

from __future__ import annotations

import base64
import gzip
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"log": []}
_LOCK = threading.Lock()
SLOW_SECONDS = 0.4
IMAGE_BYTES = 6000  # the size of /static/net-image.png on the wire is this plus the response headers
# Built from plain words at import time: no key-shaped literal sits in the file.
SECRET_VALUE = "-".join(("amber", "lantern"))
GZIP_TEXT = ("A line of text that repeats so that gzip makes it much smaller. " * 200).encode()
ETAG = '"net-gzip-1"'

_PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
# A valid PNG followed by padding (decoders stop at the end of the image), so the file has a known size.
IMAGE = _PIXEL + b"\0" * (IMAGE_BYTES - len(_PIXEL))
CSS = b"body { font-family: sans-serif; margin: 2em; }\n"
SCRIPT = b"fetch('/api/items').then(r => r.json()).then(d => { document.getElementById('count').textContent = d.items.length; });\n"


def reset() -> None:
    with _LOCK:
        STATE["log"] = []


def page(title: str, heading: str, body: str = "", head: str = "", script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title>"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 20 fixture site.\">"
        f"<link rel=\"icon\" href=\"data:,\">{head}</head>"
        f"<body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


def fetch_script(url: str) -> str:
    return f"<script>fetch('{url}').then(r => r.text()).then(t => {{ document.title = 'done'; }});</script>"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str | bytes, status: int = 200, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, payload, status: int = 200) -> None:
        self.send(json.dumps(payload), status, "application/json")

    def not_found(self) -> None:
        self.send(page("Not found", "Not found", "<p>There is nothing here.</p>"), 404)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        with _LOCK:
            STATE["log"].append({"method": self.command, "path": self.path})
        if path.startswith("/audit/") and audit_get(self, path):
            return
        if path == "/":
            self.send(page("Round 20 site", "Round 20 site", "<p>Welcome.</p>"))
        elif path == "/net/basic":
            self.send(page(
                "Basic", "Basic", '<p>Items: <span id="count">0</span></p>'
                '<img src="/static/net-image.png" width="40" height="40" alt="A known image">',
                head='<link rel="stylesheet" href="/static/net.css">',
                script='<script src="/static/net.js"></script>'))
        elif path == "/static/net.css":
            self.send(CSS, content_type="text/css")
        elif path == "/static/net.js":
            self.send(SCRIPT, content_type="text/javascript")
        elif path == "/static/net-image.png":
            self.send(IMAGE, content_type="image/png")
        elif path == "/api/items":
            self.send_json({"items": [{"id": 1}, {"id": 2}, {"id": 3}]})
        elif path == "/net/slow":
            self.send(page("Slow", "Slow", "<p>One slow call.</p>", script=fetch_script("/api/slow")))
        elif path == "/api/slow":
            time.sleep(SLOW_SECONDS)
            self.send_json({"ok": True})
        elif path == "/net/fail":
            self.send(page("Failing", "Failing", '<img src="/static/missing.png" width="40" height="40" alt="Gone">',
                           script=fetch_script("/api/boom")))
        elif path == "/api/boom":
            self.send_json({"error": "boom"}, 500)
        elif path == "/net/redirect":
            self.send(page("Redirect", "Redirect", '<p><a href="/net/old">Continue to the basic page</a></p>'))
        elif path == "/net/old":
            self.send("", 302, headers={"Location": "/net/basic"})
        elif path == "/net/secret":
            self.send(page("Secret", "Secret", "<p>A call with a token in its address.</p>",
                           script=fetch_script(f"/api/items?access_token={SECRET_VALUE}&page=2")))
        elif path == "/net/gzip":
            self.send(page("Gzip", "Gzip", "<p>A compressed, cacheable answer.</p>", script=fetch_script("/api/text")))
        elif path == "/api/text":
            self.send(gzip.compress(GZIP_TEXT), content_type="text/plain; charset=utf-8",
                      headers={"Content-Encoding": "gzip", "Cache-Control": "max-age=600", "ETag": ETAG})
        else:
            self.not_found()


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server


# --- pages for the network audit: each rule has a page that must be flagged and a look-alike that must not --------
SLOW_AUDIT_SECONDS = 1.2
STAYS = "max-age=3600"  # so a page that is about something else is not also about caching
_LINE = b"var total = 0; for (let i = 0; i < 10; i++) { total += i; }\n"
BIG_JS = _LINE * (60 * 1024 // len(_LINE))  # whole lines only: a cut statement would be a console error
BIG_JSON = json.dumps({"rows": [{"id": n, "name": f"row {n}", "note": "a line of text " * 4} for n in range(1500)]}).encode()
TINY_JS = b"window.tiny = 1;" + b" " * 484 + b"\n"  # 501 bytes: too small for compression to matter
BIG_IMAGE = _PIXEL + b"\0" * (600 * 1024 - len(_PIXEL))
AUDIT_CSS = b"body { margin: 2em; font-family: sans-serif; }\n"
AUDIT_JS = b"window.audited = true;\n"
AUDIT_PATHS = {
    "/audit/plain": ("Plain", '<script src="/audit/res/big.js"></script><script src="/audit/res/tiny.js"></script>',
                     fetch_script("/audit/res/data.json")),
    "/audit/gzip": ("Gzip", '<script src="/audit/res/gz/big.js"></script><script src="/audit/res/tiny.js"></script>',
                    fetch_script("/audit/res/gz/data.json")),
    "/audit/nocache": ("No cache", '<link rel="stylesheet" href="/audit/res/nocache.css">'
                       '<script src="/audit/res/nocache.js"></script>'
                       '<img src="/audit/res/nostore.png" width="20" height="20" alt="Not stored">', ""),
    "/audit/cached": ("Cached", '<link rel="stylesheet" href="/audit/res/etag.css">'
                      '<script src="/audit/res/maxage.js"></script>'
                      '<img src="/audit/res/immutable.png" width="20" height="20" alt="Kept">', ""),
    "/audit/slow": ("Slow call", "", fetch_script("/audit/api/slow")),
    "/audit/quick": ("Quick call", "", fetch_script("/audit/api/quick")),
    "/audit/hops": ("Two hops", '<script src="/audit/go/a.js"></script>', ""),
    "/audit/onehop": ("One hop", '<script src="/audit/go/c.js"></script>', ""),
    "/audit/thrice": ("Thrice", "", "<script>const u = '/audit/api/ping'; fetch(u).then(() => fetch(u))"
                                    ".then(() => fetch(u));</script>"),
    "/audit/twice": ("Twice", "", "<script>const u = '/audit/api/ping'; fetch(u).then(() => fetch(u));</script>"),
    "/audit/posts": ("Posts", "", "<script>const u = '/audit/api/save', o = {method: 'POST', body: '{}'};"
                                  " fetch(u, o).then(() => fetch(u, o)).then(() => fetch(u, o));</script>"),
    "/audit/bigimage": ("Big image", '<img src="/audit/res/big.png" width="40" height="40" alt="Heavy">', ""),
    "/audit/smallimage": ("Small image", '<img src="/audit/res/small.png" width="40" height="40" alt="Light">', ""),
    "/audit/clean": ("Clean", '<link rel="stylesheet" href="/audit/res/etag.css">'
                     '<script src="/audit/res/gz/big.js"></script><script src="/audit/go/c.js"></script>'
                     '<img src="/audit/res/small.png" width="40" height="40" alt="Light">',
                     fetch_script("/audit/res/gz/data.json")),
}
AUDIT_FILES = {  # path -> (body, content type, headers)
    "/audit/res/big.js": (BIG_JS, "text/javascript", {"Cache-Control": STAYS}),
    "/audit/res/data.json": (BIG_JSON, "application/json", {"Cache-Control": STAYS}),
    "/audit/res/tiny.js": (TINY_JS, "text/javascript", {"Cache-Control": STAYS}),
    "/audit/res/gz/big.js": (gzip.compress(BIG_JS), "text/javascript",
                             {"Cache-Control": STAYS, "Content-Encoding": "gzip"}),
    "/audit/res/gz/data.json": (gzip.compress(BIG_JSON), "application/json",
                                {"Cache-Control": STAYS, "Content-Encoding": "gzip"}),
    "/audit/res/nocache.css": (AUDIT_CSS, "text/css", {}),
    "/audit/res/nocache.js": (AUDIT_JS, "text/javascript", {}),
    "/audit/res/nostore.png": (_PIXEL, "image/png", {"Cache-Control": "no-store"}),
    "/audit/res/etag.css": (AUDIT_CSS, "text/css", {"ETag": '"audit-css-1"'}),
    "/audit/res/maxage.js": (AUDIT_JS, "text/javascript", {"Cache-Control": "max-age=600"}),
    "/audit/res/immutable.png": (_PIXEL, "image/png", {"Cache-Control": "max-age=31536000, immutable"}),
    "/audit/res/big.png": (BIG_IMAGE, "image/png", {"Cache-Control": STAYS}),
    "/audit/res/small.png": (_PIXEL, "image/png", {"Cache-Control": STAYS}),
    "/audit/res/hop.js": (AUDIT_JS, "text/javascript", {"Cache-Control": STAYS}),
}
AUDIT_REDIRECTS = {"/audit/go/a.js": "/audit/go/b.js", "/audit/go/b.js": "/audit/res/hop.js",
                   "/audit/go/c.js": "/audit/res/hop.js"}


def audit_get(handler: Handler, path: str) -> bool:
    """Answer a GET for the audit pages; False for a path that is not one of them."""
    if path in AUDIT_PATHS:
        title, head, script = AUDIT_PATHS[path]
        handler.send(page(title, title, f"<p>{title}.</p>", head=head, script=script))
    elif path in AUDIT_FILES:
        body, content_type, headers = AUDIT_FILES[path]
        handler.send(body, content_type=content_type, headers=headers)
    elif path in AUDIT_REDIRECTS:
        handler.send("", 302, headers={"Location": AUDIT_REDIRECTS[path]})
    elif path == "/audit/api/slow":
        time.sleep(SLOW_AUDIT_SECONDS)
        handler.send_json({"ok": True})
    elif path in ("/audit/api/quick", "/audit/api/ping"):
        handler.send_json({"ok": True})
    else:
        return False
    return True


def audit_post(handler: Handler) -> None:
    length = int(handler.headers.get("Content-Length") or 0)
    handler.rfile.read(length)
    with _LOCK:
        STATE["log"].append({"method": "POST", "path": handler.path})
    if handler.path == "/audit/api/save":
        handler.send_json({"saved": True})
    else:
        handler.not_found()


Handler.do_POST = audit_post  # type: ignore[attr-defined]


_version_string = Handler.version_string


def audit_version_string(self: Handler) -> str:
    """The audit pages answer as a production server would (a development server's compression and caching findings
    are info); ``?dev=1`` keeps the Python server's own name, so the downgrade can be shown too."""
    if self.path.startswith("/audit/") and "dev=1" not in self.path:
        return "nginx"
    return _version_string(self)


Handler.version_string = audit_version_string  # type: ignore[method-assign]
