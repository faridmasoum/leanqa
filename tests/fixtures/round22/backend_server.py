"""An app with an API for the backend checks of round 22: an OpenAPI description whose item endpoint answers a wrong
field type (and one that is correct), GraphQL endpoints that report errors with HTTP 200 (and clean ones), endpoints
that fail often (and ones that only look like it), and WebSockets that close abnormally, refuse the connection or
send error frames (and clean ones)."""

from __future__ import annotations

import json
import socket
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from websockets.sync.server import serve

STATE: dict = {"log": [], "calls": {}, "openapi": True, "introspection": True, "ws_port": 0}
_LOCK = threading.Lock()

OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "Round 22 API", "version": "1"},
    "paths": {
        "/api/items/{id}": {"get": {"responses": {  # only 200 is documented: the 404 below is not judged
            "200": {"description": "one item", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/Item"}}}}}}},
        "/api/users": {"get": {"responses": {
            "200": {"description": "users", "content": {"application/json": {"schema": {
                "type": "array", "items": {"$ref": "#/components/schemas/User"}}}}}}}},
        "/api/health": {"get": {"responses": {  # documented as JSON, answered as plain text
            "200": {"description": "up", "content": {"application/json": {"schema": {
                "type": "object", "required": ["status"]}}}}}}},
    },
    "components": {"schemas": {
        "Item": {"type": "object", "required": ["id", "name"], "properties": {
            "id": {"type": "integer"}, "name": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}}}},
        "User": {"type": "object", "required": ["id", "name"], "properties": {
            "id": {"type": "integer"}, "name": {"type": "string"},
            "nickname": {"type": "string", "nullable": True}}},
    }},
}


def reset() -> None:
    with _LOCK:
        STATE.update({"log": [], "calls": {}, "openapi": True, "introspection": True})


def calls(path: str) -> int:
    with _LOCK:
        return STATE["calls"].get(path, 0)


def requests_to(prefix: str) -> list[dict]:
    with _LOCK:
        return [e for e in STATE["log"] if e["path"].startswith(prefix)]


def page(title: str, body: str, script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 22 backend fixture.\">"
        f"</head><body><main><h1>{title}</h1>{body}</main>{script}</body></html>"
    )


def run_calls(*calls_: str) -> str:
    """A page script that makes the calls one after another and then says so."""
    lines = ";\n".join(f"await {c}" for c in calls_)
    return ("<script>(async () => {\n" + lines + ";\n"
            "document.getElementById('state').textContent = 'finished';\n})();</script>")


def get(path: str) -> str:
    return f"fetch('{path}').then(r => r.text())"


def post(path: str, body: dict) -> str:
    return (f"fetch('{path}', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, "
            f"body: JSON.stringify({json.dumps(body)})}}).then(r => r.text())")


def pages() -> dict[str, str]:
    graphql_page = run_calls(
        post("/graphql", {"query": "{ broken }", "operationName": "Broken"}),
        post("/graphql", {"query": "query Hello { hello }"}),
        post("/api/search", {"query": "shoes"}),  # a search box: "query" is a word here, not GraphQL
    )
    port = STATE["ws_port"]
    sockets = {mode: run_calls(f"new Promise(done => {{ const s = new WebSocket('ws://127.0.0.1:{port}/{mode}'); "
                               "s.onclose = () => done(); s.onerror = () => {}; })")
               for mode in ("clean", "abnormal", "dropped", "errors", "refused")}
    return {
        "/": page("Round 22 app", "<p>Welcome.</p>"),
        "/page/schema": page("Schema", '<p id="state">loading</p>', run_calls(
            get("/api/items/7"), get("/api/users"), get("/api/items/404"), get("/api/health"))),
        "/page/graphql": page("GraphQL", '<p id="state">loading</p>', graphql_page),
        "/page/graphql-post": page("GraphQL by POST", '<p id="state">loading</p>', run_calls(
            post("/v2/graphql", {"query": "query Hello { hello }"}))),
        "/page/flaky": page("Flaky", '<p id="state">loading</p>', run_calls(
            *[get("/api/flaky")] * 8, *[get("/api/steady")] * 8, *[get("/api/rare")] * 3,
            *[get(f"/api/missing/{n}") for n in range(1, 7)])),
        **{f"/page/socket/{mode}": page(f"Socket {mode}", '<p id="state">loading</p>', script)
           for mode, script in sockets.items()},
    }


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

    def counted(self, path: str) -> int:
        """Log the request and return how many times this path was called (the query is not part of the path)."""
        with _LOCK:
            if path != "/favicon.ico":
                STATE["log"].append({"method": self.command, "path": self.path})
            STATE["calls"][path] = STATE["calls"].get(path, 0) + 1
            return STATE["calls"][path]

    def body_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"null")
        except ValueError:
            return None

    def graphql(self, query: str, operation: str = "") -> dict:
        if "__schema" in query:
            if STATE["introspection"]:
                return {"data": {"__schema": {"queryType": {"name": "Query"}}}}
            return {"errors": [{"message": "introspection is disabled"}]}
        if "broken" in query:
            return {"data": None, "errors": [{"message": "Cannot query field \"broken\" on type \"Query\"."}]}
        return {"data": {"hello": "world"}}

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        count = self.counted(path)
        site = pages()
        if path in site:
            self.send(site[path])
        elif path == "/openapi.json" and STATE["openapi"]:
            self.send_json(OPENAPI)
        elif path == "/api/items/7":
            self.send_json({"id": "7", "name": "Widget", "tags": ["a", 2], "extra": True})  # id is a string
        elif path == "/api/items/404":
            self.send_json({"detail": "not found"}, 404)
        elif path == "/api/users":
            self.send_json([{"id": 1, "name": "Ada", "nickname": None, "role": "admin"}, {"id": 2, "name": "Lin"}])
        elif path == "/api/health":
            self.send("ok", 200, "text/plain")
        elif path == "/api/flaky":
            time.sleep(0.02)
            self.send_json({"error": "upstream timeout"} if count % 2 == 0 else {"ok": True},
                           500 if count % 2 == 0 else 200)
        elif path == "/api/steady":  # one failure in eight calls: below the rule
            self.send_json({"error": "blip"} if count == 3 else {"ok": True}, 500 if count == 3 else 200)
        elif path == "/api/rare":  # two failures in three calls: too few calls to judge
            self.send_json({"error": "blip"} if count < 3 else {"ok": True}, 500 if count < 3 else 200)
        elif path.startswith("/api/missing/"):  # many 4xx answers are normal, never filed
            self.send_json({"detail": "no such record"}, 404)
        elif path == "/graphql":
            self.send_json(self.graphql((query.get("query") or [""])[0]))
        elif path == "/v2/graphql":
            self.send_json({"detail": "use POST"}, 405)
        else:
            self.send(page("Not found", "<p>There is nothing here.</p>"), 404)

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        self.counted(path)
        body = self.body_json()
        if path in ("/graphql", "/v2/graphql") and isinstance(body, dict):
            self.send_json(self.graphql(str(body.get("query") or "")))
        elif path == "/api/search":
            self.send_json({"results": [], "errors": ["index is warming up"]})
        else:
            self.send(page("Not found", "<p>There is nothing here.</p>"), 404)


