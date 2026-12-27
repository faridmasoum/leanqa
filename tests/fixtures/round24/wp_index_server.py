"""A site whose REST index lists only WordPress core routes: a plugin without any route of its own to check."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

INDEX = {"namespaces": ["wp/v2"], "routes": {
    "/wp/v2/posts": {"namespace": "wp/v2", "methods": ["GET"], "endpoints": [{"methods": ["GET"], "args": {}}]}}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/wp-json"):
            body, kind = json.dumps(INDEX).encode(), "application/json"
        else:
            body, kind = b"<!doctype html><title>Home</title><h1>Home</h1>", "text/html"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
