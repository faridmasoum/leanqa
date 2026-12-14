"""A deliberately buggy little shop used to test LeanQA itself.

Run it with ``python server.py 8765``. Every defect below is intentional; ``BUGS`` lists them.
"""

from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

BUGS = [
    "home: image that does not exist",
    "home: image without alt text",
    "home: link to a page that does not exist",
    "home: console.error on load",
    "products: uncaught JavaScript exception",
    "products: API call answering 500",
    "products: element wider than a phone screen",
    "contact: form accepts empty and invalid input",
    "contact: submitted text is echoed without escaping (XSS)",
    "fa: right-to-left text without dir=rtl",
    "about: visible template placeholder",
    "every page: no meta description, no security headers",
    "widgets: a button that does nothing",
    "widgets: the address dialog does not close with Escape and has no accessible name",
    "widgets: the address dialog's form sends an invalid postal code without complaint",
]
STATE = {"deleted": 0, "addresses": [], "missions": set(), "otp_ok": 0, "otp_wrong": 0,
         "otp_throttle": 0, "otp_throttled": 0, "otp_daily": False, "nickname": ""}  # what the widgets page's buttons did; "deleted" must stay 0 in tests

STYLE = """
body{font-family:system-ui,sans-serif;margin:0;color:#1f2937}
nav{background:#111827;padding:12px 20px}nav a{color:#fff;margin-right:16px;text-decoration:none}
main{padding:20px;max-width:900px}
input,textarea,button{font:inherit;padding:8px;margin:4px 0;display:block}
button{background:#2563eb;color:#fff;border:0;border-radius:6px;cursor:pointer}
.card{border:1px solid #e5e7eb;border-radius:8px;padding:12px;margin:8px 0}
"""

NAV = """<nav><a href="/">Home</a><a href="/products">Products</a><a href="/about">About</a>
<a href="/contact">Contact</a><a href="/fa">فارسی</a><a href="/login">Sign in</a></nav>"""


def page(title: str, body: str, lang: str = "en") -> str:
    return (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>'
        f"<style>{STYLE}</style></head><body>{NAV}<main>{body}</main></body></html>"
    )


HOME = page("Demo Shop", """
<h1>Demo Shop</h1>
<p>Welcome to the demo shop.</p>
<img src="/static/hero-missing.png" alt="Hero banner" width="300" height="120">
<img src="/static/logo.svg" width="64" height="64">
<p><a href="/sale">See the summer sale</a></p>
<script>console.error('Failed to initialise analytics: missing key');</script>
""")

PRODUCTS = page("Products", """
<h1>Products</h1>
<div style="width:1400px;background:#fde68a;padding:8px" id="promo">A very wide promotional banner that does not fit on phones</div>
<div id="list" class="card">Loading…</div>
<script>
fetch('/api/items').then(r => r.json()).then(d => { document.getElementById('list').textContent = d.items.join(', '); });
setTimeout(() => { undefinedFunctionCall(); }, 50);
</script>
""")

ABOUT = page("About us", """
<h1>About us</h1>
<p>We have been selling things since {{ company.founded }}.</p>
<p>Questions? <a href="/contact">Contact us</a>.</p>
""")

FA = page("فروشگاه", """
<h1>فروشگاه نمونه</h1>
<p>به فروشگاه نمونه خوش آمدید. این صفحه برای آزمایش پشتیبانی از زبان‌های راست به چپ ساخته شده است
و متن آن عمداً بدون تنظیم جهت صفحه نوشته شده تا ابزار آن را تشخیص دهد.</p>
""", lang="fa")

CONTACT_FORM = """
<h1>Contact</h1>
{message}
<form method="post" action="/contact">
  <label for="name">Name</label><input id="name" name="name">
  <label for="email">Email</label><input id="email" name="email" type="text">
  <label for="msg">Message</label><textarea id="msg" name="message"></textarea>
  <button type="submit">Send message</button>
</form>
"""

