"""Pages that reproduce round 11: a chat widget drawn in an open shadow root (its question appears late), the same
widget with another text, a widget in a closed shadow root, a chat panel that opens empty and fills later, and the
SPA, dev-server and storage pages of the second report."""

from __future__ import annotations

import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE: dict = {"contrast_fixed": False}


def page(title: str, body: str, head: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>{head}</head>"
            f"<body>{body}</body></html>")


CHROME = """<a href="#main" style="position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden">Skip to content</a>
<nav><a href="/">Blog</a> <a href="/">Opening hours</a></nav>"""


def widget(text: str, delay_ms: int = 400, mode: str = "open") -> str:
    """A chat widget in a shadow root of #chat-root whose text and Send button appear after ``delay_ms``."""
    return page("Widget", CHROME + f"""<main id="main"><h1>Shop</h1><p>Our products.</p></main>
<div id="chat-root"></div>
<script>
const root = document.getElementById('chat-root').attachShadow({{mode: '{mode}'}});
root.innerHTML = '<style>.panel{{position:fixed;right:16px;bottom:16px;width:300px;padding:12px;background:#fff;'
  + 'border:1px solid #333}}</style><div class="panel"><div class="body">Connecting</div>'
  + '<div class="foot"><input aria-label="Message"><button class="send">Send</button></div></div>';
window.sent = 0;
root.querySelector('.send').addEventListener('click', () => {{ window.sent++; root.querySelector('.body').textContent = 'Sent'; }});
setTimeout(() => {{ root.querySelector('.body').textContent = {text!r}; }}, {delay_ms});
</script>""")


def panel(fill_ms: int) -> str:
    """A launcher that opens a full-height chat panel in a shadow root: header at once, body after ``fill_ms``
    (never when negative)."""
    fill = (f"setTimeout(() => {{ body.innerHTML = '<p>Hi! How can I help?</p><button>Order status</button>'; }}, "
            f"{fill_ms});") if fill_ms >= 0 else ""
    return page("Panel", CHROME + f"""<main id="main"><h1>Shop</h1><button id="open">Open chat</button></main>
<div id="chat-root"></div>
<script>
const root = document.getElementById('chat-root').attachShadow({{mode: 'open'}});
document.getElementById('open').addEventListener('click', () => {{
  root.innerHTML = '<div class="panel" role="dialog" aria-label="Chat" style="position:fixed;inset:0;background:#fff">'
    + '<header style="height:48px;border-bottom:1px solid #ccc"><h2 style="margin:0">Chat</h2></header>'
    + '<div class="body" style="min-height:300px"></div></div>';
  const body = root.querySelector('.body');
  {fill}
}});
</script>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str, status: int = 200, headers: dict | None = None, server: str | None = None) -> None:
        """``server``: the Server header ("" for none, like PHP's built-in server; None for Python's own)."""
        data = body.encode()
        if server is None:
            self.send_response(status)
        else:
            self.send_response_only(status)
            self.send_header("Date", self.date_time_string())
            if server:
                self.send_header("Server", server)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        path = parts.path
        if path == "/":
            self.send(page("Home", CHROME + "<main id='main'><h1>Home</h1><p>Welcome.</p></main>"))
        elif path == "/widget":
            self.send(widget("What is your full name?"))
        elif path == "/widget-other":
            self.send(widget("Hello there, pick a topic"))
        elif path == "/closed":
            self.send(widget("What is your full name?", mode="closed"))
        elif path.startswith("/app/"):
            # An SPA: every /app/ address serves the same shell; its router sends /app/orders on to
            # /app/main?dash_tab=list after a moment, without a page load.
            self.send(page("Dashboard", """<nav><a href="/app/main?dash_tab=list">List</a></nav><main id="view"></main>
<script>
function render() {
  const view = document.getElementById('view');
  if (location.pathname === '/app/orders') { view.innerHTML = '<p>Loading orders</p>'; return; }
  view.innerHTML = '<h1>Orders</h1><button id="filters">Show filters</button><p id="state"></p>';
  document.getElementById('filters').onclick = () => { document.getElementById('state').textContent = 'Filters shown'; };
}
render();
if (location.pathname === '/app/orders')
  setTimeout(() => { history.replaceState(null, '', '/app/main?dash_tab=list'); render(); }, 300);
</script>"""))
        elif path == "/event-log":
            # Two low-contrast toolbar labels and a footer note; contrast_fixed fixes the labels.
            faint = "color:#000" if STATE["contrast_fixed"] else "color:#bbb"
            self.send(page("Event log", f"""<main><h1>Event log</h1>
<div class="toolbar"><span id="from" style="{faint}">From date</span> <span id="to" style="{faint}">To date</span>
<span id="size" style="color:#bbb">Page size</span></div>
<p>Events.</p></main><footer><span style="color:#ccc">Footer note 2026</span></footer>"""))
        elif path in ("/drawer", "/drawer-2"):
            # A sidebar collapse toggle that opens the site's navigation as an overlay drawer with no dialog role;
            # the footer note is low-contrast on every page.
            self.send(page("Drawer", f"""<header><button id="toggle" aria-label="Toggle sidebar">Menu</button></header>
<main><h1>Voice assistants {path}</h1><p>Settings for voice.</p></main>
<aside id="drawer" class="sidebar" hidden style="position:fixed;inset:0 30% 0 0;background:#fff;z-index:50">
<ul><li><a href="/drawer">Voice</a></li><li><a href="/drawer-2">Chat</a></li><li><a href="/">Orders</a></li>
<li><a href="/">Sales</a></li></ul></aside>
<footer><span style="color:#ccc">(c) 2026 Catermi</span></footer>
<script>document.getElementById('toggle').onclick = () => {{ document.getElementById('drawer').hidden = false; }};</script>"""))
        elif path in ("/slow-php", "/slow-nginx"):
            time.sleep(1.9)  # a slow first byte
            php = path == "/slow-php"
            self.send(page("Slow", "<main><h1>Slow page</h1><p>Report.</p></main>"),
                      headers={"X-Powered-By": "PHP/8.3.4"} if php else {}, server="" if php else "nginx")
        elif path in ("/team", "/team-2", "/one-missing"):
            # Avatars under /storage/ refused (a fresh worktree without the storage link); /one-missing has a
            # single missing upload on one page.
            imgs = ('<img src="/uploads/old-logo.png" alt="Logo" width="40" height="40">' if path == "/one-missing"
                    else f'<img src="/storage/users/{path[1:]}-a.png" alt="A" width="40" height="40">'
                         '<img src="/storage/users/shared.png" alt="B" width="40" height="40">')
            self.send(page("Team", f"<main><h1>Team {path}</h1>{imgs}</main>"))
        elif path.startswith(("/storage/", "/uploads/")):
            self.send("forbidden", 403 if path.startswith("/storage/") else 404)
        elif path == "/menu":
            # The plan depends on the host the site is opened on (a license registered to one address).
            paid = (self.headers.get("Host") or "").startswith("localhost")
            self.send(page("Menu", "<main><h1>Menu</h1><button>Start chat</button>"
                                   + ("<button>Upgrade to Pro</button>" if paid else "") + "</main>"))
        elif path == "/panel":
            self.send(panel(int(query.get("fill", ["3000"])[0])))
        else:
            self.send(page("Not found", "<h1>Not found</h1>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)

