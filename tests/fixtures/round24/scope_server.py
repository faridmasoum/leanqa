"""A small WordPress-like site for round 24's scope tests: pages that call REST routes of the plugin under test
(chatomatic/v1) and of another plugin (wc/store/v1), admin pages that send a signed-out visitor to the sign-in page,
and a page whose own script throws."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

STATE: dict = {"log": []}
_LOCK = threading.Lock()
SLOW_SECONDS = 1.25


def reset() -> None:
    with _LOCK:
        STATE["log"] = []


def page(title: str, body: str, script: str = "") -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<meta name=\"description\" content=\"{title} page of the round 24 scope fixture.\"></head>"
            f"<body><main><h1>{title}</h1>{body}</main>"
            + (f"<script>{script}</script>" if script else "") + "</body></html>")


def fetching(*paths: str) -> str:
    calls = ",".join(f"fetch({json.dumps(p)}).then(r => r.json())" for p in paths)
    return f"Promise.all([{calls}]).then(() => {{ document.body.dataset.ready = '1'; }});"


CART, SESSION = "/wp-json/wc/store/v1/cart", "/wp-json/chatomatic/v1/session"
PAGES = {
    "/": page("Shop", '<p>Welcome to the shop.</p><a href="/about">About</a>'),
    "/about": page("About", "<p>About this shop.</p>"),
    "/theirs": page("Their slow call", "<p>The cart is loading.</p>", fetching(CART)),
    "/ours": page("Our slow call", "<p>The chat is loading.</p>", fetching(SESSION)),
    "/both": page("Both slow calls", "<p>Cart and chat are loading.</p>", fetching(CART, SESSION)),
    "/wp-login.php": page("Log In", '<form method="post" action="/wp-login.php"><label>Username <input name="log">'
                          '</label><label>Password <input name="pwd" type="password"></label>'
                          '<button type="submit">Log In</button></form>'),
}
ADMIN = ("/wp-admin/admin.php", "/wp-admin/index.php", "/wp-admin/options-general.php")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str, status: int = 200, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=60")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path
        with _LOCK:
            STATE["log"].append(self.path)
        if path in (CART, SESSION):
            time.sleep(SLOW_SECONDS)
            self.send(json.dumps({"ok": True}), content_type="application/json")
        elif path in ADMIN:  # nobody is signed in here: WordPress sends the visitor to its sign-in page
            self.send("", 302, headers={"Location": "/wp-login.php?redirect_to=" + quote(self.path, safe="")
                                        + "&reauth=1"})
        elif path in PAGES:
            self.send(PAGES[path])
        else:
            self.send(page("Not found", "<p>There is nothing here.</p>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
