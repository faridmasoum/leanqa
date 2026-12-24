"""A small app for the round-14 tests. Standard library only."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title></head>"
            f"<body>{body}</body></html>")


# A Vue-like sign-in: the form posts with fetch, the session cookie comes back, and the router moves on 0.8 s later.
LOGIN = page("Sign in", """
<div id="app"><main><h1>Sign in</h1>
<label>Email <input id="email" type="email"></label>
<label>Password <input id="pw" type="password"></label>
<button id="go">Sign in</button></main></div>
<script>
document.getElementById('go').onclick = async () => {
  await fetch('/api/login', {method: 'POST', body: JSON.stringify({email: document.getElementById('email').value})});
  setTimeout(() => { location.href = '/dashboard'; }, 800);
};
</script>""")


def account(n: int) -> str:
    return page(f"Account {n}", f"<main><h1>Account page {n}</h1><p>Signed in area</p></main>")


# A menu with no form in the page as loaded: the first "Add to cart" asks where and when to deliver, in a dialog.
MENU = page("Menu", """
<main><h1>Menu</h1><p>Joojeh Kabab $16.00</p><button id="add">Add to cart</button><p id="cart">Cart: 0</p></main>
<div id="where" role="dialog" aria-modal="true" aria-labelledby="wh" hidden
     style="position:fixed;inset:10% 20%;background:#fff;border:1px solid #333;padding:1em">
  <h2 id="wh">Where and when should we deliver?</h2>
  <form id="f">
    <label>Delivery address <input name="address" required></label>
    <label>Day <input name="day" type="date" required></label>
    <label>Time <select name="time" required><option value="">Pick</option><option>12:00</option></select></label>
    <button type="submit">Continue</button>
  </form>
</div>
<script>
const where = document.getElementById('where');
document.getElementById('add').onclick = () => { where.hidden = false; };
document.getElementById('f').onsubmit = (e) => {
  e.preventDefault(); where.hidden = true; document.getElementById('cart').textContent = 'Cart: 1';
};
</script>""")

def steps_page(keep_in_address: bool) -> str:
    """A step flow: the chosen allergy is shown in a summary. One keeps it only in memory (a reload resets it to
    "Nothing yet"), the other in the address (a reload keeps it)."""
    save = "history.replaceState(null, '', '?allergy=' + encodeURIComponent(v));" if keep_in_address else ""
    load = "new URLSearchParams(location.search).get('allergy') || ''" if keep_in_address else "''"
    return page("Steps", f"""
<main><h1>Your order</h1>
<label>Allergy <select id="a"><option value="">None</option><option>Peanuts</option></select></label>
<button id="next">Next</button>
<p id="summary">Allergies: Nothing yet</p></main>
<script>
const show = (v) => {{ document.getElementById('summary').textContent = 'Allergies: ' + (v || 'Nothing yet'); }};
show({load});
document.getElementById('next').onclick = () => {{ const v = document.getElementById('a').value; {save} show(v); }};
</script>""")


def drawer_page(how: str) -> str:
    """A shop's closed mini-cart drawer, as WooCommerce draws it: a role=dialog moved off-screen, or one inside an
    overlay hidden from assistive technology. Neither is open."""
    if how == "offscreen":
        box = "<div role='dialog' aria-modal='true' style='position:fixed;top:0;right:0;width:320px;height:100vh;"
        box += "background:#fff;transform:translateX(100%)'>Your cart is empty <a href='/'>Return to shop</a></div>"
    else:
        box = ("<div aria-hidden='true' style='position:fixed;inset:0;pointer-events:none'><div role='dialog' "
               "style='position:absolute;top:0;right:0;width:320px;height:100%;background:#fff'>Your cart is empty "
               "<a href='/'>Return to shop</a></div></div>")
    return page("Shop", f"<main><h1>Shop home</h1><button>Open chat</button><p>Cart 0</p></main>{box}")


# A WordPress sign-in with Jetpack Protect's math question: no automatic sign-in can pass it.
WP_LOGIN = page("Log In", """
<form method="post" action="/wp-login.php"><p><label>Username or Email Address <input name="log" id="user_login"></label></p>
<p><label>Password <input type="password" name="pwd" id="user_pass"></label></p>
<p><label>Prove your humanity: 2 + 3 = <input name="jetpack_protect_num" id="jetpack_protect_answer"></label></p>
<p><button type="submit">Log In</button></p></form>""")

# A chat whose one input says "Type your message…" until a flow is chosen, then "Search…"; the shop's own search
# box sits in the header.
CHAT = page("Chat", """
<header><input aria-label="Search products" placeholder="Search products"></header>
<main><h1>Shop</h1><section id="widget"><button id="order">Place an order</button>
<input id="msg" placeholder="Type your message"></section></main>
<script>
document.getElementById('order').onclick = () => { document.getElementById('msg').placeholder = 'Search…'; };
</script>""")

# A product page with its own "Add to cart", and a chat that asks "Add it to your cart?" with a second one.
PRODUCT = page("Yoga Mat", """
<main><h1>Yoga Mat</h1><button id="buy">Add to cart</button><p id="page-said"></p></main>
<aside id="chat"><div id="lines"></div><input id="say" aria-label="Message"><button id="send">Send</button></aside>
<script>
const lines = document.getElementById('lines');
document.getElementById('buy').onclick = () => { document.getElementById('page-said').textContent = 'Added from the page'; };
document.getElementById('send').onclick = () => {
  lines.innerHTML = '<p>Add it to your cart?</p><button id="chat-add">Add to cart</button>';
  document.getElementById('chat-add').onclick = () => { lines.innerHTML += '<p>What is the delivery address?</p>'; };
};
</script>""")

def renamed_page(two: bool) -> str:
    """The chat launcher was "Chat with us" and is now "Open chat"; with ``two``, a "Chat history" button too."""
    more = "<button onclick=\"document.getElementById('said').textContent='History'\">Chat history</button>" if two else ""
    return page("Shop", f"""<main><h1>Shop</h1><button>Menu</button><button>Search</button>{more}
