"""Pages for round 24 where words stand in different places: in a text area or a text field (not page content), in
a composer box, in a paragraph, and in controls that show words by their label or value. Each case has its own
path."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PAGES = {
    # 1. a textarea whose default content (between the tags) holds the words, nothing else does
    "/textarea-default": '<form><label for="r">Reply</label><textarea id="r" name="reply">Call me back tomorrow'
                         '</textarea></form>',
    # 2. a textarea and a text input whose value was set by script (or is typed by a fill step)
    "/textarea-script": '<form><label for="r">Reply</label><textarea id="r" name="reply"></textarea></form>'
                        '<script>document.getElementById("r").value = "Refund the second order";</script>',
    "/input-script": '<form><label for="s">Subject</label><input id="s" name="subject" type="text"></form>'
                     '<script>document.getElementById("s").value = "Invoice question for March";</script>',
    "/compose": '<form><label for="r">Reply</label><textarea id="r" name="reply"></textarea>'
                '<label for="s">Subject</label><input id="s" name="subject" type="text"></form>',
    # 3. a composer box that is a contenteditable element, in a form or with role=textbox; and one that is neither
    "/composer-form": '<form><div contenteditable="true" id="c">Draft about the delivery slot</div></form>',
    "/composer-role": '<div contenteditable="true" role="textbox" aria-label="Message">Draft about the parking '
                      'permit</div>',
    "/editable-plain": '<div contenteditable="true">Editable note about the garden gate</div>',
    # 4. the words as page content, and in both a textarea and a paragraph
    "/paragraph": "<p>Your order ships on Friday morning.</p>",
    "/both": '<p>We will call you back tomorrow.</p><form><label for="r">Reply</label><textarea id="r">'
             'We will call you back tomorrow.</textarea></form>',
    # 5. controls that show words: button, label, option, and inputs of type submit and button
    "/button": '<button type="button">Send the reply</button>',
    "/label": '<form><label for="n">Name for the badge</label><input id="n" type="text"></form>',
    "/option": '<form><label for="p">Plan</label><select id="p" size="3"><option>Weekly digest</option>'
               '<option>Monthly summary</option></select></form>',
    "/submit-input": '<form><input type="submit" value="Send reply now"></form>',
    "/button-input": '<form><input type="button" value="Quick reply now"></form>',
}


def page(body: str) -> str:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Text fixture</title>"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<meta name=\"description\" content=\"A page of the round 24 text fixture.\"></head>"
            f"<body><main><h1>Inbox</h1>{body}</main></body></html>")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = urlsplit(self.path).path.rstrip("/") or "/"
        body = PAGES.get(path)
        if path == "/":
            body = "<ul>" + "".join(f'<li><a href="{p}">{p}</a></li>' for p in PAGES) + "</ul>"
        data = page(body or "<p>Nothing here.</p>").encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def make_server(port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
