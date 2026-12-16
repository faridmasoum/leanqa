"""Pages that reproduce what an agent found while testing a catering app (round 4): a page whose text means the
opposite of a check, an app that fails to mount, a field whose suggestions do not react to clicks, a change that
needs confirming (409, then the same request again), an endpoint that answers 404 for "nothing pending", validation
messages about a password, and an endpoint that fails once and then works."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict[str, object] = {"submitted": 0, "confirmed": False, "flaky": 0, "pending_404": True}


def page(title: str, body: str, head: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>{head}</head>"
            f"<body><nav><a href='/'>Home</a></nav><main>{body}</main></body></html>")


HOME = page("Home", "<h1>Catering</h1><p>Orders and menus.</p>")

ORDER = page("Order 1042", """<h1>Order 1042</h1><h2>Change this order</h2>
<p>Three trays of sandwiches.</p><button type="button">Edit</button>""")

CRASH = page("Dashboard", "<h1 id='title'></h1><div id='app'></div>", """
<script>
window.addEventListener('load', () => {
  setTimeout(() => {
    function loop(n) { return loop(n + 1) + 1; }
    try { loop(0); } catch (e) { throw new Error('Failed to mount dashboard-app: ' + e.message); }
  }, 50);
});
</script>""")

SUGGEST = page("Search", """<h1>Find a dish</h1>
<form method="get" action="/search-done">
  <label for="q">Dish</label>
  <input id="q" name="q" role="combobox" aria-expanded="false" aria-controls="list" autocomplete="off">
  <ul id="list" role="listbox" hidden></ul>
  <button type="submit">Search</button>
</form>""", """
<script>
document.addEventListener('DOMContentLoaded', () => {
  const q = document.getElementById('q'), list = document.getElementById('list');
  q.addEventListener('input', () => {
    // Suggestions that only show what matches: clicking one does nothing, and no option is ever active.
    list.innerHTML = ['Pasta salad', 'Pasta bake'].map(t => '<li role="option">' + t + '</li>').join('');
    list.hidden = false;
    q.setAttribute('aria-expanded', 'true');
  });
});
</script>""")

SEARCH_DONE = page("Searched", "<h1>Search submitted</h1>")

STATUS = page("Order status", """<h1>Order 1042</h1>
<button type="button" id="cancel">Mark cancelled</button>
<div id="confirm" role="dialog" hidden><p>This order is already paid. Cancel it anyway?</p>
<button type="button" id="yes">Yes, cancel</button></div>
<p id="result"></p>""", """
<script>
document.addEventListener('DOMContentLoaded', () => {
  const send = (confirmed) => fetch('/api/orders/1042/status', {
    method: 'PATCH', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({status: 'cancelled', confirmed}),
  });
  document.getElementById('cancel').onclick = async () => {
    const answer = await send(false);
    if (answer.status === 409) document.getElementById('confirm').hidden = false;
  };
  document.getElementById('yes').onclick = async () => {
    const answer = await send(true);
    document.getElementById('confirm').hidden = true;
    if (answer.ok) document.getElementById('result').textContent = 'Order cancelled';
  };
});
</script>""")

LOGIN = page("Sign in", """<h1>Sign in</h1><p>Welcome.</p>""", """
<script>fetch('/api/login/pending-company-selection').then(r => r.json()).catch(() => {});</script>""")

RULES = page("Register", "<h1>Register</h1><p id='out'></p>", """
<script>
fetch('/api/register', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})
  .then(r => r.json()).then(j => { document.getElementById('out').textContent = JSON.stringify(j); });
fetch('/api/rules').then(r => r.json());
</script>""")

FLAKY = page("Menu", "<h1>Menu</h1><p id='out'></p>", """
<script>
const get = () => fetch('/api/menu').then(r => r.ok ? r.json() : null);
get().then(() => get()).then(m => { if (m) document.getElementById('out').textContent = 'Menu loaded'; });
</script>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, value: object) -> None:
        self._send(status, json.dumps(value), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        pages = {"/": HOME, "/order": ORDER, "/crash": CRASH, "/suggest": SUGGEST, "/search-done": SEARCH_DONE,
                 "/status": STATUS, "/login": LOGIN, "/register": RULES, "/menu": FLAKY}
        if path in pages:
            if path == "/search-done":
                STATE["submitted"] = int(STATE["submitted"]) + 1  # type: ignore[call-overload]
            return self._send(200, pages[path])
        if path == "/api/login/pending-company-selection":
            if STATE["pending_404"]:
                return self._json(404, {"success": False, "message": "nothing pending"})
            return self._json(200, {"pending": []})
        if path == "/api/rules":
            return self._json(200, {"rules": {"password": "required|min:8", "email": "required|email"},
                                    "labels": {"password": "Password"}})
        if path == "/api/menu":
            STATE["flaky"] = int(STATE["flaky"]) + 1  # type: ignore[call-overload]
            if int(STATE["flaky"]) % 2 == 1:  # type: ignore[call-overload]
                return self._json(500, {"error": "database is busy"})
            return self._json(200, {"items": ["Soup"]})
        if path == "/favicon.ico":
            return self._send(204, "")
        return self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/register":
            return self._json(422, {"errors": {"password": "The password must be at least 8 characters.",
                                               "email": "The email field is required."}})
        return self._json(404, {"error": "no such endpoint"})

    def do_PATCH(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if urlsplit(self.path).path == "/api/orders/1042/status":
            if not body.get("confirmed"):
                return self._json(409, {"needs_confirmation": True})
            return self._json(200, {"status": "cancelled"})
        return self._json(404, {"error": "no such endpoint"})


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
