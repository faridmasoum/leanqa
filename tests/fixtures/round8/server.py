"""Pages that reproduce what a run against a catering app found (round 8): a chat whose input shows only after a
toggle and whose transcript keeps the earlier question, a step-progress bar that is not a loader next to a real
loading layer, a red validation bubble after an order for a Saturday, a home page reached with a query, a sign-in
page, and an API route group that answers 429 with rate-limit headers."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"home_is_login": False, "account_redirects": False}


def page(title: str, body: str, scripts: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
            f"<body><main>{body}</main>{scripts}</body></html>")


HOME = page("Home", "<h1>Welcome to the kitchen</h1><p>Fresh meals for your team.</p>"
                    "<a href='/shop'>Shop</a> <a href='/chat'>Chat</a>")

SHOP = page("Shop", "<h1>Catalogue</h1><p>Vegan menu</p><p>Classic menu</p>")

LOGIN = page("Sign in", """<h1>Sign in</h1>
<form method="post" action="/login"><label>Email <input type="email" name="email" autocomplete="username"></label>
<label>Password <input type="password" name="password" autocomplete="current-password"></label>
<button type="submit">Sign in</button></form>""")

# The step indicator is a determinate progress bar inside the main area (a large box): not a loader. The message
# input is shown only after "Type a message or ask something" is clicked. The transcript keeps the user's earlier
# question, so a whole-page expect_no_text on "Saturday" fails even once the newest reply is fine.
CHAT = page("Assistant", """<section class="wizard" style="min-height:90vh">
<h1>Order assistant</h1>
<div role="progressbar" aria-valuenow="2" aria-valuemin="1" aria-valuemax="4" aria-label="Order steps"
     style="height:6px;background:#ddd"><div style="width:50%;height:6px;background:#3a3"></div></div>
<p>Step 2 of 4</p>
<div class="transcript">
  <div class="message user">Do you deliver on Saturday?</div>
  <div class="message bot">We deliver Monday to Friday.</div>
</div>
<button type="button" class="compose">Type a message or ask something</button>
<form class="composer" hidden><input type="text" placeholder="Your message" name="msg"></form>
</section>""", """<script>
document.querySelector('.compose').onclick = () => {
  document.querySelector('.composer').hidden = false;
  document.querySelector('.compose').hidden = true;
};
document.querySelector('.composer').onsubmit = (e) => {
  e.preventDefault();
  const input = document.querySelector('.composer input');
  const add = (cls, text) => { const d = document.createElement('div'); d.className = 'message ' + cls;
    d.textContent = text; document.querySelector('.transcript').appendChild(d); };
  add('user', input.value);
  setTimeout(() => add('bot', 'Your lunch is booked for Tuesday.'), 200);
  input.value = '';
};
</script>""")

# A real loading layer: a fixed box over the page with a busy progress bar, which never goes away.
LOADER = page("Dashboard", """<h1>Dashboard</h1><p>Numbers</p>
<div class="overlay" style="position:fixed;inset:0;background:#fff">
  <div role="progressbar" aria-valuenow="30" aria-valuemin="0" aria-valuemax="100"
       style="margin:40vh auto;width:50%;height:8px;background:#ccc"></div>
</div>""")

# Ordering for a Saturday shows a red validation bubble and no confirmation.
ORDER = page("Order", """<h1>Order lunch</h1>
<form class="order"><label>Day <select name="day"><option>Tuesday</option><option>Saturday</option></select></label>
<button type="submit">Place order</button></form>
<div class="result"></div>""", """<script>
document.querySelector('.order').onsubmit = (e) => {
  e.preventDefault();
  const day = document.querySelector('select').value;
  document.querySelector('.result').innerHTML = day === 'Saturday'
    ? '<div class="bubble bubble-error" style="color:#fff;background:#c00">The kitchen does not operate on Saturdays</div>'
    : '<p>Order confirmed</p>';
};
</script>""")

# The page asks the API once; the API's sign-in route group is rate-limited.
RATE = page("Company", "<h1>Choose a company</h1><p class='out'></p>", """<script>
fetch('/api/login/pending-company-selection').then(r => {
  document.querySelector('.out').textContent = 'answer ' + r.status;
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

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        if path == "/":
            self._send(200, LOGIN if STATE["home_is_login"] else HOME)
        elif path == "/shop":
            self._send(200, SHOP)
        elif path == "/chat":
            self._send(200, CHAT)
        elif path == "/loader":
            self._send(200, LOADER)
        elif path == "/order":
            self._send(200, ORDER)
        elif path == "/rate":
            self._send(200, RATE)
        elif path == "/login":
            self._send(200, LOGIN)
        elif path == "/account":
            self.send_response(302)
            self.send_header("location", "/login")
            self.send_header("content-length", "0")
            self.end_headers()
        elif path == "/api/login/pending-company-selection":
            self._send(429, json.dumps({"message": "Too Many Attempts."}), "application/json",
                       {"Retry-After": "1", "X-RateLimit-Limit": "5", "X-RateLimit-Remaining": "0"})
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        self._send(200, page("Sign in", "<h1>Sign in</h1><p role='alert'>These credentials do not match.</p>"))


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
