"""A small app for the round-12 tests: a quiz whose header goes blank while it loads the next question (a fetch
answered after 300 ms), the same quiz that keeps its header, a page with one focusable control, and a page with
two. Standard library only."""

from __future__ import annotations

import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title></head>"
            f"<body>{body}</body></html>")


def quiz(blank: bool, query: str = "") -> str:
    """Question 1 of about 5; Skip asks /api/next (300 ms), then shows question 2. With ``blank`` the header is
    emptied while the request is in flight, as a Vue app that resets its state before loading does. The page's
    query goes to /api/next: ``same=1`` answers question 1 again (the skip did nothing), ``delay=1`` takes 1 s."""
    clear = "header.textContent = '';" if blank else ""
    return page("Quiz", f"""
<main>
  <h1 id="head">Question 1 of about 5</h1>
  <p id="question">What do you need?</p>
  <button id="skip">Skip</button>
</main>
<script>
const header = document.getElementById('head');
document.getElementById('skip').addEventListener('click', async () => {{
  {clear}
  const r = await fetch('/api/next' + {query!r});
  const data = await r.json();
  header.textContent = data.head;
  document.getElementById('question').textContent = data.question;
}});
</script>""")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str, status: int = 200, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        if parts.path == "/":
            self.send(page("Home", "<main><h1>Home</h1><a href='/quiz'>Quiz</a> <a href='/steady'>Steady</a></main>"))
        elif parts.path == "/quiz":
            self.send(quiz(True, f"?{parts.query}" if parts.query else ""))
        elif parts.path == "/steady":
            self.send(quiz(blank=False))
        elif parts.path == "/api/next":
            time.sleep(float(query.get("delay", ["0.3"])[0]))
            number = 1 if query.get("same") else 2
            self.send(f'{{"head": "Question {number} of about 5", "question": "How many guests?"}}',
                      kind="application/json")
        elif parts.path == "/one-control":
            self.send(page("One control", "<main><h1>Thanks</h1><p>Your order is in.</p>"
                                          "<a href='/'>Back home</a></main>"))
        elif parts.path == "/two-controls":
            self.send(page("Two controls", "<main><h1>Order</h1><a href='/'>Home</a> <button>Send</button></main>"))
        else:
            self.send(page("Not found", "<h1>Not found</h1>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
