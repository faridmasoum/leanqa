"""Pages whose words are drawn in pixels: a banner image, a canvas that paints an error message, a look-alike page
that says the same words in its markup, and two pages that change between runs (one its text, one only its colour)."""

from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

STATE: dict = {"log": [], "headline": "Spring prices announced", "palette": "#2b6cb0"}
_LOCK = threading.Lock()
FONTS = ("/System/Library/Fonts/Supplemental/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf")
BANNER_TEXT = "Summer Sale 40% off"
CANVAS_TEXT = "Payment failed: card declined"


def reset() -> None:
    with _LOCK:
        STATE["log"] = []
        STATE["headline"] = "Spring prices announced"
        STATE["palette"] = "#2b6cb0"


def banner(text: str) -> bytes:
    """A banner picture with the words drawn in it, so the page's markup never holds them."""
    image = Image.new("RGB", (720, 160), "white")
    font: Any = None
    for path in FONTS:
        if Path(path).exists():
            font = ImageFont.truetype(path, 48)
            break
    font = font or ImageFont.load_default(size=48)
    ImageDraw.Draw(image).text((24, 48), text, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def page(title: str, heading: str, body: str = "", script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title>"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<style>body{font-family:Arial,sans-serif;margin:24px;background:#fff;color:#111}"
        "h1{font-size:34px}p.big{font-size:44px;margin:24px 0}canvas,img{display:block;margin:16px 0}</style>"
        f"</head><body><main><h1>{heading}</h1>{body}</main>{script}</body></html>"
    )


CANVAS_BODY = '<canvas id="status" width="760" height="120" style="background:#fff"></canvas>'
CANVAS_SCRIPT = f"""<script>
const canvas = document.getElementById('status');
const paint = canvas.getContext('2d');
paint.fillStyle = '#fff'; paint.fillRect(0, 0, 760, 120);
paint.fillStyle = '#000'; paint.font = 'bold 44px Arial, sans-serif';
paint.fillText({json.dumps(CANVAS_TEXT)}, 20, 70);
</script>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str | bytes, status: int = 200, content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/favicon.ico":
            with _LOCK:
                STATE["log"].append({"method": self.command, "path": path})
        if path == "/":
            self.send(page("Round 23 home", "Round 23 home", "<p>Pages for the picture tests.</p>"))
        elif path == "/banner":  # the words are in the picture only
            self.send(page("Banner", "Shop", '<img id="banner" src="/banner.png" width="720" height="160" alt="">'))
        elif path == "/banner-other":  # a look-alike: a banner that says something else
            self.send(page("Other banner", "Shop",
                           '<img id="banner" src="/banner-other.png" width="720" height="160" alt="">'))
        elif path == "/banner.png":
            self.send(banner(BANNER_TEXT), content_type="image/png")
        elif path == "/banner-other.png":
            self.send(banner("Winter Clearance"), content_type="image/png")
        elif path == "/canvas":  # an error message that only the canvas shows
            self.send(page("Checkout", "Checkout", CANVAS_BODY, CANVAS_SCRIPT))
        elif path == "/markup-error":  # a look-alike: the same message, in the markup
            self.send(page("Checkout", "Checkout", f'<p class="big" role="alert">{CANVAS_TEXT}</p>'))
        elif path == "/headline":  # its words change between runs
            self.send(page("News", "Daily news", f'<p class="big">{STATE["headline"]}</p>'
                           '<div style="width:300px;height:120px;background:#2b6cb0"></div>'))
        elif path == "/palette":  # a look-alike: only a colour changes between runs, the words stay
            self.send(page("Colours", "Colours", '<p class="big">Spring prices announced</p>'
                           f'<div style="width:600px;height:260px;background:{STATE["palette"]}"></div>'))
        elif path == "/__log":
            self.send(json.dumps(STATE["log"]), content_type="application/json")
        else:
            self.send(page("Not found", "Not found", "<p>There is nothing here.</p>"), 404)


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
