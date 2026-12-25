"""Pages that are slow in one particular way each: a script that blocks the main thread, a first paint that comes
late, a click handler that takes a while, and a page that loads a lot of script. Timings are generous so that a lower
bound still holds on a busy machine."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"log": []}
_LOCK = threading.Lock()
HEAVY_BYTES = 600_000


def reset() -> None:
    with _LOCK:
        STATE["log"] = []


def page(title: str, heading: str, body: str = "", script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title>"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 21 speed fixture.\">"
        f"</head><body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


FAST_BODY = "<p>A small page with nothing slow on it.</p>"

# A long task after the first paint: the main thread is busy for about 400ms, a while after the page has loaded.
BLOCKING_SCRIPT = """<script>
window.addEventListener('load', () => setTimeout(() => {
  const end = Date.now() + 400;
  while (Date.now() < end) {}
}, 300));
</script>"""

# No visible content in the HTML: the first text appears about 2.2 seconds in.
LATE_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Late paint</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="Late paint page of the round 21 speed fixture."></head>
<body><script>
setTimeout(() => {
  document.body.innerHTML = '<main><h1>Late paint</h1><p>The first text shows up late.</p></main>';
}, 2200);
</script></body></html>"""

SLOWCLICK_BODY = '<p id="status">Waiting for a click.</p><button type="button" id="go">Go</button>'
SLOWCLICK_SCRIPT = """<script>
document.getElementById('go').addEventListener('click', () => {
  const end = Date.now() + 350;
  while (Date.now() < end) {}
  document.getElementById('status').textContent = 'Done';
});
</script>"""

HEAVY_BODY = "<p>This page loads a lot of script.</p>"
HEAVY_SCRIPT = '<script src="/speed/heavy.js"></script>'


class Handler(BaseHTTPRequestHandler):
    server_version = "SpeedFixture/1"  # not a development server's name: those make timings info
    sys_version = ""

    def version_string(self) -> str:
        # /speed/dev/... answers like a development server, to show what that does to a timing
        return "Werkzeug/3.0" if self.path.startswith("/speed/dev/") else self.server_version

    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str | bytes, status: int = 200, content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path not in ("/__log", "/favicon.ico"):
            with _LOCK:
                STATE["log"].append({"method": self.command, "path": self.path})
        if path in ("/speed/blocking", "/speed/dev/blocking"):
            self.send(page("Blocking", "Blocking", "<p>A script keeps this page busy a moment after it loads.</p>",
                           BLOCKING_SCRIPT))
        elif path == "/speed/fast":
            self.send(page("Fast", "Fast", FAST_BODY))
        elif path == "/speed/latepaint":
            self.send(LATE_PAGE)
        elif path == "/speed/slowclick":
            self.send(page("Slow click", "Slow click", SLOWCLICK_BODY, SLOWCLICK_SCRIPT))
        elif path == "/speed/heavy":
            self.send(page("Heavy", "Heavy", HEAVY_BODY, HEAVY_SCRIPT))
        elif path == "/speed/heavy.js":
            # Bytes that are only a comment: the browser reads them and runs nothing
            self.send("/* " + "x" * HEAVY_BYTES + " */", 200, "application/javascript")
        elif path == "/__log":
            with _LOCK:
                snapshot = list(STATE["log"])
            self.send(json.dumps(snapshot), 200, "application/json")
        else:
            self.send(page("Not found", "Not found", "<p>There is nothing here.</p>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
