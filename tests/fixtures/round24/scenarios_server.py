"""A tiny site for the round 24 scenario fixes: one page with a button and three list rows, and a JSON answer."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = (
    "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Rows</title>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'></head><body><main>"
    "<h1>Rows</h1><button type='button' id='go'>Go</button>"
    "<ul><li class='row'>One</li><li class='row'>Two</li><li class='row'>Three</li></ul>"
    "</main></body></html>"
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep the test output quiet
        pass

    def do_GET(self) -> None:
        if self.path.startswith("/api/ping"):
            body, kind = b'{"ok": true, "items": [1, 2, 3]}', "application/json"
        else:
            body, kind = PAGE.encode(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