<button onclick="document.getElementById('said').textContent='How can we help you today?'">Open chat</button>
<p id="said"></p></main>""")


PAGES: dict[str, str] = {
    "/widget": page("Widget", "<h1>Shop</h1><button id=tab onclick=\"document.getElementById('x').hidden=false\">"
                    "Details</button><p id=x hidden>Soup of the day</p>"
                    "<button onclick=\"fetch('/wp-json/chat/v1/start', {method: 'POST'})\">Chat with us</button>"
                    "<button onclick=\"fetch('/api/note', {method: 'POST'});this.textContent='Saved'\">Keep</button>"
                    "<script>navigator.sendBeacon('/trail', '{}');fetch('/collect', {method: 'POST', keepalive: true})"
                    "</script>"),
    "/shop/catering/menu": page("Menu", "<h1>Menu</h1><ul id=dishes></ul><a href=/shop/catering/cart>Cart</a>"
                               "<a href=/elsewhere/about>About</a>"
                               "<script>fetch('/api/shop/7/live');fetch('/public/v1/dishes').then(r => "
                               "{document.getElementById('dishes').innerHTML = r.ok ? '<li>Soup</li>' : "
                               "'<li>No dishes yet</li>'})</script>"),
    "/shop/catering/cart": page("Cart", "<h1>Cart</h1><p>Empty</p>"),
    "/elsewhere/about": page("About", "<h1>About</h1>"),
    "/shop/open": page("Open", "<h1>Open</h1><script>fetch('/api/shop/7/live')</script>"),
    "/renamed/one": renamed_page(False),
    "/renamed/two": renamed_page(True),
    "/product": PRODUCT,
    "/chat": CHAT,
    "/wp-login.php": WP_LOGIN,
    "/drawer/offscreen": drawer_page("offscreen"),
    "/drawer/hidden": drawer_page("hidden"),
    "/steps/memory": steps_page(False),
    "/steps/address": steps_page(True),
    "/menu": MENU,
    "/": page("Home", "<main><h1>Home</h1><a href='/login'>Log in</a></main>"),
    "/login": LOGIN,
}
PRIVATE: dict[str, str] = {"/dashboard": account(0), **{f"/account/{n}": account(n) for n in range(1, 6)}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8", headers: dict | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path.startswith("/wp-admin"):
            self._send(302, "", headers={"location": "/wp-login.php?redirect_to=" + path + "&reauth=1"})
        elif path in PRIVATE:
            if "session=ok" not in (self.headers.get("cookie") or ""):
                self._send(302, "", headers={"location": "/login"})
            else:
                self._send(200, PRIVATE[path])
        elif path in PAGES:
            self._send(200, PAGES[path])
        elif path.startswith("/public/v1/"):  # the catalogue service is down
            self._send(503, '{"error": "catalogue unavailable"}', "application/json")
        elif path.startswith("/api/shop/") and path.endswith("/live"):
            self._send(200, '{"open": true}', "application/json")
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        path = urlsplit(self.path).path
        if path == "/api/login":
            self._send(200, "{}", "application/json", {"set-cookie": "session=ok; Path=/"})
        else:
            self._send(200, "{}", "application/json")


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