def _socket(connection) -> None:
    path = connection.request.path
    try:
        if path == "/clean":
            connection.send(json.dumps({"type": "tick", "n": 1}))
            # Look-alikes of an error: the words are there, the error is not.
            connection.send(json.dumps({"type": "message", "text": "No error today", "error": None, "errors": []}))
            time.sleep(0.2)
            connection.close(code=1000)
        elif path == "/abnormal":
            connection.send(json.dumps({"type": "tick", "n": 1}))
            time.sleep(0.2)
            connection.close(code=1011, reason="internal error")
        elif path == "/dropped":
            connection.send(json.dumps({"type": "tick", "n": 1}))
            time.sleep(0.2)
            connection.socket.shutdown(socket.SHUT_RDWR)  # no close frame: the browser reports 1006
        elif path == "/errors":
            connection.send(json.dumps({"type": "error", "message": "token expired"}))
            time.sleep(0.2)
            connection.close(code=1000)
    except Exception:
        pass


def _refuse(connection, request):
    if request.path == "/refused":
        return connection.respond(HTTPStatus.FORBIDDEN, "origin not allowed\n")
    return None


class Server(ThreadingHTTPServer):
    ws = None

    def shutdown(self) -> None:
        if self.ws is not None:
            self.ws.shutdown()
        super().shutdown()


def make_server(port: int) -> Server:
    """The HTTP app on ``port``; its WebSocket endpoint is on another port of the same host (STATE["ws_port"])."""
    ws = serve(_socket, "127.0.0.1", 0, process_request=_refuse)
    STATE["ws_port"] = ws.socket.getsockname()[1]
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    server = Server(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.ws = ws
    return server
