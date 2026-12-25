"""Pages for the page-snapshot and console-record tests: a page whose check fails (with a password field, a token
meta tag and two inline scripts, one long), the same page with nothing failing, a page far over the snapshot size
limit, a page that writes every kind of console message and throws, and a page with an image without alt text."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"log": []}
_LOCK = threading.Lock()

MARKER = "snapshot-marker-7f3a"
PASSWORD_VALUE = "stored-in-markup-pw"
CSRF_VALUE = "csrf-value-in-markup"
SHORT_SCRIPT = "window.shortScriptRan = true; // short-script-kept"
LONG_FILLER = "longScriptFiller"


def reset() -> None:
    with _LOCK:
        STATE["log"] = []


def page(title: str, heading: str, body: str = "", head: str = "", script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 20 snapshot fixture.\">{head}"
        f"</head><body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


def marked_body() -> str:
    """The marker element, a password field with a value, a field the scenario types a secret into (its text is
    echoed below the field, so it reaches the markup) and the two scripts."""
    return (
        f'<div id="marker" class="{MARKER}">Marker element</div>'
        f'<p><label for="pw">Password</label> <input id="pw" name="pw" type="password" value="{PASSWORD_VALUE}"></p>'
        '<p><label for="note">Note</label> <input id="note" name="note" type="text" value="keep me"></p>'
        '<p id="echo"></p>'
        "<script>document.getElementById('note').addEventListener('input', (e) => {"
        "document.getElementById('echo').textContent = 'You typed ' + e.target.value;});</script>"
        f"<script>{SHORT_SCRIPT}</script>"
        f"<script>var filler = '{LONG_FILLER}'; var pad = '{'x' * 5000}';</script>"
    )


MARKED_HEAD = f'<meta name="csrf-token" content="{CSRF_VALUE}">'

CONSOLE_SCRIPT = """<script>
console.warn('warn-message-here');
console.info('info-message-here');
console.error('error-message-here');
setTimeout(() => { throw new Error('uncaught-message-here'); }, 50);
</script>"""

TINY_GIF = "data:image/gif;base64,R0lGODlhAQABAAAAACwAAAAAAQABAAA="


class Handler(BaseHTTPRequestHandler):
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
        if path not in ("/favicon.ico",):
            with _LOCK:
                STATE["log"].append({"method": self.command, "path": self.path})
        if path == "/snap/broken":
            self.send(page("Broken", "Broken page", marked_body(), MARKED_HEAD))
        elif path == "/snap/ok":
            self.send(page("Fine", "Fine page", f'<div id="marker" class="{MARKER}">Marker element</div>'))
        elif path == "/snap/big":
            rows = "".join(f'<p class="row" data-row="{n}">Row {n:05d} of the long page, repeated markup.</p>'
                           for n in range(13000))
            self.send(page("Big", "Big page", f'<div id="marker" class="{MARKER}">Marker element</div>{rows}'))
        elif path == "/snap/console":
            self.send(page("Console", "Console page", "<p>This page writes to the console.</p>", "", CONSOLE_SCRIPT))
        elif path == "/snap/a11y":
            self.send(page("Images", "Images page", f'<img src="{TINY_GIF}" width="40" height="40">'))
        elif path == "/":
            self.send(page("Round 20 snapshots", "Snapshots", "<p>Fixture pages for page snapshots.</p>"))
        else:
            self.send(page("Not found", "Not found", "<p>There is nothing here.</p>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
