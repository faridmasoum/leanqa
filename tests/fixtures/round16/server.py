"""Round-16 fixture, from a catering app: a retired address that answers 410, a bundler manifest that changes with
each rebuild while the start page's own script stays the same, a three-step order wizard, and an order summary
that writes "40 × Chicken Kebab"."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE: dict = {"manifest": {"resources/js/app.js": {"file": "assets/app.js"},
                            "resources/js/handoffCode.vue": {"file": "assets/handoffCode.BHj0hPfa.js"}}}

HOME = """<!doctype html><html lang="en"><head><title>Catering</title><script src="/assets/app.js"></script></head>
<body><main><h1>Catering</h1><a href="/order">Order</a> <a href="/summary">Summary</a></main></body></html>"""

GONE = """<!doctype html><html lang="en"><head><title>Gone</title></head><body><main><h1>This page is gone</h1>
<a href="/">Home</a> <a href="/order">Order</a></main></body></html>"""

ORDER = """<!doctype html><html lang="en"><head><title>Order</title></head><body><main><h1>Order</h1>
<form id="wizard" onsubmit="return false">
  <fieldset class="step" id="step-1"><legend>Guests</legend>
    <label>Guests <input id="guests" name="guests" value="40"></label></fieldset>
  <fieldset class="step" id="step-2" style="display:none"><legend>Menu</legend>
    <label>Dish <input id="dish" name="dish" value="Chicken Kebab"></label></fieldset>
  <fieldset class="step" id="step-3" style="display:none"><legend>Delivery</legend>
    <label>Address <input id="address" name="address" value="12 Main St"></label></fieldset>
  <button type="button" id="next">Next</button>
</form>
<div style="display:none"><label>Coupon <input id="coupon" value="SAVE"></label></div>
<script>
let at = 1;
document.getElementById('next').onclick = () => {
  document.getElementById('step-' + at).style.display = 'none';
  at = Math.min(at + 1, 3);
  document.getElementById('step-' + at).style.display = '';
};
</script></main></body></html>"""

SUMMARY = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Summary</title></head><body><main><h1>Your order</h1>
<ul><li>40 × Chicken Kebab</li><li>2 × Rice Platter</li></ul></main></body></html>"""


class App(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet
        pass

    def answer(self, status: int, body: str, kind: str = "text/html") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/":
            self.answer(200, HOME)
        elif path == "/gone":
            self.answer(410, GONE)
        elif path == "/order":
            self.answer(200, ORDER)
        elif path == "/summary":
            self.answer(200, SUMMARY)
        elif path == "/build/manifest.json":
            self.answer(200, json.dumps(STATE["manifest"]), "application/json")
        elif path == "/assets/app.js":
            self.answer(200, "window.app = 1;", "text/javascript")
        else:
            self.answer(404, "<!doctype html><title>Not found</title><h1>Not found</h1>")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), App)