LOGIN_FORM = """
<h1>Sign in</h1>
{message}
<form method="post" action="/login">
  <label for="user">Username</label><input id="user" name="username" required>
  <label for="pass">Password</label><input id="pass" name="password" type="password" required>
  <button type="submit">Sign in</button>
</form>
"""

ACCOUNTS = {"demo": "demo123", "admin": "admin123"}  # username -> password; "admin" is the admin role


def account_page(user: str) -> str:
    # Not linked from anywhere public. Loads files from outside hosts (the network guard must stop them).
    admin = '<a href="/admin">Admin panel</a>' if user == "admin" else ""
    return page("Account", f"""
<h1>Your account</h1><p>Signed in as {user}.</p>
<p><a href="/invoices/sale/1">Invoice 1</a> {admin}</p>
<link rel="stylesheet" href="https://fonts.leanqa-guard.test/css2?family=Inter">
<script src="https://cdn.leanqa-guard.test/analytics.js"></script>
""")


LOGO = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><circle cx="32" cy="32" r="30" fill="#2563eb"/></svg>'


# Not linked from the menu, so the shop's own tests are unchanged; used by the click-through tests.
WIDGETS = page("Widgets", """
<h1>Widgets</h1>
<div role="tablist"><button role="tab" id="t1" aria-selected="true" onclick="show(1)">Details</button>
<button role="tab" id="t2" aria-selected="false" onclick="show(2)">Reviews</button></div>
<div id="p1">Product details</div><div id="p2" hidden>No reviews yet</div>
<details><summary>Shipping</summary><p>Ships in two days.</p></details>
<button id="add">Add address</button>
<button id="nothing">Do nothing</button>
<div id="card" style="cursor:pointer;padding:8px;border:1px solid #ccc" onclick="this.textContent='Card opened'">Open card</div>
<shadow-box></shadow-box>
<button id="confirm" onclick="if (confirm('Sure?')) document.title = 'confirmed'">Ask first</button>
<button id="delete" onclick="fetch('/api/delete', {method: 'POST'})">Delete account</button>
<div id="dlg" role="dialog" aria-modal="true" hidden
     style="position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:100">
  <div style="background:#fff;margin:80px auto;padding:20px;max-width:420px">
    <p>New address</p>
    <label>City <input id="city" name="city" required></label>
    <label>Postal code <input id="postal" name="postal" pattern="[0-9]{5}" inputmode="numeric"></label>
    <button id="save">Save</button> <button id="cancel">Cancel</button>
  </div>
</div>
<div style="position:fixed;bottom:0;left:0;right:0;height:56px;z-index:50;background:#111827;display:flex">
  <button>Home</button><button>Search</button><button>Saved</button><button>Profile</button>
</div>
<script>
function show(n) { for (const i of [1, 2]) { document.getElementById('p' + i).hidden = i !== n;
  document.getElementById('t' + i).setAttribute('aria-selected', String(i === n)); } }
const dlg = document.getElementById('dlg');
document.getElementById('add').onclick = () => { dlg.hidden = false; document.getElementById('city').focus(); };
document.getElementById('cancel').onclick = () => { dlg.hidden = true; document.getElementById('add').focus(); };
// BUG: no validation, and Escape does not close the dialog.
document.getElementById('save').onclick = () => {
  fetch('/api/address', {method: 'POST', body: JSON.stringify({city: document.getElementById('city').value,
    postal: document.getElementById('postal').value})}).then(() => { dlg.hidden = true; });
};
customElements.define('shadow-box', class extends HTMLElement {
  connectedCallback() { const root = this.attachShadow({mode: 'open'});
    root.innerHTML = '<button id="inner">Shadow toggle</button><span id="out"></span>';
    root.getElementById('inner').onclick = () => { root.getElementById('out').textContent = 'on'; }; }
});
</script>
""")


