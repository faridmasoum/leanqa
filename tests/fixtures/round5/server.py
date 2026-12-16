"""Pages that reproduce what a full sweep of a Laravel + Vue app found (round 5). Each page holds the false positive
next to a real defect of the same kind, so a test proves the check is quiet about the first and still finds the
second: a hidden image, a skip link, a collapsed sidebar, a modal opened on purpose, a loading screen, a button that
asks for the same data again, menu items that look like developer words, and a small app with two roles.

STATE switches behaviour: ``login_as_admin`` makes every sign-in land on the admin account (the wrong user);
``loader_forever`` keeps the loading screen up. REQUESTS logs "METHOD path" of every request."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE: dict[str, object] = {"login_as_admin": False, "loader_forever": False, "slug": "leanqa-kitchen",
                            "contact": 0, "today": 0}
REQUESTS: list[str] = []
ACCOUNTS = {"admin@example.com": ("admin", "admin-pass-1"), "sales@example.com": ("sales", "sales-pass-1")}

SR_ONLY = ("position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);"
           "white-space:nowrap;border:0")


def page(title: str, body: str, head: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='viewport' content='width=device-width, initial-scale=1'>{head}</head>"
            f"<body><nav><a href='/'>Home</a></nav><main id='main'>{body}</main></body></html>")


# A company picker that opens over the page on load: a click on the page behind it times out.
COVERED = page("Orders", """<h1>Orders</h1><button id='new-order'>New order</button>
<div class='backdrop' style='position:fixed;inset:0;background:rgba(0,0,0,.4);display:flex;align-items:center;
justify-content:center'><div role='dialog' aria-modal='true' aria-labelledby='pick' style='background:#fff;padding:2em'>
<h2 id='pick'>Choose a company</h2><button onclick="this.closest('.backdrop').remove()">Acme</button></div></div>""")

# Test ids in data-test (Vue / Cypress style) and data-cy, not data-testid.
TEST_IDS = page("Test ids", """<h1>Test ids</h1><button data-test='save-menu'
onclick="document.getElementById('out').textContent='Saved'">Save</button>
<button data-cy='clear-menu' onclick="document.getElementById('out').textContent='Cleared'">Clear</button>
<p id='out'></p>""")

HOME = page("Kitchen", "<h1>LeanQA Kitchen</h1><p>Orders, menus and packing.</p>")

# 1. An empty <img src=""> inside a closed modal is not a broken image; a visible one that fails is.
HIDDEN_IMAGE = page("Gallery", """<h1>Gallery</h1>
<div id="viewer" role="dialog" aria-modal="true" style="display:none"><img src="" alt="Selected photo"></div>
<img src="/missing-photo.png" alt="Dish of the day" width="200" height="120">""")

# 2. A skip link for screen readers (clipped to 1px) is not covered; a button under a transparent layer is.
SKIP_LINK = page("Orders", f"""<a href="#main" class="sr-only" style="{SR_ONLY}">Skip to content</a>
<h1>Orders</h1>
<div style="position:relative;width:260px;height:60px">
  <button id="refresh" onclick="document.getElementById('out').textContent = 'Refreshed'">Refresh orders</button>
  <div style="position:absolute;inset:0;z-index:5"></div>
</div><p id="out"></p>""")

# 3. «Close sidebar» in a collapsed, inert sidebar is not stuck; «Continue», disabled for good, is.
SIDEBAR = page("Checkout", """
<aside id="side" inert style="position:fixed;left:0;top:0;bottom:0;width:0;overflow:hidden">
  <div style="width:240px;padding:12px"><button disabled style="width:200px">Close sidebar</button></div>
</aside>
<h1>Checkout</h1><p>Review your order.</p>
<button id="continue" disabled style="width:100%;padding:12px">Continue</button>""")

# 4. A modal the page opens on purpose: the buttons behind it are out of reach by design.
OPEN_MODAL = page("Menu planner", """<h1>Menu planner</h1>
<button>Add dish</button><button>Print menu</button><button>Share menu</button>
<div role="dialog" aria-modal="true" aria-labelledby="slot-title"
     style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:100">
  <div style="background:#fff;margin:80px auto;width:340px;padding:16px">
    <h2 id="slot-title">Choose a delivery slot</h2>
    <div role="tablist"><button role="tab" aria-selected="true">Morning</button>
    <button role="tab" aria-selected="false" onclick="this.setAttribute('aria-selected','true')">Evening</button></div>
  </div>
</div>""")

# 5. A loading screen after a click is not a dialog that cannot be closed.
LOADING = page("Dashboard", """<h1>Welcome</h1>
<button id="open" onclick="openDashboard()">Open dashboard</button><div id="board"></div>
<script>
function openDashboard() {
  const cover = document.createElement('div');
  cover.id = 'loader';
  cover.setAttribute('style', 'position:fixed;inset:0;background:#fff;z-index:50;display:flex;align-items:center;justify-content:center');
  cover.innerHTML = '<p>Loading Dashboard…</p>';
  document.body.append(cover);
  if (!__FOREVER__) setTimeout(() => { cover.remove(); document.getElementById('board').textContent = 'Board ready'; }, 1500);
}
</script>""")

# 6. «Today» asks for the same data again (same date, same answer): a request, no visible change. «Dead» does nothing.
TODAY = page("Packer", """<h1>Packing list</h1>
<button id="today">Today</button> <button id="dead">Dead</button>
<p id="list">3 boxes</p>
<script>
document.getElementById('today').onclick = () => fetch('/api/packer?date=2026-12-15').then((r) => r.json())
  .then((d) => { const el = document.getElementById('list'); if (el.textContent !== d.text) el.textContent = d.text; });
