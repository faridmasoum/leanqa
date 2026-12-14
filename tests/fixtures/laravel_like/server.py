"""A small app that answers like Laravel does, for the problems found while testing a Laravel app.

* ``/checkout`` crashes with HTTP 500 (a Blade view using an undefined variable), linked from the home page.
* ``/chatomatic`` has a form posting to a rate-limited route (``throttle:2,1``-like, a short window here) with a
  server-side required field. A validation error redirects back to the form without showing anything (the
  session errors are not rendered), the way a careless Blade view does. A 429 carries ``Retry-After``.
* ``/inquiry`` has a required ``<select>`` whose first two options are placeholders.

Run it with ``python server.py 8766``.
"""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

THROTTLE_LIMIT = 2
THROTTLE_WINDOW_S = 3.0
SEND_LIMIT_HEADERS = True  # Laravel sends X-RateLimit-Limit / -Remaining; switched off to force 429 answers

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title>
<meta name="description" content="Laravel-like fixture">
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><header><nav><a href="/">Home</a> <a href="/chatomatic">Chatomatic</a> <a href="/inquiry">Inquiry</a>
<a href="/checkout">Checkout</a></nav></header><main><h1>{title}</h1>{body}</main></body></html>"""

CRASH = """<!doctype html><html><head><title>Undefined variable $cart</title>
<style>body{font-family:sans-serif}</style><script>window.ignition = {"report": "x"};</script></head>
<body><h1>ErrorException</h1><p>Undefined variable $cart (View: resources/views/checkout.blade.php)</p>
<p>at resources/views/checkout.blade.php:12</p></body></html>"""

CHAT_FORM = """<form method="post" action="/chatomatic" novalidate>
<label for="company">Agency name</label><input id="company" name="company" type="text">
<label for="email">Email</label><input id="email" name="email" type="email">
<button type="submit">Send application</button></form>{note}"""

INQUIRY_FORM = """<form method="post" action="/inquiry">
<label for="name">Your name</label><input id="name" name="name" type="text" required>
<label for="product">Product / Service</label>
<select id="product" name="product" required>
  <option value="" disabled selected>Product / Service</option>
  <option value="">-- Please choose --</option>
  <option value="hosting">Hosting</option>
  <option value="domains">Domains</option>
</select>
<button type="submit">Submit Inquiry</button></form>"""


class Limiter:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.hits: dict[str, list[float]] = {}
        self.refused = 0

    def take(self, key: str) -> tuple[bool, int, float]:
        """(allowed, remaining, seconds until a slot frees up)."""
        now = time.time()
        with self.lock:
            hits = [t for t in self.hits.get(key, []) if now - t < THROTTLE_WINDOW_S]
            if len(hits) >= THROTTLE_LIMIT:
                self.hits[key] = hits
                self.refused += 1
                return False, 0, THROTTLE_WINDOW_S - (now - hits[0])
            hits.append(now)
            self.hits[key] = hits
            return True, THROTTLE_LIMIT - len(hits), 0.0


LIMITER = Limiter()
ACCEPTED: list[dict[str, str]] = []  # submissions the server accepted (valid ones)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep test output quiet
        pass

    def send(self, status: int, body: str = "", headers: dict[str, str] | None = None,
             content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def page(self, title: str, body: str) -> None:
        self.send(200, PAGE.format(title=title, body=body))

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        if parts.path == "/":
            self.page("Agency", "<p>Welcome.</p>")
        elif parts.path == "/checkout":
            self.send(500, CRASH)
        elif parts.path == "/chatomatic":
            note = '<p class="alert alert-success" role="status">Thank you, your application was sent.</p>' \
                if query.get("sent") else ""
            self.page("Chatomatic", CHAT_FORM.format(note=note))
        elif parts.path == "/inquiry":
            note = '<p class="alert alert-success" role="status">Thank you, we received your inquiry.</p>' \
                if query.get("sent") else ""
            self.page("Inquiry", INQUIRY_FORM + note)
        else:
            self.send(404, PAGE.format(title="Not found", body="<p>404</p>"))

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8", "ignore")).items()}
        path = urlsplit(self.path).path
        if path == "/chatomatic":
            allowed, remaining, wait = LIMITER.take("chatomatic")
            limits = {"X-RateLimit-Limit": str(THROTTLE_LIMIT), "X-RateLimit-Remaining": str(remaining)} \
                if SEND_LIMIT_HEADERS else {}
            if not allowed:
                self.send(429, PAGE.format(title="Too Many Requests", body="<p>429</p>"),
                          {**limits, "Retry-After": str(max(1, round(wait)))})
                return
            if not form.get("company", "").strip():
                # Validation failed: back to the form, errors in the session, which this view never renders.
                self.send(302, "", {**limits, "Location": "/chatomatic"})
                return
            ACCEPTED.append(form)
            self.send(302, "", {**limits, "Location": "/chatomatic?sent=1"})
        elif path == "/inquiry":
            if not form.get("product") or not form.get("name", "").strip():
                self.send(302, "", {"Location": "/inquiry"})
                return
            ACCEPTED.append(form)
            self.send(302, "", {"Location": "/inquiry?sent=1"})
        else:
            self.send(404, "")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    make_server(int(sys.argv[1]) if len(sys.argv) > 1 else 8766).serve_forever()