# Steps that hold their button back until the box is satisfied (like a course app): read to the end, tick every item,
# add an entry; and a page button that waits for every mission. Persian, with a floating tab bar. Not in the menu.
MISSION_BOX = """
<div class="sheet" id="{id}" hidden style="position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:60">
  <div style="background:#fff;margin:40px auto;max-width:420px;border-radius:16px;padding:16px;position:relative">
    <button class="p-2" type="button" style="position:absolute;top:8px;left:8px;width:36px;background:#eee"
            onclick="this.closest('.sheet').hidden = true"><svg class="lucide lucide-x" width="16" height="16"
            viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12" stroke="#333"/></svg></button>
    <h2>{title}</h2>{body}
    <button class="done" style="width:100%" disabled data-mission="{id}">{button}</button>
  </div>
</div>"""
MISSIONS_SCRIPT = """
<script>
const done = new Set(__DONE__);
function finish(id) {
  fetch('/api/mission', {method: 'POST', body: id}).then(() => { done.add(id); document.getElementById(id).hidden = true; paint(); });
}
function paint() {
  for (const id of ['read', 'check', 'list']) document.querySelector('[data-open="' + id + '"]').textContent =
    (done.has(id) ? '✓ ' : '') + document.querySelector('[data-open="' + id + '"]').dataset.title;
  document.getElementById('next').disabled = done.size < 3;
}
document.querySelectorAll('[data-open]').forEach((c) => c.onclick = () => { if (!done.has(c.dataset.open)) document.getElementById(c.dataset.open).hidden = false; });
document.querySelectorAll('.done').forEach((b) => b.onclick = () => finish(b.dataset.mission));
const text = document.getElementById('text');
text.onscroll = () => { if (text.scrollTop + text.clientHeight >= text.scrollHeight - 4) document.querySelector('[data-mission=read]').disabled = false; };
const boxes = document.querySelectorAll('#check input[type=checkbox]');
boxes.forEach((b) => b.onchange = () => { document.querySelector('[data-mission=check]').disabled = ![...boxes].every((x) => x.checked); });
document.getElementById('add-item').onclick = () => { const i = document.getElementById('item');
  if (!i.value.trim()) return; const li = document.createElement('li'); li.textContent = i.value; document.getElementById('items').append(li); i.value = '';
  document.querySelector('[data-mission=list]').disabled = false; };
document.getElementById('next').onclick = () => { document.getElementById('ready').hidden = false; };
document.getElementById('start').onclick = () => { location.href = '/missions/next'; };
paint();
</script>"""


def missions_page() -> str:
    cards = "".join(
        f'<div class="card" style="cursor:pointer" data-open="{i}" data-title="{t}">{t}</div>'
        for i, t in (("read", "خواندن متن"), ("check", "چک‌لیست آمادگی"), ("list", "فهرست دلایل"))
    )
    long_text = "<p>" + " ".join(["این متن را تا انتها بخوانید تا دکمه فعال شود."] * 60) + "</p>"
    boxes = (
        MISSION_BOX.format(id="read", title="خواندن متن", button="خواندم",
                           body=f'<div id="text" style="height:120px;overflow-y:auto">{long_text}</div>')
        + MISSION_BOX.format(id="check", title="چک‌لیست", button="انجام شد", body="".join(
            f'<label><input type="checkbox"> مورد {n}</label>' for n in ("اول", "دوم", "سوم")))
        + MISSION_BOX.format(id="list", title="فهرست دلایل", button="ثبت فهرست", body=(
            '<input id="item" placeholder="یک دلیل بنویسید"><button id="add-item" type="button">افزودن</button>'
            '<ul id="items"></ul>'))
    )
    nav = ('<div style="position:fixed;bottom:24px;left:0;right:0;z-index:50;display:flex;justify-content:center;'
           'pointer-events:none"><div style="pointer-events:auto;background:#fff;border-radius:24px;padding:8px;'
           'display:flex;gap:16px;box-shadow:0 4px 12px #0003"><button>خانه</button><button>ابزار</button>'
           '<button>تنظیمات</button></div></div>')
    body = (f'<h1>مرحله آمادگی</h1>{cards}<button id="next" style="width:100%" disabled>ورود به مرحله بعد</button>'
            f"{boxes}{nav}"
            '<div id="ready" hidden style="position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:60">'
            '<div style="background:#fff;margin:60px auto;max-width:420px;border-radius:16px;padding:16px">'
            '<h2>آماده‌ای؟</h2><p>همه ماموریت‌ها انجام شد.</p>'
            '<button id="start" style="width:100%">شروع خان اول</button></div></div>')
    script = MISSIONS_SCRIPT.replace("__DONE__", str(sorted(STATE["missions"])))
    return page("آمادگی", body + script, lang="fa")


