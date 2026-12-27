"""A site of picture pages for the image rules: weight for the shown size, old formats, animated GIFs, pictures with
no reserved space, lazy loading in the wrong place, and text inside pictures with and without a text alternative.
Every picture is drawn here with PIL, so the sizes are fixed by the seed and the thresholds have a wide margin."""

from __future__ import annotations

import io
import random
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

FONTS = ("/System/Library/Fonts/Supplemental/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf")
STATE: dict = {"log": []}
_LOCK = threading.Lock()
_RNG = random.Random(23)


def reset() -> None:
    with _LOCK:
        STATE["log"] = []


def requested() -> list[str]:
    with _LOCK:
        return list(STATE["log"])


def _encode(picture: Image.Image, fmt: str, **options) -> bytes:
    out = io.BytesIO()
    picture.save(out, format=fmt, **options)
    return out.getvalue()


def noise(width: int, height: int, amplitude: int) -> Image.Image:
    """Photo-like detail: every pixel is a little off its neighbour, which no encoder squeezes away."""
    channels = [Image.frombytes("L", (width, height),
                                bytes(128 + _RNG.randrange(-amplitude, amplitude) for _ in range(width * height)))
                for _ in range(3)]
    return Image.merge("RGB", channels)


def smooth(width: int, height: int, cells: int) -> Image.Image:
    """A soft picture of ``cells`` blurred patches: large in PNG, tiny in WebP, so the format is the difference."""
    return noise(cells, cells * 3 // 4, 60).resize((width, height), Image.BICUBIC)


def banner(words: str, size: tuple[int, int] = (720, 200)) -> bytes:
    """Black words on white, the way a promotion banner or a screenshot of a notice looks."""
    image = Image.new("RGB", size, "white")
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont | None = None
    for path in FONTS:
        if Path(path).exists():
            font = ImageFont.truetype(path, 40)
            break
    ImageDraw.Draw(image).text((24, 24), words, fill="black", font=font or ImageFont.load_default(size=40))
    return _encode(image, "PNG")


def gradient() -> bytes:
    """A decorative picture with no text in it."""
    image = Image.new("RGB", (720, 200))
    draw = ImageDraw.Draw(image)
    for x in range(720):
        draw.line([(x, 0), (x, 200)], fill=(40 + x // 5, 90, 200 - x // 5))
    return _encode(image, "PNG")


def animation(frames: int, size: tuple[int, int], colors: int, amplitude: int) -> bytes:
    pictures = [noise(*size, amplitude).convert("P", palette=Image.ADAPTIVE, colors=colors) for _ in range(frames)]
    return _encode(pictures[0], "GIF", save_all=True, append_images=pictures[1:], duration=100, loop=0)


_SMOOTH = smooth(800, 600, 24)
IMAGES: dict[str, tuple[bytes, str]] = {
    # 400x300 noise: about 80 KB as a JPEG (a heavy file when it is shown at 100x75, a normal one at 400x300).
    "/img/detail.jpg": (_encode(noise(400, 300, 70), "JPEG", quality=85), "image/jpeg"),
    "/img/smooth.png": (_encode(_SMOOTH, "PNG"), "image/png"),  # about 230 KB
    "/img/smooth.webp": (_encode(_SMOOTH, "WEBP", quality=80), "image/webp"),
    "/img/anim.gif": (animation(10, (200, 150), 64, 40), "image/gif"),  # about 300 KB, ten frames
    "/img/blink.gif": (animation(3, (60, 40), 16, 40), "image/gif"),  # a few KB
    "/img/still.gif": (_encode(noise(400, 300, 40).convert("P", palette=Image.ADAPTIVE, colors=64), "GIF"),
                       "image/gif"),  # about 125 KB, one frame
    "/img/soft.jpg": (_encode(smooth(400, 300, 12), "JPEG", quality=85), "image/jpeg"),  # a few KB
    "/img/banner.png": (banner("Summer sale starts now"), "image/png"),
    "/img/gradient.png": (gradient(), "image/png"),
}
IMAGES["/img/far.jpg"] = IMAGES["/img/detail.jpg"]  # the same picture as a file of its own
for _n in range(9):
    IMAGES[f"/img/promo-{_n}.png"] = (banner(f"Weekly special number {_n} today"), "image/png")


def page(title: str, body: str, head: str = "") -> str:
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} page of the round 23 picture fixture.\">{head}"
        f"</head><body><main><h1>{title}</h1>{body}</main></body></html>"
    )


SPACER = '<div style="height:3000px"><p>A long stretch of text-free space for the scroll.</p></div>'
BACKGROUND = ("<style>.hero{width:720px;height:200px;background:url(/img/banner.png) no-repeat}"
              ".plain{width:720px;height:200px;background:url(/img/gradient.png) no-repeat}</style>")


def pages() -> dict[str, str]:
    detail = '<img src="/img/detail.jpg" alt="Detail of a tiled floor" '
    soft = '<img src="/img/soft.jpg" alt="Soft shapes" '
    return {
        "/": page("Pictures", '<a href="/heavy">Heavy</a>'),
        # weight for the shown size
        "/heavy": page("Heavy", detail + 'width="100" height="75">'),
        "/fitting": page("Fitting", detail + 'width="400" height="300">'),
        # format
        "/oldformat": page("Old format", '<img src="/img/smooth.png" alt="Rolling hills" width="800" height="600">'),
        "/newformat": page("New format", '<img src="/img/smooth.webp" alt="Rolling hills" width="800" height="600">'),
        "/gif": page("Animated", '<img src="/img/anim.gif" alt="A flickering lamp" width="200" height="150">'),
        "/gif-small": page("Small animation", '<img src="/img/blink.gif" alt="A blinking dot" width="60" height="40">'),
        "/gif-still": page("Still GIF", '<img src="/img/still.gif" alt="A still scene" width="400" height="300">'),
        # reserved space
        "/nodims": page("No dimensions", soft + ">", "<style>img{max-width:100%;height:auto}</style>"),
        "/dims": page(
            "Reserved space",
            soft + 'width="400" height="300"><br>'
            + '<img src="/img/soft.jpg" alt="Soft shapes ratio" style="aspect-ratio:4/3;width:400px"><br>'
            + '<div style="height:300px;width:400px;overflow:hidden"><img src="/img/soft.jpg" '
            'alt="Soft shapes boxed" style="width:100%"></div>',
            "<style>img{max-width:100%;height:auto}</style>"),
        # lazy loading
        # The far picture is another file: one that the first screen also shows is loaded at once anyway.
        "/eager-far": page("Eager far below", detail + 'width="400" height="300">' + SPACER
                           + detail.replace("Detail", "Second detail").replace("detail.jpg", "far.jpg")
                           + 'width="400" height="300">'),
        "/lazy-far": page("Lazy far below", detail + 'width="400" height="300">' + SPACER
                          + detail.replace("Detail", "Second detail") + 'width="400" height="300" loading="lazy">'
                          + '<img src="/img/soft.jpg" alt="Soft shapes" width="400" height="300">'),
        "/lazy-hero": page("Lazy hero", detail + 'width="400" height="300" loading="lazy">' + SPACER),
        "/small-far": page("Small far below", '<p>Intro.</p>' + SPACER
                           + '<img src="/img/soft.jpg" alt="Soft shapes" width="400" height="300">'),
        # text inside pictures
        "/text": page("Text", '<img src="/img/banner.png" width="720" height="200">'),
        "/text-empty-alt": page("Text with an empty alt", '<img src="/img/banner.png" alt="" width="720" height="200">'),
        "/text-link": page("Text link", '<a href="/"><img src="/img/banner.png" width="720" height="200"></a>'),
        "/text-alt": page("Text with alt", '<img src="/img/banner.png" alt="Summer sale starts now" '
                          'width="720" height="200">'),
        "/text-label": page("Text with a label", '<img src="/img/banner.png" aria-label="Summer sale" '
                            'width="720" height="200">'),
        "/text-caption": page("Text with a caption", '<figure><img src="/img/banner.png" width="720" height="200">'
                              "<figcaption>The summer sale banner</figcaption></figure>"),
        "/text-named-link": page("Text in a named link", '<a href="/"><img src="/img/banner.png" width="720" '
                                 'height="200"> Summer sale</a>'),
        "/text-decorative": page("Decorative", '<img src="/img/banner.png" role="presentation" width="720" '
                                 'height="200"><div aria-hidden="true"><img src="/img/banner.png" width="720" '
                                 'height="200"></div>'),
        "/text-none": page("No text in the picture", '<img src="/img/gradient.png" width="720" height="200">'),
        "/text-small": page("Small picture", '<img src="/img/banner.png" width="100" height="30">'),
        "/text-background": page("Text in a background", '<div class="hero"></div>', BACKGROUND),
        "/text-background-plain": page("Plain background", '<div class="plain"></div>', BACKGROUND),
        "/text-background-labelled": page("Labelled background", '<div class="hero" role="img" aria-label="Summer '
                                          'sale"></div>', BACKGROUND),
        "/many": page("Many banners", "".join(f'<img src="/img/promo-{n}.png" width="720" height="200">'
                                              for n in range(9))),
        "/many-again": page("Many more banners", "".join(f'<img src="/img/promo-{n}.png" width="720" height="200">'
                                                         for n in range(4, 9))
                            + '<img src="/img/banner.png" width="720" height="200">'),
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path != "/favicon.ico":
            with _LOCK:
                STATE["log"].append(self.command + " " + path)
        if path in IMAGES:
            self.send(*IMAGES[path])
        elif path in PAGES:
            self.send(PAGES[path].encode(), "text/html; charset=utf-8")
        else:
            self.send(page("Not found", "<p>There is nothing here.</p>").encode(), "text/html; charset=utf-8", 404)


PAGES = pages()


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
