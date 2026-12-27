"""Pages for the conditions and code-weight checks: a page that is slow to load and one that is slow to compute, an
installable page whose worker serves it offline, a fragile and a sturdy page when the connection drops, a page with
far more code than it runs and one that runs all of it, and two single-page apps that redraw a view (one keeps every
old view, one lets go of it)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE: dict = {"beacons": [], "log": []}
_LOCK = threading.Lock()


def reset() -> None:
    with _LOCK:
        STATE["beacons"] = []
        STATE["log"] = []


def beacons(name: str) -> list[float]:
    """The milliseconds pages named ``name`` reported, in the order they came."""
    with _LOCK:
        return [entry["ms"] for entry in STATE["beacons"] if entry["name"] == name]


def page(title: str, heading: str, body: str = "", script: str = "", head: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 21 conditions fixture.\">{head}"
        f"</head><body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


def bmp(side: int = 256) -> bytes:
    """An uncompressed picture of about 200 KB: it has to cross the wire, so a slow connection shows."""
    row = b"".join(bytes((x * 7 % 256, x * 3 % 256, 90)) for x in range(side))
    pixels = row * side
    size = 54 + len(pixels)
    header = (b"BM" + size.to_bytes(4, "little") + b"\0\0\0\0" + (54).to_bytes(4, "little")
              + (40).to_bytes(4, "little") + side.to_bytes(4, "little") + side.to_bytes(4, "little")
              + (1).to_bytes(2, "little") + (24).to_bytes(2, "little") + b"\0" * 24)
    return header + pixels


PICTURE = bmp()

# The load time lands in the page and, as a GET, on the server, where the test reads it after the scenario ended.
PLAIN_SCRIPT = """<script>
window.addEventListener('load', () => {
  const ms = performance.now();
  document.getElementById('loaded').textContent = 'Loaded in ' + Math.round(ms) + ' ms';
  fetch('/cond/beacon?name=plain&ms=' + ms);
});
</script>"""

CPU_SCRIPT = """<script>
function busy() { let s = 0; for (let i = 0; i < 4000000; i++) { s += Math.sin(i) * Math.cos(i); } return s; }
const began = performance.now();
busy();
const ms = performance.now() - began;
document.getElementById('busy').textContent = 'Busy loop: ' + Math.round(ms) + ' ms';
fetch('/cond/beacon?name=cpu&ms=' + ms);
</script>"""

SW_SOURCE = """const CACHE = 'cond-v1';
self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(['/cond/pwa'])).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (event) => {
  event.respondWith(caches.match(event.request).then((hit) => hit || fetch(event.request)));
});
"""

FRAGILE_SCRIPT = """<script>
document.getElementById('more').addEventListener('click', async () => {
  const response = await fetch('/cond/data');
  const data = await response.json();
  document.getElementById('out').textContent = data.items.map(String).join(', ');
});
</script>"""

STURDY_SCRIPT = """<script>
document.getElementById('more').addEventListener('click', async () => {
  try {
    const response = await fetch('/cond/data');
    const data = await response.json();
    document.getElementById('out').textContent = data.items.map(String).join(', ');
  } catch (error) {
    document.getElementById('out').textContent = 'You are offline. Try again when the connection is back.';
  }
});
</script>"""

LIST_BODY = """<p id="out">Nothing loaded yet.</p><button type="button" id="more">Show more</button>"""

# A view of about 60000 rows is several MB of objects. The leaking app keeps every view it ever drew (a store nobody
# empties); the other keeps the current one only, so it grows once and then stays level.
VIEW_SCRIPT = """<script>
let drawn = 0;
function build() {
  const rows = [];
  for (let i = 0; i < 60000; i++) rows.push({id: i, name: 'row ' + i + ' of view ' + drawn, tags: [i, drawn]});
  return rows;
}
function render() {
  drawn++;
  const rows = build();
  %s
  document.getElementById('view').textContent = rows.length + ' rows in view ' + drawn;
}
document.getElementById('open').addEventListener('click', (event) => {
  event.preventDefault();
  history.pushState({view: drawn + 1}, '', '?view=' + (drawn + 1));
  render();
});
</script>"""
LEAK_SCRIPT = VIEW_SCRIPT % "(window.__views = window.__views || []).push(rows);"
NOLEAK_SCRIPT = VIEW_SCRIPT % "window.__view = rows;"
VIEW_BODY = '<a href="#list" id="open" role="link">Open list</a><p id="view">No list opened.</p>'


def big_js() -> str:
    """About 400 KB of real functions; the page calls one."""
    parts = ["function used(a) { return a + 1; }"]
    size, index = len(parts[0]), 0
    while size < 400_000:
        index += 1
        text = (f"function unused{index}(a, b) {{ var total = 0; for (var i = 0; i < a; i++) "
                f"{{ total += i * b + {index}; }} return total + {index}; }}")
        parts.append(text)
        size += len(text) + 1
    return "\n".join(parts)


def big_css() -> str:
    """About 120 KB of rules; a handful match the page."""
    parts = ["body { font-family: sans-serif; }", "main { padding: 12px; }", ".used-a { color: #234; }",
             ".used-b { color: #345; }"]
    size, index = sum(len(p) for p in parts), 0
    while size < 120_000:
        index += 1
        text = f".widget-{index} {{ color: #a1b2c3; margin: {index % 9}px {index % 7}px; padding: 2px 4px; }}"
        parts.append(text)
        size += len(text) + 1
    return "\n".join(parts)


def third_party_js() -> str:
    return "\n".join(f"function vendor{i}(a) {{ var s = 0; for (var i = 0; i < a; i++) {{ s += i * {i}; }} return s; }}"
                     for i in range(1700))


BIG_JS, BIG_CSS, THIRD_JS = big_js(), big_css(), third_party_js()
LEAN_JS = "function a(x) { return x + 1; }\nfunction b(x) { return a(x) * 2; }\ndocument.getElementById('r').textContent = String(b(20));\n"
LEAN_CSS = "body { font-family: sans-serif; }\nmain { padding: 12px; }\n.note { color: #234; }\n"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str | bytes, status: int = 200, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")  # a second load must pay for the wire again
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        if path not in ("/favicon.ico", "/cond/beacon"):
            with _LOCK:
                STATE["log"].append({"method": "GET", "path": self.path})
        if path == "/":
            self.send(page("Round 21 conditions", "Round 21 conditions", "<p>Pages for the conditions checks.</p>"))
        elif path == "/cond/plain":
            self.send(page("Plain", "Plain page", '<p id="loaded">Loading</p><img src="/cond/picture.bmp" '
                           'width="256" height="256" alt="Test picture">', PLAIN_SCRIPT))
        elif path == "/cond/picture.bmp":
            self.send(PICTURE, 200, "image/bmp")
        elif path == "/cond/cpu":
            self.send(page("Busy", "Busy page", '<p id="busy">Working</p>', CPU_SCRIPT))
        elif path == "/cond/beacon":
            with _LOCK:
                STATE["beacons"].append({"name": query.get("name", [""])[0], "ms": float(query.get("ms", ["0"])[0])})
            self.send("", 204)
        elif path == "/cond/pwa":
            self.send(page("Installable", "Works offline", "<p>This page is kept by its service worker.</p>",
                           "<script>if ('serviceWorker' in navigator) navigator.serviceWorker.register('/cond/sw.js');"
                           "</script>"))
        elif path == "/cond/sw.js":
            self.send(SW_SOURCE, 200, "application/javascript", {"Service-Worker-Allowed": "/cond/"})
        elif path == "/cond/fragile":
            self.send(page("Fragile", "Fragile list", LIST_BODY, FRAGILE_SCRIPT))
        elif path == "/cond/sturdy":
            self.send(page("Sturdy", "Sturdy list", LIST_BODY, STURDY_SCRIPT))
        elif path == "/cond/data":
            self.send(json.dumps({"items": [1, 2, 3]}), 200, "application/json")
        elif path == "/cond/bloat":
            host = self.headers.get("Host", "127.0.0.1")
            other = host.replace("127.0.0.1", "localhost")  # another host name: a third party for the page
            self.send(page(
                "Bloat", "Heavy page",
                '<p id="r">Waiting</p><p class="used-a">Styled</p><p class="used-b">Styled too</p>',
                f'<script src="/cond/big.js"></script><script src="http://{other}/cond/third.js"></script>'
                "<script>document.getElementById('r').textContent = String(used(41));</script>",
                '<link rel="stylesheet" href="/cond/big.css">'))
        elif path == "/cond/big.js":
            self.send(BIG_JS, 200, "application/javascript")
        elif path == "/cond/third.js":
            self.send(THIRD_JS, 200, "application/javascript")
        elif path == "/cond/big.css":
            self.send(BIG_CSS, 200, "text/css")
        elif path == "/cond/lean":
            self.send(page("Lean", "Lean page", '<p id="r">Waiting</p><p class="note">All of it is used.</p>',
                           '<script src="/cond/lean.js"></script>', '<link rel="stylesheet" href="/cond/lean.css">'))
        elif path == "/cond/lean.js":
            self.send(LEAN_JS, 200, "application/javascript")
        elif path == "/cond/lean.css":
            self.send(LEAN_CSS, 200, "text/css")
        elif path == "/cond/leak":
            self.send(page("Leaky app", "Reports", VIEW_BODY, LEAK_SCRIPT))
        elif path == "/cond/noleak":
            self.send(page("Tidy app", "Reports", VIEW_BODY, NOLEAK_SCRIPT))
        else:
            self.send(page("Not found", "Not found", "<p>There is nothing here.</p>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
