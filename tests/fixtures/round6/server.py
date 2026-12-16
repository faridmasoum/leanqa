"""Pages that reproduce what testing a Vue SPA admin panel found (round 6): a notice that fades out after a moment,
a form whose API refuses the values with 422 and says why, and buttons behind and inside a modal dialog."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
            f"<body><main>{body}</main></body></html>")


# A notice that is removed after a second, and one that never goes.
VANISH = page("Saved", """<h1>Products</h1><p id='toast'>Saving changes</p><p>Always here</p>
<script>setTimeout(() => document.getElementById('toast').remove(), 1000)</script>""")

# A form posting JSON; the API refuses it with 422 and a body that says why.
SAVE = page("New product", """<h1>New product</h1><label>Name <input id='name'></label>
<label>Price <input id='price'></label><button id='save'>Save</button><p id='out'></p>
<script>
document.getElementById('save').onclick = async () => {
  const r = await fetch('/api/products?draft=1', {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name: document.getElementById('name').value, price: document.getElementById('price').value})});
  document.getElementById('out').textContent = r.ok ? 'Created' : 'Please fix the form';
};
</script>""")

# A "Delete" button on the page and another in a modal dialog over it; two "Save" buttons in the dialog;
# an "Export" button only behind the dialog.
MODAL = page("Products", """<h1>Products</h1>
<button onclick="document.getElementById('out').textContent='Deleted from the page'">Delete</button>
<button onclick="document.getElementById('out').textContent='Exported'">Export</button>
<p id='out'></p>
<div style='position:fixed;inset:0;background:rgba(0,0,0,.4);display:flex;align-items:center;justify-content:center'>
<div role='dialog' aria-modal='true' aria-labelledby='t' style='background:#fff;padding:2em'>
<h2 id='t'>Edit product</h2>
<button onclick="document.getElementById('out').textContent='Deleted in the dialog'">Delete</button>
<button>Save draft</button><button>Save and publish</button>
</div></div>""")

# Buttons on the page itself: two different names that both contain "Save", "Publish" next to "Publish all", and the
# same "Remove" button on every row.
CHOICES = page("Drafts", """<h1>Drafts</h1><p id='out'></p>
<button>Save draft</button><button>Save and publish</button>
<button onclick="document.getElementById('out').textContent='Published one'">Publish</button>
<button onclick="document.getElementById('out').textContent='Published all'">Publish all</button>
<table><tr><td>Chair</td><td><button onclick="document.getElementById('out').textContent='Removed Chair'">Remove</button>
</td></tr><tr><td>Desk</td><td><button onclick="document.getElementById('out').textContent='Removed Desk'">Remove</button>
</td></tr></table>""")

# A dialog the way many Vue UI libraries build it: role=dialog, no aria-modal, over a backdrop that covers the window.
VUE_DIALOG = page("Users", """<h1>Users</h1><p id='out'></p>
<button onclick="document.getElementById('out').textContent='Deleted from the page'">Delete</button>
<div class='overlay' style='position:fixed;inset:0;z-index:10'>
<div class='backdrop' style='position:absolute;inset:0;background:rgba(0,0,0,.4)'></div>
<div role='dialog' aria-labelledby='dt' style='position:absolute;top:30%;left:30%;background:#fff;padding:2em'>
<h2 id='dt'>Remove user</h2>
<button onclick="document.getElementById('out').textContent='Deleted in the dialog'">Delete</button></div></div>""")

# A page that asks the API who is signed in, and is refused with a JSON body.
WHOAMI = page("Account", """<h1>Account</h1><script>fetch('/api/me').then(r => r.json())</script>""")

PAGES = {"/": page("Home", "<h1>Home</h1>"), "/vanish": VANISH, "/save": SAVE, "/modal": MODAL,
         "/choices": CHOICES, "/vue-dialog": VUE_DIALOG, "/whoami": WHOAMI}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: str, kind: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/me":
            self._send(401, json.dumps({"message": "Unauthenticated. The session cookie is missing."}),
                       "application/json")
        elif path in PAGES:
            self._send(200, PAGES[path])
        else:
            self._send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if urlsplit(self.path).path == "/api/products":
            body = {"message": "The given data was invalid.",
                    "errors": {"price": ["The price must be a number."]}, "padding": "x" * 3000}
            self._send(422, json.dumps(body), "application/json")
        else:
            self._send(404, "{}", "application/json")


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
