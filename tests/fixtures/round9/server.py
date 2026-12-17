"""Pages that reproduce what a full run against a Laravel + Vue catering app found (round 9): a home page that
sends visitors to the sign-in page next to a public shop page, a button inside an inert collapsed sidebar, a
"Sign in" button under a heading that contains the same words, a button that does nothing, text that is in the
page but not drawn, a failure next to an alert and a status message, a step indicator with no value, a message
that fades in, a panel behind sign-in whose user is called like a developer tool, an API that refuses the session
cookie, and a page that stays rate-limited."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"home_redirects": False}


def page(title: str, body: str, scripts: str = "", head: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>{head}</head>"
            f"<body><main>{body}</main>{scripts}</body></html>")


HOME = page("Home", "<h1>Welcome to the kitchen</h1><p>Fresh meals for your team.</p><a href='/shop/vegan'>Vegan</a>")

VEGAN = page("Vegan menu", "<h1>Vegan menu</h1><p>Lentil curry, tofu bowl and oat pudding.</p>")

LOGIN = page("Sign in", """<h1>Sign in to your account</h1>
<form method="post" action="/login"><label>Email <input type="email" name="email" autocomplete="username"></label>
<label>Password <input type="password" name="password" autocomplete="current-password"></label>
<button type="submit">Sign in</button></form>""")

# The collapsed sidebar is inert and has no width, but its button still has a box of its own.
SIDEBAR = page("Workspace", """<h1>Workspace</h1>
<aside id="sidebar" inert style="width:0;overflow:hidden;white-space:nowrap">
  <button type="button" style="width:140px;height:32px">Close sidebar</button></aside>
<button type="button" id="open">Open sidebar</button><p>Orders of today</p>""")

# The words of the button are also the start of the heading and of a paragraph before it.
WELCOME = page("Welcome", """<h1>Sign in to your account</h1><p>Sign in to your account to see your orders.</p>
<button type="button" id="go">Sign in</button>""",
               "<script>document.getElementById('go').onclick = () => { location.href = '/dashboard'; };</script>")

DASHBOARD = page("Dashboard", "<h1>Dashboard</h1><p>Your orders</p>")

DEAD = page("Basket", "<h1>Basket</h1><p>Two meals</p><button type='button'>Continue</button>")

# In the page's text, but nowhere a person can read it.
HIDDEN_TEXT = page("Offers", """<h1>Menu of the day</h1><p>Lentil curry</p>
<div style="position:absolute;left:-9999px">Secret offer</div>
<div style="opacity:0">Faded note</div>
<div style="height:0;overflow:hidden"><p>Collapsed terms</p></div>
<span style="position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)">Screen reader hint</span>
<ul class="notes"><li style="display:none">Old note</li><li>New note</li></ul>""")

CONTROLS = page("Checkout", """<h1>Checkout</h1><a href="/">Back to the shop</a>
<label>Coupon <input type="text" name="coupon"></label>
<button type="button">Order now</button> <button type="button">Cancel</button>
<p role="alert" style="color:#900">Card declined</p><div role="status">Draft saved</div>""")

# A step indicator without a value, next to the page's content: not a loader.
STEPS = page("Order assistant", """<section style="min-height:90vh"><h1>Order assistant</h1>
<div role="progressbar" aria-label="Order steps" style="height:6px;background:#ddd"></div>
<p>Step 2 of 4: choose the day and the number of meals for your team.</p>
<button type="button">Next step</button></section>""")

# The same bar alone in a large empty area: a loader, and it never goes away.
SPINNER = page("Reports", """<section style="min-height:90vh">
<div role="progressbar" style="margin:40vh auto;width:50%;height:8px;background:#ccc"></div></section>""")

# The message ends dark on light, and starts as pale grey on white.
FADE = page("Chat", """<h1>Chat</h1><div class="log"><p class="bubble">Your lunch is booked for Tuesday.</p></div>
<button type="button" id="more">Show the next message</button>""", """<script>
document.getElementById('more').onclick = () => {
  const p = document.createElement('p'); p.className = 'bubble'; p.textContent = 'Anything else for Wednesday?';
  document.querySelector('.log').appendChild(p);
};
</script>""", head="""<style>
body { background: #fefefe; }
.bubble { color: rgb(24, 24, 27); background: rgb(243, 244, 248); padding: 8px; animation: appear 1.3s ease-out both; }
@keyframes appear { from { color: #e5e5e5; background: #fefefe; } to { color: rgb(24, 24, 27); background: rgb(243, 244, 248); } }
</style>""")

# A panel behind sign-in. The signed-in user and a customer are called like developer tools; the blog link only
# contains the word "telescope".
PANEL = page("Panel", """<header><button type="button" class="user-menu" aria-haspopup="menu" aria-expanded="false">
<img alt="" src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" width="24" height="24">QA Login</button>
<a href="/logout">Log out</a></header>
<h1>Customers</h1><p class="who"></p><a class="customer" href="/customers/7"></a>
<a href="/blog/telescope-review">Our telescope review</a>""", """<script>
fetch('/api/customers').then(r => r.json()).then(d => {
  document.querySelector('.customer').textContent = d.data[0].name;
  document.querySelector('.who').textContent = 'Loaded';
});
</script>""")

DEBUG = page("Staging", "<h1>Staging</h1><button type='button'>Skip login</button><p>Welcome</p>")

# After signing in, every API call is refused although the browser sends the session cookie.
APP = page("Orders", "<h1>Orders</h1><p class='out'>Loading orders</p><a href='/logout'>Log out</a>", """<script>
Promise.all([fetch('/api/orders'), fetch('/api/profile')]).then(rs => {
  document.querySelector('.out').textContent = 'Orders answered ' + rs.map(r => r.status).join(' and ');
});
</script>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8",
              headers: dict[str, str] | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, where: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(302)
        self.send_header("location", where)
        self.send_header("content-length", "0")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path.rstrip("/") or "/"
        pages = {"/shop/vegan": VEGAN, "/login": LOGIN, "/sidebar": SIDEBAR, "/welcome": WELCOME,
                 "/dashboard": DASHBOARD, "/dead": DEAD, "/hidden-text": HIDDEN_TEXT, "/controls": CONTROLS,
                 "/steps": STEPS, "/spinner": SPINNER, "/fade": FADE, "/panel": PANEL, "/debug": DEBUG, "/app": APP}
        if path == "/":
            if STATE["home_redirects"]:
                self._redirect("/login")
            else:
                self._send(200, HOME)
        elif path in pages:
            self._send(200, pages[path])
        elif path in ("/account", "/orders"):
            self._redirect("/login")
        elif path == "/api/customers":
            self._send(200, json.dumps({"data": [{"id": 7, "name": "Debug Panel", "email": "d@example.com"}]}),
                       "application/json")
        elif path in ("/api/orders", "/api/profile"):
            self._send(401, json.dumps({"message": "Unauthenticated."}), "application/json")
        elif path == "/limited":
            self._send(429, page("Too many requests", "<h1>Too many requests</h1>"), headers={"Retry-After": "1"})
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        self._redirect("/app", {"set-cookie": "session=abc123; Path=/; HttpOnly"})


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
