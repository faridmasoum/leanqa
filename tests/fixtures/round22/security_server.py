"""Three small sites for the security audit.

``weak``: no hardening headers, a loose policy, cookies without SameSite, files that must not be served, CORS that
trusts any origin. ``clean``: the same pages done properly (including look-alikes that must stay quiet: a nonce next
to 'unsafe-inline', a CORS allow-list, a wildcard without credentials). ``soft``: a site that answers 200 with its own
page for every path, so a probe for a file must find nothing there.
"""

from __future__ import annotations

import base64
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"log": [], "peers": {}}  # peers: site -> the address of another site its pages load files from
_LOCK = threading.Lock()

# Plain words only: the tests check that none of these ever reaches a report.
ENV_VALUE = "plain-words-only-value"
GIT_VALUE = "another-plain-words-value"
ENV_FILE = (f"APP_NAME=Demo\nAPP_ENV=production\nDB_HOST=db.internal\nDB_PASSWORD={ENV_VALUE}\nMAIL_HOST=smtp.internal\n")
GIT_CONFIG = (f"[core]\n\trepositoryformatversion = 0\n[remote \"origin\"]\n"
              f"\turl = https://deploy:{GIT_VALUE}@example.invalid/shop.git\n")
GIT_HEAD = "ref: refs/heads/main\n"
DS_STORE = b"\x00\x00\x00\x01Bud1" + b"\x00" * 64
SERVER_STATUS = "<html><head><title>Apache Status</title></head><body><h1>Apache Server Status for demo</h1></body></html>"
PHPINFO = "<html><head><title>phpinfo()</title></head><body><h1>PHP Version 8.2.0</h1></body></html>"
PHP_SOURCE = "<?php\n$settings = ['debug' => true];\necho 'hello';\n"
LIB_JS = "window.libLoaded = true;\n"
LIB_CSS = "body { margin: 0; }\n"
LIB_HASH = "sha256-" + base64.b64encode(hashlib.sha256(LIB_JS.encode()).digest()).decode()
ALLOWED_ORIGIN = "https://app.example.test"

PROBED = ("/.env", "/.git/config", "/.git/HEAD", "/.DS_Store", "/server-status", "/phpinfo.php", "/index.php.bak",
          "/.env.bak")
WEAK_FILES = {
    "/.env": (ENV_FILE, "text/plain"), "/.env.bak": (ENV_FILE, "application/octet-stream"),
    "/.git/config": (GIT_CONFIG, "text/plain"), "/.git/HEAD": (GIT_HEAD, "text/plain"),
    "/.DS_Store": (DS_STORE, "application/octet-stream"), "/server-status": (SERVER_STATUS, "text/html"),
    "/phpinfo.php": (PHPINFO, "text/html"), "/index.php.bak": (PHP_SOURCE, "text/plain"),
}


def reset() -> None:
    with _LOCK:
        STATE["log"] = []


def requests_to(site: str) -> list[dict]:
    with _LOCK:
        return [e for e in STATE["log"] if e["site"] == site]


def page(title: str, body: str, head: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 22 security fixture.\">{head}"
        f"</head><body><main><h1>{title}</h1>{body}</main></body></html>"
    )


def home_body(site: str) -> tuple[str, str]:
    peer = STATE["peers"].get(site, "")
    if site == "weak":
        head = f'<script src="{peer}/lib.js"></script><link rel="stylesheet" href="{peer}/lib.css">'
        links = ('<p><a href="https://example.org/docs" target="_blank">Docs</a> '
                 '<a href="/about" target="_blank">About</a></p>')
    else:
        head = (f'<script src="{peer}/lib.js" integrity="{LIB_HASH}" crossorigin="anonymous"></script>'
                f'<link rel="stylesheet" href="{peer}/lib.css" integrity="sha256-{"A" * 43}=" crossorigin="anonymous">')
        links = ('<p><a href="https://example.org/docs" target="_blank" rel="noopener noreferrer">Docs</a> '
                 '<a href="/about" target="_blank">About</a> <a href="https://example.org/terms">Terms</a></p>')
    return head, "<p>Welcome to the fixture shop.</p>" + links


