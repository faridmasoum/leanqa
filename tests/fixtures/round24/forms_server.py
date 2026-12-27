"""An admin-like site for round 24: a side menu with links on every page and a form on most pages. The "Appearance"
menu link has a click handler that sends the browser to Themes, so a click on it does not land on /appearance (the
way a WordPress admin menu can). "Tools" is a plain link. Posted forms are answered with a page of their own, so a
form test leaves the page it started on."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

SAVED: list[str] = []
LOCK = threading.Lock()

MENU = """<nav id="adminmenu" aria-label="Main menu"><ul>
<li><a href="/page-a">Page A</a></li>
<li><a href="/appearance" onclick="location.href='/themes'; return false;">Appearance</a></li>
<li><a href="/tools">Tools</a></li>
</ul></nav>"""

FORMS = {
    "/page-a": ("Page A", "Only page A shows this sentence.", "Save settings A", "/save-a"),
    "/appearance": ("Appearance", "Colours and fonts of the site.", "Save appearance", "/save-appearance"),
    "/themes": ("Themes", "The themes this site can use.", "Save themes", "/save-themes"),
    "/tools": ("Tools", "Import and export.", "Run tool", "/save-tools"),
}


def page(title: str, body: str) -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 24 forms fixture.\"></head>"
        f"<body>{MENU}<main><h1>{title}</h1>{body}</main></body></html>"
    )


def form_page(path: str) -> str:
    title, line, button, action = FORMS[path]
    form = (f'<form method="post" action="{action}"><label for="n">Site name</label>'
            '<input id="n" name="name" type="text" required>'
            '<label for="e">Admin email</label><input id="e" name="email" type="email">'
            f'<button type="submit">{button}</button></form>')
    return page(title, f"<p>{line}</p>{form}")


def reset() -> None:
    with LOCK:
        SAVED.clear()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def send(self, body: str, status: int = 200) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path == "/":
            self.send(page("Dashboard", "<p>Welcome to the admin.</p>"))
        elif path in FORMS:
            self.send(form_page(path))
        else:
            self.send(page("Not found", "<p>Nothing here.</p>"), 404)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        with LOCK:
            SAVED.append(path)
        self.send(page("Saved", f"<p>Saved through {path}.</p>"))


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
