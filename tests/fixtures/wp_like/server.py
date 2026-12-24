"""A small site that answers like WordPress with the Chatomatic plugin active (see ``chatomatic/``), for the problems
found while testing a WordPress plugin through LeanQA, and for load tests.

* ``/wp-login.php``: the WordPress sign-in form (``#user_login``, ``#user_pass``, ``#wp-submit``). Account
  ``admin`` / ``ADMIN_PASSWORD``. ``/wp-login.php?action=logout&_wpnonce=...`` ends the session on a plain GET, as
  WordPress does, and is linked from every admin page (``#wpadminbar``).
* ``/wp-admin/...`` without a session redirects to ``/wp-login.php?reauth=1``. A second account, ``sam`` /
  ``SUBSCRIBER_PASSWORD``, has no rights in the plugin.
* ``/wp-json/``: a REST index like WordPress's. As in WordPress, a request is signed in only with its session's
  nonce in ``X-WP-Nonce`` (``/wp-admin/admin-ajax.php?action=rest-nonce`` gives it). Routes of ``chatomatic/v1``:
  ``admin/flow-ai/review`` (admin only), ``conversations/(?P<id>\\d+)`` (wrongly open to any signed-in user),
  ``stats`` (registered in a loop, so not in the code; wrongly open to everyone), ``widget`` (public on purpose),
  ``export`` (requires ``format``: 400 without it, checked before the rights; then admin only).
* The admin menu also lists ``chatomatic-reports``, a screen the code registers in a loop.
* ``admin.php?page=chatomatic``: tabs, a list of conversations (a visitor called "QA Free Test"), and a script of
  another plugin that throws (third-party).
* ``admin.php?page=chatomatic-appearance``: "Save changes" is disabled until a field changes.
* ``admin.php?page=chatomatic-upgrade``: "Your plan" is disabled because it is the current plan (it says so).
* ``admin.php?page=chatomatic-setup``: the plugin's own script throws while rendering; only the header shows.
* ``/load/fast``, ``/load/slow`` (slower with more requests in flight), ``/load/limited`` (HTTP 429 over a rate),
  ``/load/counter`` (POST; a read-modify-write without a lock: a burst loses updates).

Every request is logged in ``REQUESTS`` (method, path with query). Run it with ``python server.py 8767``.
"""

from __future__ import annotations

import json
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ADMIN_USER = "admin"
ADMIN_PASSWORD = "Sup3r-Secret-Pa55"
REQUESTS: list[tuple[str, str]] = []
SUBSCRIBER_USER = "sam"
SUBSCRIBER_PASSWORD = "Sub-Scr1ber-Pa55"
SESSIONS: dict[str, str] = {}  # token -> user
NONCES: dict[str, str] = {}  # token -> its REST nonce
STATE = {"in_flight": 0, "counter": 0, "limited": [], "captcha": False}  # captcha: the sign-in form shows one
LOCK = threading.Lock()
LIMIT_PER_S = 20

ADMIN = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title} ‹ Site — WordPress</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body class="wp-admin">
<div id="wpadminbar"><a href="/wp-admin/">Dashboard</a>
<a href="/wp-admin/profile.php">Howdy, admin</a>
<a href="/wp-login.php?action=logout&amp;_wpnonce={nonce}">Log Out</a></div>
<nav id="adminmenu" aria-label="Main menu"><ul>
<li><a href="/wp-admin/admin.php?page=chatomatic">Chatomatic</a></li>
<li><a href="/wp-admin/admin.php?page=chatomatic-appearance">Appearance</a></li>
<li><a href="/wp-admin/admin.php?page=chatomatic-upgrade">Upgrade</a></li>
<li><a href="/wp-admin/admin.php?page=chatomatic-setup">Setup wizard</a></li>
<li><a href="/wp-admin/admin.php?page=chatomatic-reports">Reports</a></li>
<li><a href="/wp-admin/post-new.php">Add New Post</a></li>
</ul></nav>
<main id="wpbody-content"><div class="wrap"><h1>{title}</h1>{body}</div></main>
{scripts}</body></html>"""

DASHBOARD = """<div role="tablist"><button role="tab" aria-selected="true" onclick="show('inbox')">Inbox</button>
<button role="tab" aria-selected="false" onclick="show('stats')">Stats</button></div>
<section id="inbox"><h2>Conversations</h2><table><tbody>
<tr><td><button type="button" onclick="this.closest('tr').classList.toggle('open')">QA Free Test</button></td><td>2 messages</td></tr>
<tr><td><button type="button" onclick="this.closest('tr').classList.toggle('open')">Maria</button></td><td>1 message</td></tr>
</tbody></table></section><section id="stats" hidden><p>12 chats this week</p></section>
<script>function show(id){for(const s of document.querySelectorAll('section'))s.hidden=s.id!==id;}</script>"""

APPEARANCE = """<form method="post" action="/wp-admin/admin.php?page=chatomatic-appearance">
<label for="color">Widget colour</label><input id="color" name="color" value="#3366ff">
<label for="greeting">Greeting</label><input id="greeting" name="greeting" value="Hi there">
<p class="submit"><button type="submit" id="save" disabled>Save changes</button></p></form>
<script>for (const f of document.querySelectorAll('form input')) f.addEventListener('input', () => {
  document.getElementById('save').disabled = false; });</script>"""

UPGRADE = """<div class="plans"><div class="plan"><h2>Free</h2>
<button type="button" disabled aria-describedby="free-note">Your plan</button>
<p id="free-note">This is your current plan.</p></div>
<div class="plan"><h2>Pro</h2><button type="button" onclick="this.textContent='Thanks!'">Upgrade</button></div></div>"""

SETUP = """<div id="chatomatic-setup-root"></div>"""

PUBLIC = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Site</title>
<meta name="description" content="A WordPress site"><meta name="viewport" content="width=device-width, initial-scale=1">
</head><body><header><a href="/">Site</a> <a href="/about/">About</a></header>
<main><h1>{title}</h1><p>Welcome.</p></main>
<div id="chatomatic-widget" role="complementary" aria-label="Chat"><button type="button">Chat with us</button></div>
<script src="/wp-content/plugins/chatomatic/build/widget.js"></script></body></html>"""

LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Log In ‹ Site — WordPress</title></head>
<body class="login"><main><h1>Log In</h1>{error}
<form name="loginform" id="loginform" action="/wp-login.php" method="post">
<p><label for="user_login">Username or Email Address</label>
<input type="text" name="log" id="user_login" autocomplete="username"></p>
<p><label for="user_pass">Password</label><input type="password" name="pwd" id="user_pass" autocomplete="current-password"></p>
<input type="hidden" name="redirect_to" value="{redirect}">{captcha}
<p class="submit"><input type="submit" name="wp-submit" id="wp-submit" value="Log In"></p></form></main></body></html>"""

CAPTCHA = """<div class="g-recaptcha" data-sitekey="x" style="width:304px;height:78px;border:1px solid #ccc">
I'm not a robot</div>"""

SCRIPTS = {
    "/wp-content/plugins/chatomatic/build/widget.js": "window.chatomaticWidget = true;",
    "/wp-content/plugins/chatomatic/build/admin.js": "window.chatomaticAdmin = true;",
    # The setup wizard crashes while rendering, like a React app reading a missing prop.
    "/wp-content/plugins/chatomatic/build/setup.js":
        "(function render(){ const steps = undefined; document.title = 'Setup'; return steps[0].key; })();",
    # Another plugin on the same site that throws: not what is under test.
    "/wp-content/plugins/other-pixel/pixel.js":
        "console.error('pixel: consent missing'); (function(){ null.track(); })();",
    # /shop/ (round 11): a store plugin's pixel logs and throws; the plugin under test throws too.
    "/wp-content/plugins/reddit-for-woocommerce/pixel.js":
        "console.error('Function rdt not implemented'); (function(){ null.rdt(); })();",
    "/wp-content/plugins/chatomatic/build/shop.js":
        "setTimeout(function(){ (function cart(){ const items = undefined; return items.length; })(); }, 50);",
}


