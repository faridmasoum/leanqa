"""Round-15 fixture: a chat page whose message endpoint allows 3 messages per client address.

The address is the first X-Forwarded-For entry (the site trusts the tester's gateway), else the socket's. The page
also loads a script from a second, third-party server (THIRD_PARTY), which records whether it was sent the header.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LIMIT = 3
STATE: dict = {"sent": {}, "third_party_headers": [], "third_party": ""}

PAGE = """<!doctype html><html lang="en"><head><title>Chat</title>
<script src="{third_party}/tp.js"></script></head><body><main><h1>Chat</h1><p id="out">sending</p>
<script>
fetch("/api/chat", {{method: "POST", headers: {{"content-type": "application/json"}}, body: '{{"text": "hi"}}'}})
  .then(r => r.json().then(b => document.getElementById("out").textContent = r.ok ? "sent: ok" : "limited: " + b.error));
</script></main></body></html>"""


def client_of(handler: BaseHTTPRequestHandler) -> str:
    forwarded = handler.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or handler.client_address[0]


class App(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet
        pass

    def answer(self, status: int, body: str, kind: str = "text/html") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path in ("/", "/chat"):
            self.answer(200, PAGE.format(third_party=STATE["third_party"]))
        elif self.path == "/favicon.ico":
            self.answer(204, "")
        else:
            self.answer(404, "not found")

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        if self.path != "/api/chat":
            self.answer(404, "{}", "application/json")
            return
        who = client_of(self)
        STATE["sent"][who] = STATE["sent"].get(who, 0) + 1
        if STATE["sent"][who] > LIMIT:
            self.answer(429, json.dumps({"error": f"too many messages from {who}"}), "application/json")
        else:
            self.answer(200, json.dumps({"ok": True, "from": who}), "application/json")


class ThirdParty(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        STATE["third_party_headers"].append(self.headers.get("X-Forwarded-For", ""))
        data = b"window.tp = 1;"
        self.send_response(200)
        self.send_header("content-type", "application/javascript")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), App)


def make_third_party(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), ThirdParty)
