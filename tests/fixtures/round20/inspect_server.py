"""Pages for the inspect step and the inspect_page tool (round 20): a healthy page that stores things in the browser,
a page whose script throws, and a page with a button that would change data if anything clicked it."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Values a report must never show: built from plain words, so nothing here looks like a real key.
COOKIE_VALUE = "-".join(["cookie", "value", "kept", "private"])
STORED_VALUE = "-".join(["stored", "value", "kept", "private"])

STATE: dict[str, list[str]] = {"writes": []}


def reset() -> None:
    STATE["writes"].clear()


def writes() -> list[str]:
    return list(STATE["writes"])


def page(title: str, body: str, script: str = "") -> bytes:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            "<meta name='description' content='A page to look at'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
            f"<body><main><h1>{title}</h1>{body}</main><script>{script}</script></body></html>").encode()


PAGES = {
    "/": page("Front", "<p>Front page</p><a href='/look/healthy'>Healthy</a>"),
    "/look/healthy": page(
        "Healthy page",
        "<h2>Section one</h2><p id='marker'>Visible marker text</p><form><input name='q'><button>Search</button></form>"
        "<img src='/pixel.png' alt='A dot'>",
        f"localStorage.setItem('cart', {json.dumps(STORED_VALUE)}); sessionStorage.setItem('step', '2');"
        "console.warn('a warning from the page'); fetch('/api/items');"),
    "/look/broken": page("Broken page", "<p>Half rendered</p>", "console.error('about to throw'); nope.call();"),
    "/look/writes": page(
        "Page with a write",
        "<button id='del' onclick=\"fetch('/api/delete', {method: 'POST'})\">Delete everything</button>"),
}
PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                      "1f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet
        pass

    def _send(self, status: int, body: bytes, kind: str = "text/html; charset=utf-8", cookie: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", f"sid={COOKIE_VALUE}; Path=/; HttpOnly; SameSite=Lax")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path in PAGES:
            self._send(200, PAGES[path], cookie=path == "/look/healthy")
        elif path == "/pixel.png":
            self._send(200, PIXEL, "image/png")
        elif path == "/api/items":
            self._send(200, b'{"items": [1, 2, 3]}', "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        STATE["writes"].append(self.path)
        self._send(200, b"{}", "application/json")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