SETUP = page("تکمیل پروفایل", """
<h1>تکمیل پروفایل</h1>
<label for="nick">نام مستعار</label>
<input id="nick" placeholder="مثلاً: مسافر، رهرو، یا نام خودت...">
<button id="go" style="width:100%" disabled>شروع مسیر</button>
<nav><a href="/">خانه</a></nav>
<script>
const nick = document.getElementById('nick'), go = document.getElementById('go');
nick.oninput = () => { go.disabled = !nick.value.trim(); };
go.onclick = () => fetch('/api/nickname', {method: 'POST', body: nick.value}).then(() => location.href = '/setup/done');
</script>
""", lang="fa")


LESSON = page("درس", """
<h1>درس صوتی</h1><button id="open" style="width:100%">کپسول آموزشی</button>
<div id="box" role="dialog" aria-modal="true" hidden style="position:fixed;inset:0;background:rgba(0,0,0,.4)">
<div style="background:#fff;margin:60px auto;max-width:420px;padding:16px">
<h2>کپسول آموزشی</h2>
<button id="play" aria-label=""><svg width="16" height="16"><polygon points="0,0 16,8 0,16"/></svg></button>
<span id="time">۰:۰۰</span> <button class="rate">1x</button><button class="rate">1.5x</button><button class="rate">2x</button>
<button id="done" style="width:100%" disabled>تا انتها گوش بده</button></div></div>
<script>
const DURATION = 10; let t = 0, rate = 1, timer = null;
const fa = (n) => String(n).replace(/\\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[d]);
const show = () => { document.getElementById('time').textContent = fa(Math.floor(t / 60)) + ':' + fa(String(t % 60).padStart(2, '0')); };
const tick = () => { t += 1; show(); if (t >= DURATION) { clearInterval(timer); timer = null; document.getElementById('done').disabled = false; } };
const run = () => { clearInterval(timer); timer = setInterval(tick, 1000 / rate); };
document.getElementById('open').onclick = () => { document.getElementById('box').hidden = false; };
document.getElementById('play').onclick = () => { if (timer) { clearInterval(timer); timer = null; } else if (t < DURATION) run(); };
for (const b of document.querySelectorAll('.rate')) b.onclick = () => { rate = parseFloat(b.textContent); if (timer) run(); };
document.getElementById('done').onclick = () => fetch('/api/mission', {method: 'POST', body: 'audio'})
  .then(() => { document.getElementById('box').hidden = true; });
</script>
""", lang="fa")


