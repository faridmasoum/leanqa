"""Pages that reproduce what a WordPress plugin test found (round 3): a guided tour opened by the address, a page
that must refuse a role, a JSON API, a Stripe-like payment page whose card fields live in a cross-origin iframe,
third-party scripts and forms next to a scoped widget, controls that should not be reported, and links whose
address is escaped twice."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE: dict[str, object] = {"requests": [], "orders": {}}


def page(title: str, body: str, head: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>{head}</head>"
            f"<body><nav><a href='/'>Home</a> <a href='/tour'>Tour page</a></nav><main>{body}</main></body></html>")


TOUR = page("Tour", "<h1>Builder</h1><p>Build your bot here.</p>", """
<script>
document.addEventListener('DOMContentLoaded', () => {
  const params = new URLSearchParams(location.search);
  // A consent banner: LeanQA closes this one.
  const consent = document.createElement('div');
  consent.id = 'consent';
  consent.setAttribute('role', 'dialog');
  consent.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:50;background:#222;color:#fff;padding:20px';
  consent.innerHTML = '<p>We use cookies to improve the site.</p><button id="ok">Accept</button>';
  document.body.appendChild(consent);
  document.getElementById('ok').onclick = () => consent.remove();
  if (!params.has('tour')) return;
  const tour = document.createElement('div');
  tour.className = 'cm-tour';
  tour.setAttribute('role', 'dialog');
  tour.style.cssText = 'position:fixed;top:120px;left:30%;width:40%;z-index:100;background:#fff;border:1px solid #333;padding:24px';
  tour.innerHTML = '<h2>Welcome to the builder</h2><p>Step 1 of 3</p><button class="skip">Skip</button> <button>Next</button>';
  document.body.appendChild(tour);
  const close = () => {
    tour.remove();
    params.delete('tour');
    history.replaceState(null, '', location.pathname + (params.toString() ? '?' + params : ''));
  };
  tour.querySelector('.skip').onclick = close;
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
});
</script>""")

PAY = page("Checkout", """<h1>Checkout</h1><span class="badge">Test mode</span><p>Pro plan, 10.00</p>
<iframe title="Secure card payment" src="{frame}" style="width:420px;height:260px;border:1px solid #ccc"></iframe>""")

PAY_LIVE = page("Checkout", """<h1>Checkout</h1><p>Pro plan, 10.00</p>
<iframe title="Secure card payment" src="{frame}" style="width:420px;height:260px;border:1px solid #ccc"></iframe>""")

CARD_FRAME = """<!doctype html><html><head><meta charset="utf-8"><title>card</title></head><body>
<form id="f"><input name="number" autocomplete="cc-number" placeholder="Card number">
<input name="expiry" autocomplete="cc-exp" placeholder="MM / YY"><input name="cvc" autocomplete="cc-csc" placeholder="CVC">
<input name="postalCode" autocomplete="postal-code" placeholder="ZIP">
<button type="submit">Pay</button><p id="err" role="alert"></p></form>
<script>
document.getElementById('f').onsubmit = (e) => {
  e.preventDefault();
  const number = document.querySelector('[name=number]').value.replace(/\\D/g, '');
  setTimeout(() => {
    if (number === '4000000000000002') { document.getElementById('err').textContent = 'Your card was declined.'; return; }
    if (number === '4242424242424242') { window.top.location.href = '{parent}/paid'; return; }
    document.getElementById('err').textContent = 'Your card number is invalid.';
  }, 300);
};
</script></body></html>"""

SCOPED = page("Booking", """
<h1>Book an appointment</h1>
<form class="bookly-form" style="background:#fff">
  <label style="color:#ddd">Your name <input name="n"></label>
  <label style="color:#ddd">Phone <input name="p"></label>
  <button style="color:#eee;background:#fff">Book</button>
</form>
<div id="chatomatic-root"><p style="color:#ccc;background:#fff">Chat with us</p></div>
<script src="/vendor/pixel.js"></script>
""")
PIXEL = "window.rdt = function () { throw new Error('Function rdt not implemented.'); }; rdt('init');"

CONTROLS = page("Appearance", """
<h1>Appearance</h1>
<form id="look"><label>Colour <input id="colour" name="colour" value="#336699"></label>
<button type="submit" id="save" disabled>Save changes</button></form>
<form id="never"><label>Name <input id="name" name="name" value="x"></label>
<button type="submit" id="stuck" disabled>Apply</button></form>
<div role="group" aria-label="Billing period">
  <button aria-pressed="true" class="period">Monthly</button>
  <button aria-pressed="false" class="period" id="yearly">Yearly</button>
