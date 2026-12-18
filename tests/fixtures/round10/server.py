"""Pages that reproduce what a run against a Laravel + Vue 3 SPA found (round 10): a start page that sends to a
sign-in form, a sign-in page that sends a signed-in browser on to the dashboard, an optional second step with an
authenticator code, a promotional banner whose link mentions email next to a form with no email field, a settings
page whose text is below the fold inside an app shell that scrolls, the same text cut off for real, and a page with
a hidden loading heading next to the real one."""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

USER = "agent@example.com"
PASSWORD = "letmein-" + "42"
SEEDED = "admin@example.com"  # in the "code", but its password is not known

# totp_secret: base32 secret that turns on a second step with an authenticator code
STATE: dict = {"totp_secret": "", "logins": 0}


def page(title: str, body: str, scripts: str = "", head: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>{head}</head>"
            f"<body>{body}{scripts}</body></html>")


def login_page(error: str = "") -> str:
    return page("Sign in", f"""<main><h1>Sign in</h1>{f'<p class="alert-error" role="alert">{error}</p>' if error else ''}
<form method="post" action="/login"><label>Email <input type="email" name="email" autocomplete="username"></label>
<label>Password <input type="password" name="password" autocomplete="current-password"></label>
<button type="submit">Sign in</button></form></main>""")


TWO_FACTOR = page("Two-step verification", """<main><h1>Two-step verification</h1>
<form method="post" action="/two-factor"><label>Authentication code
<input name="code" inputmode="numeric" autocomplete="one-time-code"></label>
<button type="submit">Verify</button></form></main>""")

BANNER = ('<div class="sub-expiry-banner" role="status">Your plan renews soon. '
          '<a class="sub-expiry-banner__cta" href="/notifications">Review email notifications →</a></div>')

DASHBOARD = page("Dashboard", f"""{BANNER}<main><h1>Dashboard</h1><p>Today's orders</p>
<a href="/logout">Log out</a></main>""")

# No email field here: only the banner's link mentions email.
PROFILE = page("Profile", f"""{BANNER}<main><h1>Profile</h1>
<form><label>Full name <input name="name"></label><button type="button">Save</button></form>
<a href="/notifications" aria-label="Email preferences">Preferences</a></main>""")

# An app shell that hides its overflow, with a scrolling content area: the cost text is below the fold.
SHELL_CSS = """<style>
html, body { margin: 0; height: 100%; }
.shell { height: 100vh; overflow: hidden; display: flex; flex-direction: column; }
.top { height: 60px; flex: none; }
.content { flex: 1; overflow-y: auto; }
.spacer { height: 1100px; }
.card { display: flex; height: 82px; }
</style>"""
VOICE = page("AI Assistant - Voice", """<div class="shell"><div class="top">LeanQA Catering</div>
<div class="content"><h1 class="loading" style="display:none">Loading Dashboard</h1><h1>Voice settings</h1>
<div class="spacer">Standard and Fast answering speed</div>
<div class="card"><p>Fast mode costs 3 credits per minute</p></div></div></div>""", head=SHELL_CSS)

# The same shell without a scrolling area: the text is cut off and nobody can scroll to it.
CLIPPED = page("Clipped", """<div class="shell"><div class="top">LeanQA Catering</div>
<div class="plain"><div class="spacer">Standard and Fast answering speed</div>
<div class="card"><p>Fast mode costs 3 credits per minute</p></div></div></div>""", head=SHELL_CSS)


def totp(secret: str, at: float, step: int = 30) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(at // step)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _session(self) -> str:
        for part in (self.headers.get("cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "sid":
                return value
        return ""

    def _send(self, status: int, body: str, cookie: str = "") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(data)))
        if cookie:
            self.send_header("set-cookie", f"sid={cookie}; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, where: str, cookie: str = "") -> None:
        self.send_response(302)
        self.send_header("location", where)
        self.send_header("content-length", "0")
        if cookie:
            self.send_header("set-cookie", f"sid={cookie}; Path=/; HttpOnly")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path.rstrip("/") or "/"
        signed_in = self._session() == "ok"
        if path == "/":
            self._redirect("/dashboard/main" if signed_in else "/login")
        elif path == "/login":
            if signed_in:
                self._redirect("/dashboard/main")
            else:
                self._send(200, login_page())
        elif path == "/two-factor":
            self._send(200, TWO_FACTOR)
        elif path == "/logout":
            self._redirect("/login", cookie="none")
        elif path in ("/voice", "/clipped"):  # public: what is tested is the text check
            self._send(200, VOICE if path == "/voice" else CLIPPED)
        elif path in ("/dashboard/main", "/profile", "/notifications"):
            if not signed_in:
                self._redirect("/login")
            else:
                self._send(200, {"/dashboard/main": DASHBOARD, "/profile": PROFILE}.get(
                    path, page("Notifications", "<main><h1>Notifications</h1></main>")))
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        length = int(self.headers.get("content-length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if path == "/login":
            if form.get("email") == USER and form.get("password") == PASSWORD:
                STATE["logins"] += 1
                if STATE["totp_secret"]:
                    self._redirect("/two-factor", cookie="half")
                else:
                    self._redirect("/dashboard/main", cookie="ok")
            else:
                self._send(422, login_page("The credentials you entered are incorrect."))
        elif path == "/two-factor":
            now = time.time()
            good = {totp(STATE["totp_secret"], now + d) for d in (-30, 0, 30)} if STATE["totp_secret"] else set()
            if self._session() == "half" and form.get("code") in good:
                self._redirect("/dashboard/main", cookie="ok")
            else:
                self._send(422, TWO_FACTOR.replace("<form", '<p role="alert">That code is not valid.</p><form'))
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