REST_ROUTES = {
    "/": {"namespace": "", "methods": ["GET"]},
    "/chatomatic/v1": {"namespace": "chatomatic/v1", "methods": ["GET"]},
    "/chatomatic/v1/admin/flow-ai/review": {"namespace": "chatomatic/v1", "methods": ["GET", "POST"]},
    "/chatomatic/v1/conversations/(?P<id>\\d+)": {"namespace": "chatomatic/v1", "methods": ["GET"]},
    "/chatomatic/v1/stats": {"namespace": "chatomatic/v1", "methods": ["GET"]},
    "/chatomatic/v1/widget": {"namespace": "chatomatic/v1", "methods": ["GET"]},
    "/chatomatic/v1/export": {"namespace": "chatomatic/v1", "methods": ["GET"],
                              "args": {"format": {"required": True, "type": "string"}}},
    "/wp/v2/users": {"namespace": "wp/v2", "methods": ["GET"]},
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:  # quiet
        pass

    def _session(self) -> str | None:
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "wordpress_logged_in" and value in SESSIONS:
                return value
        return None

    def _rest_user(self) -> str:
        """As WordPress: the session counts for the REST API only with its nonce."""
        token = self._session()
        if token and self.headers.get("X-WP-Nonce") == NONCES.get(token):
            return SESSIONS[token]
        return ""

    def _rest(self, route: str, query: dict[str, list[str]], body: dict) -> None:
        user = self._rest_user()
        method = self.command

        def answer(status: int, data: object) -> None:
            self.send(status, json.dumps(data), content_type="application/json")

        def denied() -> None:
            answer(401 if not user else 403, {"code": "rest_forbidden", "message": "Sorry, you are not allowed."})

        if route in ("", "/"):
            return answer(200, {"name": "Site", "namespaces": list(dict.fromkeys(
                r["namespace"] for r in REST_ROUTES.values())), "routes": {
                pattern: {"namespace": r["namespace"], "methods": r["methods"], "endpoints": [
                    {"methods": r["methods"], "args": r.get("args", {})}]} for pattern, r in REST_ROUTES.items()}})
        if route == "/chatomatic/v1/admin/flow-ai/review" and method in ("GET", "POST"):
            return answer(200, {"reviews": []}) if user == ADMIN_USER else denied()
        if route.startswith("/chatomatic/v1/conversations/") and method == "GET":
            return answer(200, {"id": 1, "visitor": "Maria"}) if user else denied()
        if route == "/chatomatic/v1/stats" and method == "GET":
            return answer(200, {"chats": 12})
        if route == "/chatomatic/v1/widget" and method == "GET":
            return answer(200, {"greeting": "Hi there"})
        if route == "/chatomatic/v1/export" and method == "GET":
            if not (query.get("format") or body.get("format")):
                return answer(400, {"code": "rest_missing_callback_param", "message": "Missing parameter: format"})
            return answer(200, {"rows": []}) if user == ADMIN_USER else denied()
        if route == "/wp/v2/users" and method == "GET":
            return answer(200, [])
        answer(404, {"code": "rest_no_route", "message": "No route was found matching the URL and request method."})

    def send(self, status: int, body: str, headers: dict[str, str] | None = None,
             content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        REQUESTS.append((self.command, self.path))
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        if path.startswith("/load/"):
            return self._load(path, query)
        if path in SCRIPTS:
            return self.send(200, SCRIPTS[path], content_type="application/javascript")
        if path == "/wp-login.php":
            if query.get("action") == ["logout"]:
                token = self._session()
                if token:
                    SESSIONS.pop(token, None)
                return self.send(302, "", {"Location": "/wp-login.php?loggedout=true",
                                           "Set-Cookie": "wordpress_logged_in=; Path=/; Max-Age=0"})
            return self.send(200, LOGIN.format(error="", redirect=(query.get("redirect_to") or ["/wp-admin/"])[0],
                                               captcha=CAPTCHA if STATE["captcha"] else ""))
        if path.startswith("/wp-json"):
            return self._rest(path.removeprefix("/wp-json").rstrip("/") or "/", query, {})
        if path == "/" and "rest_route" in query:
            return self._rest(query["rest_route"][0].rstrip("/") or "/", query, {})
        if path == "/wp-admin/admin-ajax.php" and query.get("action") == ["rest-nonce"]:
            token = self._session()
            return self.send(200 if token else 400, NONCES.get(token, "0") if token else "0",
                             content_type="text/plain")
        if path.startswith("/wp-admin"):
            if not self._session():
                return self.send(302, "", {"Location": f"/wp-login.php?redirect_to={self.path}&reauth=1"})
            return self._admin(path, query)
        if path == "/shop/":
            return self.send(200, PUBLIC.format(title="Shop").replace(
                "</body>", '<script src="/wp-content/plugins/reddit-for-woocommerce/pixel.js"></script>'
                '<script src="/wp-content/plugins/chatomatic/build/shop.js"></script></body>'))
        if path in ("/", "/about/", "/about"):
            return self.send(200, PUBLIC.format(title="About" if "about" in path else "Home"))
        if path == "/favicon.ico":
            return self.send(204, "")
        return self.send(404, PUBLIC.format(title="Page not found"))

    def _admin(self, path: str, query: dict[str, list[str]]) -> None:
        page = (query.get("page") or [""])[0]
        nonce = secrets.token_hex(5)
        scripts = '<script src="/wp-content/plugins/chatomatic/build/admin.js"></script>'
        if path in ("/wp-admin", "/wp-admin/", "/wp-admin/index.php"):
            title, body = "Dashboard", "<p>Welcome to WordPress.</p>"
        elif path == "/wp-admin/profile.php":
            title, body = "Profile", "<p>Username: admin</p>"
        elif path == "/wp-admin/post-new.php":
            title, body = "Add New Post", "<label for='t'>Title</label><input id='t'>"
        elif path == "/wp-admin/options-general.php" and page == "chatomatic-settings":
            title, body = "Chatomatic settings", "<p>General settings.</p>"
        elif path == "/wp-admin/admin.php" and page == "chatomatic":
            title, body = "Chatomatic", DASHBOARD
            scripts += '<script src="/wp-content/plugins/other-pixel/pixel.js"></script>'
        elif path == "/wp-admin/admin.php" and page == "chatomatic-appearance":
            title, body = "Appearance", APPEARANCE
        elif path == "/wp-admin/admin.php" and page == "chatomatic-upgrade":
            title, body = "Upgrade", UPGRADE
        elif path == "/wp-admin/admin.php" and page == "chatomatic-reports":
            title, body = "Reports", "<p>12 chats this week.</p>"
        elif path == "/wp-admin/admin.php" and page == "chatomatic-setup":
            title, body = "Setup wizard", SETUP
            scripts += '<script src="/wp-content/plugins/chatomatic/build/setup.js"></script>'
        else:
            return self.send(404, ADMIN.format(title="Not found", body="", nonce=nonce, scripts=""))
        self.send(200, ADMIN.format(title=title, body=body, nonce=nonce, scripts=scripts))

    def do_POST(self) -> None:  # noqa: N802
        REQUESTS.append((self.command, self.path))
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode() if length else ""
        parts = urlsplit(self.path)
        if parts.path.startswith("/load/"):
            return self._load(parts.path, parse_qs(parts.query))
        if parts.path == "/wp-login.php":
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            accounts = {ADMIN_USER: ADMIN_PASSWORD, SUBSCRIBER_USER: SUBSCRIBER_PASSWORD}
            if form.get("log") in accounts and form.get("pwd") == accounts[form.get("log")]:
                token = secrets.token_hex(8)
                SESSIONS[token] = form["log"]
                NONCES[token] = secrets.token_hex(5)
                return self.send(302, "", {"Location": form.get("redirect_to") or "/wp-admin/",
                                           "Set-Cookie": f"wordpress_logged_in={token}; Path=/; HttpOnly"})
            return self.send(200, LOGIN.format(error="<div id='login_error'>Error: the password is incorrect.</div>",
                                               redirect="/wp-admin/", captcha=""))
        if parts.path == "/wp-admin/admin.php":
            return self.send(302, "", {"Location": self.path + "&saved=1"})
        if parts.path.startswith("/wp-json"):
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                body = {}
            return self._rest(parts.path.removeprefix("/wp-json").rstrip("/") or "/", parse_qs(parts.query),
                              body if isinstance(body, dict) else {})
        self.send(404, "")

    def do_PUT(self) -> None:  # noqa: N802
        self.do_POST()

    def do_DELETE(self) -> None:  # noqa: N802
        self.do_POST()

    # --- load-test endpoints ------------------------------------------------------------------------------------
    def _load(self, path: str, query: dict[str, list[str]]) -> None:
        with LOCK:
            STATE["in_flight"] += 1
            in_flight = STATE["in_flight"]
        try:
            if path == "/load/fast":
                return self.send(200, "ok", content_type="text/plain")
            if path == "/load/slow":
                time.sleep(min(0.002 * in_flight * in_flight, 2.0))  # degrades with concurrency
                return self.send(200, "slow ok", content_type="text/plain")
            if path == "/load/limited":
                now = time.time()
                with LOCK:
                    STATE["limited"] = [t for t in STATE["limited"] if now - t < 1.0]
                    over = len(STATE["limited"]) >= LIMIT_PER_S
                    if not over:
                        STATE["limited"].append(now)
                if over:
                    return self.send(429, "slow down", {"Retry-After": "1", "Server": "cloudflare", "CF-RAY": "x1"},
                                     content_type="text/plain")
                return self.send(200, "ok", content_type="text/plain")
            if path == "/load/counter":
                if self.command == "POST":
                    value = STATE["counter"]
                    time.sleep(0.05)  # read, think, write: concurrent writes overwrite each other
                    STATE["counter"] = value + 1
                    return self.send(201, json.dumps({"counter": STATE["counter"]}), content_type="application/json")
                return self.send(200, json.dumps({"counter": STATE["counter"]}), content_type="application/json")
            if path == "/load/error":
                return self.send(500, "boom", content_type="text/plain")
            return self.send(404, "", content_type="text/plain")
        finally:
            with LOCK:
                STATE["in_flight"] -= 1


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256  # load tests open many connections at once


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return Server(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    make_server(int(sys.argv[1]) if len(sys.argv) > 1 else 8767).serve_forever()
