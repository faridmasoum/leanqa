"""Pages that reproduce what checking a chat widget's settings found (round 7): a WordPress post with the widget in
an open shadow root, two tracking-pixel plugins whose outside scripts LeanQA blocks (their loaders then throw), a
plugin that throws by itself, a reply that shows only after a delay, a status that becomes ready after a few tries,
and a widget mode read from a file a scenario's command writes."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

STATE: dict = {"status_calls": 0, "mode_file": ""}


def page(title: str, body: str, scripts: str = "") -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
            f"<body><main>{body}</main>{scripts}</body></html>")


def mode() -> str:
    path = STATE.get("mode_file") or ""
    try:
        return Path(path).read_text().strip() or "light"
    except OSError:
        return "light"


# The widget draws inside an open shadow root. "Track orders" posts a turn before any session exists (the known
# bug): the API answers 404 and the order list never shows.
WIDGET = """
<div id="chatomatic-root"></div>
<script>
(function () {
  const host = document.getElementById('chatomatic-root');
  const root = host.attachShadow({mode: 'open'});
  root.innerHTML = `<style>.panel{display:none}.panel.open{display:block}</style>
    <button class="launcher" aria-label="Open chat">Chat</button>
    <div class="panel"><p class="welcome">Welcome! Theme: __MODE__</p>
    <button class="chip track">Track orders</button><button class="chip faq">FAQ</button><p class="out"></p></div>`;
  root.querySelector('.launcher').onclick = () => root.querySelector('.panel').classList.add('open');
  root.querySelector('.chip.track').onclick = async () => {
    const r = await fetch('/wp-json/chatomatic/v1/turn', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({chip: 'track'})});
    root.querySelector('.out').textContent = r.ok ? 'Your orders' : 'Something went wrong';
  };
})();
</script>"""

# Each pixel plugin loads its real script from another host; LeanQA blocks it, so the loader's fallback throws.
PIXELS = """
<script src="/wp-content/plugins/reddit-pixel/pixel.js"></script>
<script src="/wp-content/plugins/snap-pixel/pixel.js"></script>"""
LOADER = """(function () {
  var s = document.createElement('script');
  s.src = '%(url)s';
  s.onerror = function () { window.%(name)s('init'); };
  window.%(name)s = function () { throw new Error('Function %(name)s not implemented.'); };
  document.head.appendChild(s);
})();"""
SCRIPTS = {
    "/wp-content/plugins/reddit-pixel/pixel.js": LOADER % {"url": "https://pixel.leanqa-guard.test/p.js", "name": "rdt"},
    "/wp-content/plugins/snap-pixel/pixel.js": LOADER % {"url": "https://snap.leanqa-guard.test/s.js", "name": "snaptr"},
    # A plugin that throws by itself, with nothing blocked: whose it is cannot be told without scope.scripts.
    "/wp-content/plugins/broken-slider/slider.js": "(function(){ null.slides; })();",
}

DELAYED = page("Live chat", """<h1>Live chat</h1><p id="state">Waiting for an agent</p>
<script>setTimeout(() => { document.getElementById('state').textContent = 'Chat ended'; }, 2500);</script>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet
        pass

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path in ("/", "/hello-world/"):
            body = "<h1>Hello world!</h1><p>Welcome to WordPress. This is your first post.</p>"
            self._send(200, page("Hello world!", body, WIDGET.replace("__MODE__", mode()) + PIXELS))
        elif path == "/slider/":
            self._send(200, page("Slider", "<h1>Gallery</h1><p>Photos</p>",
                                 '<script src="/wp-content/plugins/broken-slider/slider.js"></script>'))
        elif path in SCRIPTS:
            self._send(200, SCRIPTS[path], "application/javascript")
        elif path == "/delayed/":
            self._send(200, DELAYED)
        elif path == "/wp-json/chatomatic/v1/session":
            self._send(200, json.dumps({"session": "abc", "mode": mode()}), "application/json")
        elif path == "/wp-json/chatomatic/v1/status":
            STATE["status_calls"] += 1
            ready = STATE["status_calls"] >= 3  # like a webhook delivered by cron a little later
            self._send(200, json.dumps({"state": "sent" if ready else "queued"}), "application/json")
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        if urlsplit(self.path).path == "/wp-json/chatomatic/v1/turn":
            self._send(404, json.dumps({"code": "chatomatic_no_session", "message": "No session"}),
                       "application/json")
        else:
            self._send(404, "{}", "application/json")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
