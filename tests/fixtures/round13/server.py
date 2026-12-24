"""A small app for the round-13 tests, after a WordPress chat plugin behind a tunnel: a chat that echoes the
visitor's message and keeps its step in sessionStorage, whose message field's placeholder changes; a long
transcript; a widget host of no size; a sign-in whose POST is slower than the step timeout; an address that
answers 530 once (or always); a REST index that answers with an HTML page once; a page with a dialog open on load; a wizard that keeps its step
in localStorage.
Standard library only."""

from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

COUNTS: dict[str, int] = {}


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title></head>"
            f"<body>{body}</body></html>")


CHAT = page("Chat", """
<main><h1>Shop</h1>
<div id="chat" aria-live="polite"></div>
<input id="msg" placeholder="Type your message…" aria-label="Type your message"> <button id="send">Send</button>
</main>
<script>
const chat = document.getElementById('chat'), msg = document.getElementById('msg');
const say = (who, text) => { const p = document.createElement('p'); p.className = who; p.textContent = text; chat.appendChild(p); };
const menu = () => {
  chat.innerHTML = '';
  if (sessionStorage.getItem('chat_step') === 'contact') {
    say('bot', 'Contact us'); say('bot', 'I have a question'); say('bot', 'I need help with something');
    return;
  }
  say('bot', 'How can we help?');
  for (const label of ['Contact us', 'Place an order']) {
    const b = document.createElement('button'); b.textContent = label;
    b.onclick = () => { if (label === 'Contact us') sessionStorage.setItem('chat_step', 'contact'); menu(); };
    chat.appendChild(b);
  }
};
document.getElementById('send').onclick = () => {
  const text = msg.value; msg.value = '';
  say('visitor', text);
  msg.placeholder = 'Search…'; msg.setAttribute('aria-label', 'Search');
  setTimeout(() => say('bot', 'Which city?'), 300);
};
menu();
</script>""")

LONG = page("Order", "<main><h1>Order</h1><div id='log'>"
            + "".join(f"<p>Earlier message number {i} in this conversation.</p>" for i in range(40))
            + "<p>Place an order</p><p>Tell me what you are looking for, and I will find it.</p>"
              "<p>What is the delivery address (street and number)?</p></div></main>")

HOST = page("Widget", """
<main><h1>Home</h1><div id="chatomatic-root"></div><div id="empty-root"></div></main>
<script>
const root = document.getElementById('chatomatic-root').attachShadow({mode: 'open'});
root.innerHTML = '<button style="position:fixed;right:16px;bottom:16px;width:56px;height:56px;background:#2563eb;'
  + 'color:#fff;border-radius:28px">Chat</button>';
</script>""")

LOGIN = page("Log In", """<main><h1>Log In</h1><form method="post" action="/login">
<label>Username <input name="log"></label> <label>Password <input name="pwd" type="password"></label>
<button type="submit">Log In</button></form></main>""")

WIZARD = page("Wizard", """<main><h1 id="step"></h1><button id="next">Next</button></main>
<script>
const show = () => { document.getElementById('step').textContent =
  localStorage.getItem('wizard_step') === '2' ? 'Step 2 of 3' : 'Step 1 of 3'; };
document.getElementById('next').onclick = () => { localStorage.setItem('wizard_step', '2'); show(); };
show();
</script>""")

DIALOG = page("Home", """<main><h1>Home</h1><p>Welcome to the shop.</p></main>
<div role="dialog" aria-modal="true" aria-label="Cart" style="position:fixed;inset:20% 20%;background:#fff;
border:1px solid #333;padding:24px"><p>Your cart is empty</p><a href="/">Return to shop</a></div>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str, status: int = 200, kind: str = "text/html; charset=utf-8",
             headers: dict[str, str] | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def count(self, key: str) -> int:
        COUNTS[key] = COUNTS.get(key, 0) + 1
        return COUNTS[key]

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/":
            self.send(page("Home", "<main><h1>Home</h1><a href='/chat'>Chat</a></main>"))
        elif path == "/chat":
            self.send(CHAT)
        elif path == "/long":
            self.send(LONG)
        elif path == "/host":
            self.send(HOST)
        elif path == "/login":
            self.send(LOGIN)
        elif path == "/dashboard":
            self.send(page("Dashboard", "<main><h1>Dashboard</h1><p>Howdy, admin2</p></main>"))
        elif path == "/flaky":
            if self.count("flaky") == 1:
                self.send("<html><body>error code: 530</body></html>", 530)
            else:
                self.send(page("Flaky", "<main><h1>Flaky</h1><p>Here now.</p></main>"))
        elif path == "/down":
            self.send("<html><body>error code: 530</body></html>", 530)
        elif path == "/wizard":
            self.send(WIZARD)
        elif path == "/cart-dialog":
            self.send(DIALOG)
        elif path == "/wp-json/":
            if self.count("index") == 1:
                self.send("<html><body>Bad gateway</body></html>", 502)
            else:
                self.send(json.dumps({"routes": {"/chatomatic/v1": {"namespace": "chatomatic/v1", "methods": ["GET"]},
                                                 "/chatomatic/v1/cart": {"namespace": "chatomatic/v1",
                                                                         "methods": ["GET"]}}}),
                          kind="application/json")
        else:
            self.send(page("Not found", "<h1>Not found</h1>"), 404)

    def do_POST(self) -> None:  # noqa: N802
        if urlsplit(self.path).path == "/login":
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            time.sleep(4)  # slower than the tests' 2.5 s step timeout
            self.send("", 303, headers={"Location": "/dashboard"})
        else:
            self.send("", 404)


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