def clean_headers(site: str) -> dict[str, str]:
    peer = STATE["peers"].get(site, "")
    return {
        "Content-Security-Policy": (f"default-src 'self'; script-src 'self' {peer} 'nonce-r22' 'unsafe-inline'; "
                                    "object-src 'none'; base-uri 'self'; frame-ancestors 'self'"),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        # An allow-list with credentials is fine: only this one origin is answered.
        "Access-Control-Allow-Origin": ALLOWED_ORIGIN, "Access-Control-Allow-Credentials": "true",
        "Vary": "Origin",
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    @property
    def site(self) -> str:
        return self.server.site  # type: ignore[attr-defined]

    def record(self) -> str:
        path = urlsplit(self.path).path
        if path != "/favicon.ico":
            with _LOCK:
                STATE["log"].append({"site": self.site, "method": self.command, "path": path,
                                     "host": self.headers.get("Host", ""), "origin": self.headers.get("Origin", ""),
                                     "cookie": self.headers.get("Cookie", "")})
        return path

    def send(self, body: str | bytes, status: int = 200, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None, cookies: list[str] | None = None) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = self.record()
        site = self.site
        if path in ("/lib.js", "/lib.css"):
            body, kind = (LIB_JS, "text/javascript") if path == "/lib.js" else (LIB_CSS, "text/css")
            return self.send(body, 200, kind, {"Access-Control-Allow-Origin": "*"})
        if site == "soft":
            return self.soft(path)
        if site == "weak" and path in WEAK_FILES:
            body, kind = WEAK_FILES[path]
            return self.send(body, 200, kind)
        headers = clean_headers(site) if site != "weak" else {}
        cookies = self.cookies(site)
        origin = self.headers.get("Origin", "")
        if path == "/":
            head, body = home_body(site)
            if site == "weak":
                headers = {"Referrer-Policy": "unsafe-url",
                           "Content-Security-Policy": "default-src * 'unsafe-inline'; script-src 'self' 'unsafe-inline' "
                                                      "'unsafe-eval' https:"}
            return self.send(page("Home", body, head), headers=headers, cookies=cookies)
        if path == "/login":
            form = ('<form method="post" action="/login"><p><label for="email">Email</label> '
                    '<input id="email" name="email" type="email"></p><p><label for="password">Password</label> '
                    '<input id="password" name="password" type="password"></p><button>Sign in</button></form>')
            return self.send(page("Sign in", form), headers=headers)
        if path == "/meta-referrer":  # the policy set in the page instead of a header
            meta = '<meta name="referrer" content="no-referrer">'
            return self.send(page("Meta", "<p>Policy in the page.</p>", meta), headers=headers)
        if path == "/about":
            return self.send(page("About", "<p>About this shop.</p>"), headers=headers)
        if path == "/cors/star":  # any origin with credentials (browsers refuse it, but it is a wrong setting)
            headers = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Credentials": "true"}
            return self.send(page("Star", "<p>Open to everyone.</p>"), headers=headers)
        if path == "/cors/reflect":  # whatever origin asks is answered, with credentials
            headers = {"Access-Control-Allow-Credentials": "true"}
            if origin:
                headers["Access-Control-Allow-Origin"] = origin
            return self.send(page("Reflect", "<p>Open to every asker.</p>"), headers=headers)
        if path == "/cors/public":  # a public file: any origin, no credentials
            return self.send(page("Public", "<p>Public data.</p>"), headers={
                **{k: v for k, v in headers.items() if not k.startswith("Access-Control")},
                "Access-Control-Allow-Origin": "*"})
        self.send(page("Not found", "<p>There is nothing here.</p>"), 404, headers=headers)

    def cookies(self, site: str) -> list[str]:
        if site == "weak":
            return ["sid=one; Path=/", "theme=dark; Path=/", "ad_id=7; Path=/; SameSite=None",
                    "auth_sid=two; Path=/; SameSite=None"]
        return ["sid=one; Path=/; HttpOnly; SameSite=Lax", "theme=dark; Path=/; SameSite=Lax",
                "ad_id=7; Path=/; SameSite=None; Secure", "old=gone; Path=/; Max-Age=0"]

    def soft(self, path: str) -> None:
        """Every path is 200 with the site's own page, or a short plain note: never one of the probed files."""
        headers = clean_headers("soft")
        if path.startswith("/."):
            return self.send(f"Nothing at {path}.\nstatus=missing\n", 200, "text/plain", headers)
        body = (f"<p>No page at {path}. Lines such as DB_HOST=localhost and [core] belong in a manual, not here.</p>"
                "<p>APP_ENV=production</p><p>DB_PASSWORD=example</p><p>MAIL_HOST=smtp</p><p>[core]</p>")
        self.send(page("Page not found", body), 200, headers=headers, cookies=self.cookies("clean"))

    def refuse(self) -> None:
        self.record()
        self.send("no", 405)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = refuse  # noqa: N815

    def do_HEAD(self) -> None:  # noqa: N802
        self.record()
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


def make_server(port: int, site: str) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.site = site  # type: ignore[attr-defined]
    return httpd