OTP_LOGIN = page("ورود", """
<h1>ورود به حساب</h1>
<div id="step1"><label>شماره موبایل <input id="phone" type="tel" placeholder="09xxxxxxxxx"></label>
<button id="go">ادامه</button></div>
<div id="step2" hidden><label>کد تایید <input id="code" inputmode="numeric" maxlength="6" autocomplete="one-time-code"></label>
<button id="verify">ورود</button><p id="err" role="alert"></p></div>
<script>
document.getElementById('go').onclick = () => { document.getElementById('step1').hidden = true; document.getElementById('step2').hidden = false; };
document.getElementById('verify').onclick = () => fetch('/api/otp', {method: 'POST', body: JSON.stringify({
  phone: document.getElementById('phone').value, code: document.getElementById('code').value})}).then((r) => {
  if (r.ok) location.href = '/otp-home'; else document.getElementById('err').textContent = 'کد اشتباه است';
});
</script>
""", lang="fa")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep test output quiet
        pass

    def send(self, status: int, body: str, content_type: str = "text/html; charset=utf-8", headers: dict | None = None) -> None:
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

    def user(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == "user" and value in ACCOUNTS:
                return value
        return ""

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        routes = {"/": HOME, "/products": PRODUCTS, "/about": ABOUT, "/fa": FA,
                  "/contact": page("Contact", CONTACT_FORM.format(message="")),
                  "/login": page("Sign in", LOGIN_FORM.format(message="")), "/widgets": WIDGETS}
        if path in routes:
            self.send(200, routes[path])
        elif path == "/missions":
            self.send(200, missions_page())
        elif path == "/missions/next":
            self.send(200, page("خان اول", "<h1>خان اول</h1>", lang="fa"))
        elif path == "/lesson":
            self.send(200, LESSON)
        elif path == "/draft":  # its fields are saved by a step elsewhere: the button here sends nothing
            self.send(200, page("Draft", '<h1>Draft</h1><form onsubmit="return false"><label>Title '
                                '<input name="title" minlength="3" maxlength="20"></label>'
                                '<button>Keep</button></form>'))
        elif path == "/partner-login":
            self.send(200, page("Partner", '<h1>Partner sign-in</h1><button>Sign in</button>'
                                '<button>[DEV] مشاهده پیش‌نمایش پنل (بدون لاگین)</button>'))
        elif path == "/share":
            self.send(200, page("Share", '<h1>Invite</h1><button id="copy">Copy invite</button> '
                                '<button id="dead">Telegram</button><nav><button class="on">Friends</button>'
                                '<button class="off" onclick="location.href=\'/about\'">About</button>'
                                '<button class="off" onclick="location.href=\'/products\'">Products</button></nav>'
                                '<script>document.getElementById("copy").onclick'
                                ' = () => navigator.clipboard.writeText("CODE").catch(() => {});</script>'))
        elif path == "/covered":  # a dialog LeanQA leaves open (it confirms an action) covers the page
            self.send(200, page("Covered", '<h1>Orders</h1><p>Your orders.</p><div role="dialog" aria-modal="true" '
                                'style="position:fixed;inset:0;background:rgba(0,0,0,.5)"><div style="background:#fff;'
                                'margin:80px auto;width:320px;padding:16px"><p>Are you sure you want to delete all '
                                'orders?</p><button>Delete</button></div></div>'))
        elif path == "/redirects":
            self.send(200, page("Redirects", '<h1>Redirects</h1><a href="/old-app">Old app</a>'))
        elif path == "/old-app":  # a web server that drops the port when it adds a trailing slash
            self.send(301, "", headers={"Location": "http://127.0.0.1:59999/old-app/"})
        elif path == "/setup":
            self.send(200, SETUP)
        elif path == "/setup/done":
            self.send(200, page("شروع", "<h1>مسیر شروع شد</h1>", lang="fa"))
        elif path == "/otp-login":
            self.send(200, OTP_LOGIN)
        elif path == "/otp-home":
            if "otp=ok" in (self.headers.get("Cookie") or ""):
                self.send(200, page("خانه", '<h1>خوش آمدید</h1><a href="/otp-invite">کد معرف</a> '
                                    '<a href="/otp-profile">پروفایل</a>', lang="fa"))
            else:
                self.send(302, "", headers={"Location": "/otp-login"})
        elif path == "/otp-invite":  # a step of the sign-up flow: without the previous step it goes back to sign-in
            self.send(302, "", headers={"Location": "/otp-login"})
        elif path == "/otp-profile":
            if "otp=ok" in (self.headers.get("Cookie") or ""):
                self.send(200, page("پروفایل", "<h1>پروفایل من</h1>", lang="fa"))
            else:
                self.send(302, "", headers={"Location": "/otp-login"})
        elif path == "/account":
            if self.user():
                self.send(200, account_page(self.user()))
            else:
                self.send(302, "", headers={"Location": "/login"})
        elif path == "/admin":
            if self.user() == "admin":
                self.send(200, page("Admin", "<h1>Admin panel</h1><p>Only for administrators.</p>"))
            else:
                self.send(302, "", headers={"Location": "/login"})
        elif path.startswith("/invoices/") and len(path.split("/")) == 4:
            if self.user():
                _, _, kind, number = path.split("/")
                self.send(200, page("Invoice", f"<h1>Invoice {kind} #{number}</h1>"))
            else:
                self.send(302, "", headers={"Location": "/login"})
        elif path.startswith("/reports/") and path.split("/")[-1].isdigit():  # a route with a parameter, not linked
            self.send(200, page("Report", f"<h1>Report {path.split('/')[-1]}</h1>"))
        elif path == "/dashboard":
            self.send(200, page("Dashboard", "<h1>Dashboard</h1><p>Welcome back, demo!</p>"))
        elif path == "/static/logo.svg":
            self.send(200, LOGO, "image/svg+xml")
        elif path == "/api/items":
            self.send(500, '{"error": "database unavailable"}', "application/json")
        else:
            self.send(404, page("Not found", "<h1>404</h1><p>Page not found.</p>"))

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        path = urlsplit(self.path).path
        if path == "/api/nickname":
            STATE["nickname"] = raw.strip()
            self.send(200, "{}", "application/json")
        elif path == "/api/mission":
            STATE["missions"].add(raw.strip())
            self.send(200, "{}", "application/json")
        elif path == "/api/otp":
            import json

            data = json.loads(raw or "{}")
            if STATE["otp_daily"]:  # a daily limit, told only in the body (no Retry-After header)
                STATE["otp_throttled"] += 1
                self.send(429, '{"message": "limit", "data": {"retry_after": 80000, "reason": "daily_limit"}}',
                          "application/json")
            elif STATE["otp_throttle"] > 0:  # the app's rate limit: the details are not even looked at
                STATE["otp_throttle"] -= 1
                STATE["otp_throttled"] += 1
                self.send(429, '{"error": "too many"}', "application/json", headers={"Retry-After": "2"})
            elif data.get("phone") == "09121112233" and data.get("code") == "424242":
                STATE["otp_ok"] += 1
                self.send(200, "{}", "application/json", headers={"Set-Cookie": "otp=ok; Path=/"})
            else:
                STATE["otp_wrong"] += 1
                self.send(422, '{"error": "wrong code"}', "application/json")
        elif path == "/api/delete":
            STATE["deleted"] += 1
            self.send(200, "{}", "application/json")
        elif path == "/api/address":
            STATE["addresses"].append(form)
            self.send(200, "{}", "application/json")
        elif path == "/contact":
            # BUG: no validation at all, and the name is echoed without escaping.
            message = f'<p class="card">Thanks {form.get("name", "")}, we will reply to {form.get("email", "")}.</p>'
            self.send(200, page("Contact", CONTACT_FORM.format(message=message)))
        elif path == "/login":
            if form.get("username") in ACCOUNTS and ACCOUNTS[form["username"]] == form.get("password"):
                self.send(303, "", headers={"Location": "/dashboard",
                                            "Set-Cookie": f"user={form['username']}; Path=/"})
            else:
                self.send(200, page("Sign in", LOGIN_FORM.format(message='<p role="alert" class="error">Wrong username or password.</p>')))
        else:
            self.send(404, page("Not found", "<h1>404</h1>"))


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    if "--require" in sys.argv:  # like an app that needs its database prepared first
        from pathlib import Path

        needed = Path(sys.argv[sys.argv.index("--require") + 1])
        if not needed.is_file():
            print(f"starting the shop on port {port}")
            print(f"error: database file {needed} does not exist (run the setup first)")
            sys.exit(3)
    print(f"demo shop on http://127.0.0.1:{port}", flush=True)
    make_server(port).serve_forever()
