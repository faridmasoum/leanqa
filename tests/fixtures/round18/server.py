"""A small storefront with an admin board: a cart page that shifts on its first load, a sign-in page, a board whose
buttons send writes, a redirecting reports section and a slow page whose first API call is slow."""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE: dict = {"log": [], "cart_loads": 0, "slow_calls": 0, "private_root": False, "board_title": "Board"}
_LOCK = threading.Lock()
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
SLOW_SECONDS = 3.5

PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def reset() -> None:
    with _LOCK:
        STATE["log"] = []
        STATE["cart_loads"] = 0
        STATE["slow_calls"] = 0
        STATE["private_root"] = False
        STATE["board_title"] = "Board"


def writes() -> list[dict]:
    """The logged requests that change something on the server."""
    with _LOCK:
        return [entry for entry in STATE["log"] if entry["method"] in WRITE_METHODS]


def page(title: str, heading: str, body: str = "", script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title>"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 18 fixture site.\">"
        f"</head><body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


SHIFT_SCRIPT = """<script>
window.addEventListener('load', () => setTimeout(() => {
  const block = document.createElement('div');
  block.style.height = '300px';
  block.style.background = '#eee';
  block.textContent = 'Free shipping on all orders';
  document.querySelector('main').prepend(block);
}, 150));
</script>"""

BOARD_SCRIPT = """<script>
fetch('/api/query', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{"q":"tasks"}'});
function say(text) { document.getElementById('status').textContent = text; }
document.getElementById('done').addEventListener('click', () => {
  fetch('/api/tasks/1', {method: 'PATCH'}).then(() => say('Task 1 marked done'));
});
document.getElementById('dismiss').addEventListener('click', () => {
  fetch('/api/nudges/1/dismiss', {method: 'POST'}).then(() => say('Nudge dismissed'));
});
document.getElementById('review').addEventListener('click', () => {
  fetch('/api/notices/1/review', {method: 'POST'}).then(() => say('Notice reviewed'));
});
document.getElementById('refresh').addEventListener('click', () => {
  fetch('/api/tasks').then(() => say('refreshed'));
});
document.getElementById('toggle').addEventListener('click', () => {
  fetch('/api/prefs', {method: 'POST'}).then(() => {
    document.querySelector('main').classList.toggle('compact');
    say('View toggled');
  });
});
</script>"""

BOARD_BODY = """<p id="status">Ready</p>
<button type="button" id="done">Mark done</button>
<button type="button" id="dismiss">Dismiss</button>
<button type="button" id="review">Review</button>
<button type="button" id="refresh">Refresh</button>
<button type="button" id="toggle">Toggle view</button>
<details><summary>More</summary><h2>Archived tasks</h2><p>Nothing archived.</p></details>"""

SLOW_SCRIPT = """<script>
fetch('/api/slow').then(r => r.json()).then(data => {
  document.getElementById('answer').textContent = 'Answer: ' + JSON.stringify(data);
});
</script>"""

SLOW_ALWAYS_SCRIPT = SLOW_SCRIPT.replace("/api/slow", "/api/slow?always=1")


class Handler(BaseHTTPRequestHandler):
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

    def record(self) -> str:
        """Log the request (except the log itself and the favicon) and return its path without the query."""
        path = urlsplit(self.path).path
        if path not in ("/__log", "/favicon.ico"):
            with _LOCK:
                STATE["log"].append({"method": self.command, "path": self.path})
        return path

    def drain_body(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)

    def do_GET(self) -> None:  # noqa: N802
        path = self.record()
        query = parse_qs(urlsplit(self.path).query)
        if path == "/" and STATE["private_root"]:  # an app whose front page sends everyone to sign in
            self.send("", 302, headers={"Location": "/login"})
        elif path == "/":
            self.send(page("Round 18 shop", "Round 18 shop",
                           '<nav><a href="/shop/cart">Cart</a> <a href="/login">Sign in</a> '
                           '<a href="/reports">Reports</a></nav><p>Welcome to the shop.</p>'))
        elif path == "/shop/cart":
            with _LOCK:
                STATE["cart_loads"] += 1
                load = STATE["cart_loads"]
            shifts = load == 1 or query.get("shift") == ["always"]
            self.send(page("Your cart", "Your cart",
                           '<p>Your cart holds one item.</p><img src="/pixel.png" width="40" height="40">'
                           "<p>Proceed to checkout when you are ready.</p>",
                           SHIFT_SCRIPT if shifts else ""))
        elif path == "/pixel.png":
            self.send(PIXEL, 200, "image/png")
        elif path == "/login":
            error = '<p role="alert">Sign in failed.</p>' if query.get("error") else ""
            self.send(page("Sign in", "Sign in", error + """<form method="post" action="/login">
<p><label for="email">Email</label> <input id="email" name="email" type="email"></p>
<p><label for="password">Password</label> <input id="password" name="password" type="password"></p>
<button type="submit">Sign in</button>
</form><p><a href="/forgot-password">Forgot your password?</a></p>"""))
        elif path == "/forgot-password":
            self.send(page("Forgot password", "Forgot password", """<form method="post" action="/forgot-password">
<p><label for="email">Email</label> <input id="email" name="email" type="email"></p>
<button type="submit">Send reset link</button>
</form>"""))
        elif path == "/admin/board":
            self.send(page("Board", STATE["board_title"], BOARD_BODY, BOARD_SCRIPT))
        elif path == "/api/tasks":
            self.send_json({"tasks": [{"id": 1, "title": "Write tests"}]})
        elif path == "/reports":
            self.send("", 302, headers={"Location": "/reports/daily"})
        elif path == "/reports/daily":
            self.send(page("Daily report", "Daily report", "<p>Nothing to report today.</p>"))
        elif path == "/slow-page":
            self.send(page("Slow page", "Slow page", '<p id="answer">Waiting for the answer.</p>', SLOW_SCRIPT))
        elif path == "/slow-page-always":  # the same page, whose call is slow on every call
            self.send(page("Slow page", "Slow page", '<p id="answer">Waiting for the answer.</p>',
                           SLOW_ALWAYS_SCRIPT))
        elif path == "/api/slow":
            with _LOCK:
                STATE["slow_calls"] += 1
                first = STATE["slow_calls"] == 1
            if first or query.get("always") == ["1"]:
                time.sleep(SLOW_SECONDS)
            self.send_json({"ok": True})
        elif path == "/__log":
            with _LOCK:
                snapshot = list(STATE["log"])
            self.send_json(snapshot)
        else:
            self.not_found()

    def do_POST(self) -> None:  # noqa: N802
        path = self.record()
        self.drain_body()
        if path == "/login":
            self.send("", 302, headers={"Location": "/login?error=1"})
        elif path == "/forgot-password":
            self.send(page("Reset link sent", "Reset link sent", "<p>If the address is known, a link is on its way.</p>"))
        elif path == "/api/query":
            self.send_json({"data": []})
        elif path in ("/api/nudges/1/dismiss", "/api/notices/1/review", "/api/prefs"):
            self.send_json({"ok": True})
        else:
            self.not_found()

    def do_PATCH(self) -> None:  # noqa: N802
        path = self.record()
        self.drain_body()
        if path == "/api/tasks/1":
            self.send_json({"ok": True})
        else:
            self.not_found()

    def do_PUT(self) -> None:  # noqa: N802
        self.record()
        self.drain_body()
        self.not_found()

    def do_DELETE(self) -> None:  # noqa: N802
        self.record()
        self.drain_body()
        self.not_found()


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