</script>""")

# 7b. Dish names and customer emails that start like developer words are data; a [DEV] button and a debug bar are not.
MENU = page("Menu", """<h1>Menu</h1>
<section class="dishes">
  <div class="dish"><h3>Dev's Special</h3><button class="order">Dev's Special</button></div>
  <div class="dish"><h3>QA Burger</h3><button class="order">QA Burger</button></div>
  <div class="dish"><h3>Debug Fries</h3><button class="order">Debug Fries</button></div>
</section>
<p>Questions? <a href="mailto:dev.user@example.com">dev.user@example.com</a></p>
<button id="devskip">[DEV] Skip login</button>
<div class="phpdebugbar" style="position:fixed;bottom:0;left:0;right:0;height:30px;background:#eee">Debugbar</div>""")

LOGIN = page("Sign in", """<h1>Sign in</h1>
<form method="post" action="/login">
  <label for="email">Email</label><input id="email" name="email" type="email" autocomplete="username">
  <label for="password">Password</label><input id="password" name="password" type="password">
  <button type="submit">Sign in</button>
</form>""")


def dashboard(user: str) -> str:
    return page("Dashboard", f"<h1>Dashboard</h1><p>Welcome back.</p><p><a href='/contact'>Contact</a> "
                f"<a href='/settings'>Shop settings</a></p><span hidden data-user='{user}'></span>")


CONTACT = page("Contact", """<h1>Contact us</h1>
<form method="post" action="/contact">
  <label for="name">Name</label><input id="name" name="name" required>
  <label for="message">Message</label><textarea id="message" name="message" required></textarea>
  <button type="submit">Send</button>
</form>""")


def settings_page() -> str:
    return page("Shop settings", f"""<h1>Shop settings</h1>
<form method="post" action="/settings">
  <label for="shop_name">Shop name</label><input id="shop_name" name="shop_name" value="LeanQA Kitchen">
  <label for="slug">Shop address (slug)</label><input id="slug" name="slug" value="{STATE['slug']}">
  <button type="submit">Save</button>
</form>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8",
              headers: dict[str, str] | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, value: object) -> None:
        self._send(status, json.dumps(value), "application/json")

    def _user(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "user" and value in ACCOUNTS:
                return value
        return ""

    def _redirect(self, where: str, cookie: str = "") -> None:
        headers = {"Location": where}
        if cookie:
            headers["Set-Cookie"] = cookie
        self._send(302, "", headers=headers)

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path
        REQUESTS.append(f"GET {path}")
        pages = {"/": HOME, "/hidden-image": HIDDEN_IMAGE, "/skip-link": SKIP_LINK, "/sidebar": SIDEBAR,
                 "/open-modal": OPEN_MODAL, "/today": TODAY, "/menu": MENU, "/login": LOGIN,
                 "/covered": COVERED, "/test-ids": TEST_IDS}
        if path in pages:
            return self._send(200, pages[path])
        if path == "/loading":
            return self._send(200, LOADING.replace("__FOREVER__", "true" if STATE["loader_forever"] else "false"))
        if path == "/api/packer":
            STATE["today"] = int(STATE["today"]) + 1  # type: ignore[call-overload]
            return self._json(200, {"date": parse_qs(parts.query).get("date", [""])[0], "text": "3 boxes"})
        if path == "/api/version":
            return self._json(200, {"version": "1.2.3", "commit": "abc1234"})
        if path == "/api/user":
            user = self._user()
            return self._json(200, {"email": user, "role": ACCOUNTS[user][0]}) if user else \
                self._json(401, {"message": "Unauthenticated."})
        if path == "/logout":
            return self._redirect("/login", "user=; Path=/; Max-Age=0")
        user = self._user()
        if path == "/dashboard":
            return self._send(200, dashboard(user)) if user else self._redirect("/login")
        if path == "/contact":
            return self._send(200, CONTACT) if user else self._redirect("/login")
        if path == "/settings":
            return self._send(200, settings_page()) if user else self._redirect("/login")
        if path.startswith("/admin/"):
            if user and ACCOUNTS[user][0] == "admin":
                return self._send(200, page("Admin", f"<h1>Admin {path}</h1><p>Only for admins.</p>"))
            return self._redirect("/login")
        if path == f"/shop/{STATE['slug']}":
            return self._send(200, page("Shop", "<h1>LeanQA Kitchen shop</h1>"))
        self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        REQUESTS.append(f"POST {path}")
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if path == "/login":
            email = form.get("email", "")
            account = ACCOUNTS.get(email)
            if STATE["login_as_admin"]:  # the bug: whoever signs in gets the admin's session
                email, account = "admin@example.com", ACCOUNTS["admin@example.com"]
            elif not account or account[1] != form.get("password"):
                return self._send(200, LOGIN.replace("<h1>Sign in</h1>", "<h1>Sign in</h1><p role='alert'>Wrong "
                                                     "email or password.</p>"))
            return self._redirect("/dashboard", f"user={email}; Path=/")
        if path == "/contact":
            STATE["contact"] = int(STATE["contact"]) + 1  # type: ignore[call-overload]
            return self._send(200, page("Sent", "<h1>Thanks</h1><p>Your message was sent.</p>"))
        if path == "/settings":
            STATE["slug"] = form.get("slug") or STATE["slug"]
            return self._redirect("/settings")
        self._send(404, page("Not found", "<h1>Not found</h1>"))


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    make_server(8085).serve_forever()