</div>
<p id="price">10 per month</p>
<button id="help-open" aria-expanded="false">Help</button>
<aside id="help" hidden><h2>Help</h2><button class="faq">Do credits expire?</button>
<button class="faq">What costs credits?</button></aside>
<div aria-hidden="true" style="position:fixed;left:-9999px"><button>Hidden helper</button></div>
<script>
const save = document.getElementById('save');
document.getElementById('colour').addEventListener('input', () => { save.disabled = false; });
document.getElementById('look').onsubmit = (e) => { e.preventDefault(); save.disabled = true; };
for (const b of document.querySelectorAll('.period')) b.onclick = () => {
  if (b.getAttribute('aria-pressed') === 'true') return;  // already selected: nothing to do
  for (const o of document.querySelectorAll('.period')) o.setAttribute('aria-pressed', String(o === b));
  document.getElementById('price').textContent = b.textContent === 'Yearly' ? '100 per year' : '10 per month';
};
document.getElementById('help-open').onclick = () => {
  const help = document.getElementById('help');
  help.hidden = !help.hidden;
  document.getElementById('help-open').setAttribute('aria-expanded', String(!help.hidden));
};
for (const q of document.querySelectorAll('.faq')) q.onclick = () => q.insertAdjacentHTML('afterend', '<p>Answer.</p>');
</script>
""")

EXPORT = page("Leads", """<h1>Leads</h1>
<a id="export" href="/export?action=export_leads&amp;amp;_wpnonce=abc123">Export leads</a>
<a href="/leads?page=2">Next page</a>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def send(self, status: int, body: str, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        self.do_GET()

    def role(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "role":
                return value
        return ""

    def other_origin(self) -> str:
        """The same server under another host name: a different origin, like js.stripe.com."""
        host = self.headers.get("Host") or ""
        _, _, port = host.partition(":")
        return f"http://localhost:{port}" if host.startswith("127.0.0.1") else f"http://127.0.0.1:{port}"

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        STATE["requests"].append(self.path)  # type: ignore[union-attr]
        here = f"http://{self.headers.get('Host')}"
        if path == "/":
            self.send(200, page("Home", "<h1>Home</h1><p>Round three.</p>"))
        elif path == "/tour":
            self.send(200, TOUR)
        elif path == "/settings":  # only an admin may see it
            if self.role() == "admin":
                self.send(200, page("Settings", "<h1>Settings</h1>"))
            else:
                self.send(403, page("Forbidden", "<h1>Sorry, you are not allowed to access this page.</h1>"))
        elif path == "/open":
            self.send(200, page("Open", "<h1>Open to all</h1>"))
        elif path == "/as":  # sign in as a role
            role = (query.get("role") or [""])[0]
            self.send(302, "", headers={"Location": "/", "Set-Cookie": f"role={role}; Path=/"})
        elif path == "/api/balance":
            order = STATE["orders"].get((query.get("id") or [""])[0])  # type: ignore[union-attr]
            if order is None:
                self.send(404, '{"error": "no such order"}', "application/json")
            else:
                self.send(200, json.dumps({"id": order["id"], "balance": order["credits"]}), "application/json")
        elif path == "/pay":
            self.send(200, PAY.replace("{frame}", f"{self.other_origin()}/card-frame?parent={here}"))
        elif path == "/pay-live":
            self.send(200, PAY_LIVE.replace("{frame}", f"{self.other_origin()}/card-frame?parent={here}"))
        elif path == "/card-frame":
            self.send(200, CARD_FRAME.replace("{parent}", (query.get("parent") or [""])[0]))
        elif path == "/paid":
            self.send(200, page("Paid", "<h1>Payment received</h1>"))
        elif path == "/slow":  # a slow first byte
            import time

            time.sleep(1.0)
            self.send(200, page("Slow", "<h1>Slow page</h1>"))
        elif path == "/scoped":
            self.send(200, SCOPED)
        elif path == "/vendor/pixel.js":
            self.send(200, PIXEL, "application/javascript")
        elif path == "/appearance":
            self.send(200, CONTROLS)
        elif path == "/leads":
            self.send(200, EXPORT if self.role() == "admin" else page("Leads", "<h1>Leads</h1>"))
        elif path.startswith("/admin/"):  # protected: signed-out visitors are sent to sign in
            if self.role():
                self.send(200, page("Admin", f"<h1>{path}</h1>"))
            else:
                from urllib.parse import quote

                self.send(302, "", headers={"Location": f"/wp-login.php?redirect_to={quote(path, safe='')}&reauth=1"})
        elif path == "/wp-login.php":
            self.send(200, page("Log In", '<h1>Log in</h1><form method="post"><input name="log" placeholder="user">'
                                '<input type="password" name="pwd"><button>Log In</button></form>'))
        elif path == "/export":
            self.send(400, "bad request")
        else:
            self.send(404, page("Not found", "<h1>404</h1>"))

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        path = urlsplit(self.path).path
        STATE["requests"].append(f"POST {self.path}")  # type: ignore[union-attr]
        if path == "/api/buy":
            if self.role() != "admin":
                self.send(401, '{"code": "rest_forbidden"}', "application/json")
                return
            data = json.loads(raw or "{}")
            order = {"id": len(STATE["orders"]) + 7, "plan": data.get("plan"), "credits": 500}  # type: ignore[arg-type]
            STATE["orders"][str(order["id"])] = order  # type: ignore[index]
            self.send(200, json.dumps(order), "application/json")
        else:
            self.send(404, "{}", "application/json")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
