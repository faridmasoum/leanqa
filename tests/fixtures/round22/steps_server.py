"""A small site for the round 22 scenario steps: pages that set cookies and storage, pages that log (or do not log)
console errors, links that download files (and one that does not), and a fake test mailbox that speaks the Mailpit
API or the MailHog API."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"log": [], "mails": [], "mail_flavor": "mailpit"}
_LOCK = threading.Lock()

CSV = b"id,name\n1,Ada\n2,Grace\n"
PDF = b"%PDF-1.4\n" + b"0" * 1200
TINY = b"ok"


def reset() -> None:
    with _LOCK:
        STATE["log"] = []
        STATE["mails"] = []
        STATE["mail_flavor"] = "mailpit"


def mail(ident: str, to: str, subject: str, text: str, html: str = "") -> dict:
    """One message of the fake mailbox; the list in STATE["mails"] is newest first, as both mailboxes answer."""
    return {"id": ident, "to": to, "subject": subject, "text": text, "html": html}


def page(title: str, heading: str, body: str = "", script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title>"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 22 steps fixture.\">"
        f"</head><body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


STORAGE_SCRIPT = """<script>
localStorage.setItem('theme', 'dark');
localStorage.setItem('prefs', JSON.stringify({cart: {count: 2}, tags: ['a', 'b'], compact: true}));
localStorage.setItem('count', '3');
localStorage.setItem('auth_token', 'plainword');
sessionStorage.setItem('step', 'two');
setTimeout(() => { document.cookie = 'js_flag=on; path=/'; localStorage.setItem('late', 'later'); }, 400);
</script>"""

ERRORS_SCRIPT = """<script>
console.log('plain log');
console.error('Payment widget failed to load');
console.error('Cart total is not a number');
</script>"""

BUTTON_BODY = '<button type="button" id="break">Break it</button>'
BUTTON_SCRIPT = """<script>
console.error('Boot warning from the start');
document.getElementById('break').addEventListener('click', () => console.error('Button broke later'));
</script>"""

QUIET_SCRIPT = """<script>
console.log('page ready');
console.info('info only');
console.warn('a warning is not an error');
</script>"""

RESIZE_SCRIPT = """<script>
console.error('ResizeObserver loop limit exceeded');
</script>"""

LATE_SCRIPT = """<script>
setTimeout(() => console.error('Late widget error'), 150);
</script>"""

DOWNLOAD_BODY = """<p><a href="/files/report-2026.csv">Export CSV</a></p>
<p><a href="/files/statement.pdf">Statement</a></p>
<p><a href="/files/tiny.txt">Tiny note</a></p>
<p><a href="/files/report-2026.csv" id="send">Send report</a></p>
<p><a href="/plain">Open help page</a></p>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str | bytes, status: int = 200, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None, cookies: list[str] | None = None) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, payload, status: int = 200) -> None:
        self.send(json.dumps(payload), status, "application/json")

    def attachment(self, name: str, body: bytes, content_type: str) -> None:
        self.send(body, 200, content_type, {"Content-Disposition": f'attachment; filename="{name}"'})

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/favicon.ico":
            with _LOCK:
                STATE["log"].append({"method": self.command, "path": path})
        if path == "/":
            self.send(page("Steps home", "Steps home", '<p>Pages for the step tests.</p>'))
        elif path == "/cookies":
            # the cookie named session stands for a real one: HttpOnly, so the value is never quoted
            self.send(page("Cookies", "Cookies", "<p>Cookies and storage are set.</p>", STORAGE_SCRIPT),
                      cookies=["theme=dark; Path=/; SameSite=Lax",
                               "session=opaque-value; Path=/; HttpOnly; Secure; SameSite=Strict",
                               "plain=one; Path=/"])
        elif path == "/quiet":
            self.send(page("Quiet", "Quiet page", "<p>Nothing is wrong here.</p>", QUIET_SCRIPT))
        elif path == "/errors":
            self.send(page("Errors", "Errors page", "<p>This page logs errors.</p>", ERRORS_SCRIPT))
        elif path == "/button":
            self.send(page("Button", "Button page", BUTTON_BODY, BUTTON_SCRIPT))
        elif path == "/resize":
            self.send(page("Resize", "Resize page", "<p>Only a benign error.</p>", RESIZE_SCRIPT))
        elif path == "/late":
            self.send(page("Late", "Late page", "<p>An error shortly after load.</p>", LATE_SCRIPT))
        elif path == "/downloads":
            self.send(page("Downloads", "Downloads", DOWNLOAD_BODY))
        elif path == "/plain":
            self.send(page("Help", "Help", "<p>No file here.</p>"))
        elif path == "/files/report-2026.csv":
            self.attachment("report-2026.csv", CSV, "text/csv")
        elif path == "/files/statement.pdf":
            self.attachment("statement.pdf", PDF, "application/pdf")
        elif path == "/files/tiny.txt":
            self.attachment("tiny.txt", TINY, "text/plain")
        elif path == "/__log":
            with _LOCK:
                self.send_json(list(STATE["log"]))
        elif self.mailbox(path):
            return
        else:
            self.send(page("Not found", "Not found", "<p>There is nothing here.</p>"), 404)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        with _LOCK:
            STATE["log"].append({"method": "POST", "path": urlsplit(self.path).path})
        self.send_json({"ok": True})

    # --- the fake mailbox: Mailpit (/api/v1) or MailHog (/api/v2), one at a time -----------------------------------
    def mailbox(self, path: str) -> bool:
        with _LOCK:
            flavor, mails = STATE["mail_flavor"], list(STATE["mails"])
        if flavor == "mailpit" and path == "/api/v1/messages":
            self.send_json({"total": len(mails), "messages": [
                {"ID": m["id"], "Subject": m["subject"], "Snippet": m["text"][:100], "Created": "2026-01-01T10:00:00Z",
                 "To": [{"Name": "", "Address": m["to"]}], "From": {"Name": "App", "Address": "app@example.test"}}
                for m in mails]})
            return True
        if flavor == "mailpit" and path.startswith("/api/v1/message/"):
            wanted = path.rsplit("/", 1)[1]
            found = next((m for m in mails if m["id"] == wanted), None)
            if found is None:
                self.send_json({"error": "not found"}, 404)
            else:
                self.send_json({"ID": found["id"], "Subject": found["subject"], "Text": found["text"],
                                "HTML": found["html"], "To": [{"Name": "", "Address": found["to"]}]})
            return True
        if flavor == "mailhog" and path == "/api/v2/messages":
            self.send_json({"total": len(mails), "count": len(mails), "start": 0, "items": [
                {"ID": m["id"], "Created": "2026-01-01T10:00:00Z",
                 "To": [{"Mailbox": m["to"].split("@")[0], "Domain": m["to"].split("@")[1]}],
                 "Content": {"Headers": {"Subject": [m["subject"]]}, "Body": m["html"] or m["text"]}}
                for m in mails]})
            return True
        return False


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
