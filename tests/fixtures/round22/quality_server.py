"""Pages for the html audit and the SEO depth rules: each rule has a page that breaks it and a look-alike that must
stay clean. The site files (robots.txt, sitemap.xml) answer according to ``STATE["site"]``."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

STATE: dict = {"log": [], "site": "ok"}
_LOCK = threading.Lock()

SITEMAP = ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           "<url><loc>http://example.test/</loc></url></urlset>")
FRONT = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Front</title></head>'
         "<body><h1>Front page</h1></body></html>")


def reset() -> None:
    with _LOCK:
        STATE["log"] = []
        STATE["site"] = "ok"


def site_requests() -> list[str]:
    """The paths of robots.txt and sitemap requests, in order."""
    with _LOCK:
        return [e["path"] for e in STATE["log"] if e["path"] in ("/robots.txt", "/sitemap.xml", "/sitemaps/main.xml")]


def seo_page(host: str, body: str = "", head: str = "", title: str = "Quality page") -> str:
    """A page that is complete for the four basic checks, so only the rule under test can be missing."""
    return (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"description\" content=\"{title} of the round 22 quality fixture.\">{head}</head>"
        f"<body><main><h1>{title}</h1>{body}</main></body></html>"
    )


def og(host: str) -> str:
    return ('<meta property="og:title" content="Quality"><meta property="og:description" content="A page">'
            f'<meta property="og:image" content="http://{host}/card.png">')


NAV = ('<nav><a href="/seo/good">Home</a> <a href="/seo/noindex">Cart</a></nav>')
CLEAN_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Clean markup</title>
<script>var closing = "</div></p>"; var tag = '<b><i>';</script>
<style>.a > .b { color: red; }</style>
</head>
<body>
<h1 id="top">Clean markup</h1>
<p>An optional end tag is left out here.
<p>And here.
<ul>
<li>One
<li>Two
</ul>
<table>
<tr><td>a<td>b
<tr><td>c<td>d
</table>
<select id="pick"><option>x<option>y</select>
<br/><img src="/card.png" alt="" width="1" height="1"><input id="name">
<svg width="10" height="10" id="icon"><path d="M0 0L10 10"/><circle r="2"/></svg>
<template><div id="slot">inert</div></template>
<template><div id="slot">inert too</div></template>
<b><i>fine</i></b>
</body>
</html>
"""
PAGES_HTML = {
    "/html/clean": CLEAN_HTML,
    "/html/dup-ids": CLEAN_HTML.replace("<h1 id=\"top\">", "<h1 id=\"main\">")
    .replace("</body>", "<p id=\"main\">second</p><p id=\"main\">third</p><div id=\"box\"></div></body>"),
    "/html/no-doctype": CLEAN_HTML.replace("<!doctype html>\n", ""),
    "/html/no-lang": CLEAN_HTML.replace('<html lang="en">', "<html>"),
    "/html/empty-lang": CLEAN_HTML.replace('<html lang="en">', '<html lang="">'),
    "/html/no-charset": CLEAN_HTML.replace('<meta charset="utf-8">\n', ""),
    "/html/charset-http-equiv": CLEAN_HTML.replace(
        '<meta charset="utf-8">', '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">'),
    "/html/charset-header": CLEAN_HTML.replace('<meta charset="utf-8">\n', ""),
    "/html/misnested": CLEAN_HTML.replace("<b><i>fine</i></b>", "<b><i>crossed</b></i>"),
    "/html/unclosed": CLEAN_HTML.replace("<b><i>fine</i></b>", "<div><span>never closed</div><em>also open"),
    "/html/stray": CLEAN_HTML.replace("<b><i>fine</i></b>", "<span>fine</span></div>"),
    "/html/self-closing-div": CLEAN_HTML.replace("<b><i>fine</i></b>", "<div/><p>after</p>"),
    "/html/deprecated": CLEAN_HTML.replace("<b><i>fine</i></b>", "<center><font color=\"red\">old</font></center>"
                                           "<marquee>moving</marquee><font>again</font>"),
}


def robots_text(mode: str, host: str) -> str | None:
    if mode in ("missing", "spa"):
        return None
    sitemap = f"Sitemap: http://{host}/sitemap.xml\n"
    declared = f"User-agent: *\nDisallow:\nSitemap: http://{host}/sitemaps/main.xml\n"
    return {
        "block_all": "User-agent: *\nDisallow: /\n\n" + sitemap,
        "block_all_allowed": "User-agent: *\nDisallow: /\nAllow: /\n\n" + sitemap,
        "block_one_agent": "User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nDisallow:\n\n" + sitemap,
        "block_a_folder": "User-agent: *\nDisallow: /admin/  # private\n\n" + sitemap,
        "sitemap_404": declared,
        "sitemap_html": declared,
        "sitemap_bad_xml": declared,
        "sitemap_wrong_root": declared,
        "sitemap_other_host": "User-agent: *\nDisallow:\nSitemap: http://sitemaps.example.test/main.xml\n",
        "sitemap_default_only": "User-agent: *\nDisallow:\n",
        "no_sitemap": "User-agent: *\nDisallow:\n",
    }.get(mode, "User-agent: *\nDisallow: /private/\n\n" + sitemap)


def sitemap_answer(mode: str, path: str) -> tuple[int, str, str]:
    """(status, body, content type) of a sitemap path in this mode."""
    xml = "application/xml"
    if path == "/sitemaps/main.xml":
        return {
            "sitemap_404": (404, "Not found", "text/plain"),
            "sitemap_html": (200, FRONT, "text/html; charset=utf-8"),
            "sitemap_bad_xml": (200, "<urlset><url><loc>x</url>", xml),
            "sitemap_wrong_root": (200, "<?xml version=\"1.0\"?><rss><channel/></rss>", xml),
        }.get(mode, (200, SITEMAP, xml))
    if mode in ("missing", "no_sitemap"):
        return 404, "Not found", "text/plain"
    if mode == "spa":
        return 200, FRONT, "text/html; charset=utf-8"
    return 200, SITEMAP, xml


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # quiet tests
        pass

    def send(self, body: str, status: int = 200, content_type: str = "text/html; charset=utf-8",
             headers: dict | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def seo_pages(self, path: str, host: str) -> str | None:
        canonical = f'<link rel="canonical" href="http://{host}{path}">'
        good_alternates = (f'<link rel="alternate" hreflang="en" href="http://{host}{path}">'
                           f'<link rel="alternate" hreflang="fr-CA" href="http://{host}/fr{path}">'
                           f'<link rel="alternate" hreflang="x-default" href="http://{host}{path}">')
        ld = '<script type="application/ld+json">{"@context": "https://schema.org", "@type": "Organization"}</script>'
        pages = {
            "/seo/good": (NAV, canonical + og(host) + good_alternates + ld),
            "/seo/no-canonical": ("", og(host)),
            "/seo/two-canonicals": ("", canonical + f'<link rel="canonical" href="http://{host}/seo/other">' + og(host)),
            "/seo/other-host": ("", '<link rel="canonical" href="https://www.example.org/seo/other-host">' + og(host)),
            "/seo/relative-canonical": ("", '<link rel="canonical" href="/seo/relative-canonical">' + og(host)),
            "/seo/no-og": ("", canonical),
            "/seo/part-og": ("", canonical + '<meta property="og:title" content="Quality">'),
            "/seo/bad-hreflang": ("", canonical + og(host)
                                  + f'<link rel="alternate" hreflang="en_US" href="http://{host}{path}">'
                                  f'<link rel="alternate" hreflang="english" href="http://{host}/en{path}">'),
            "/seo/no-self": ("", canonical + og(host)
                             + f'<link rel="alternate" hreflang="fr" href="http://{host}/fr{path}">'
                             f'<link rel="alternate" hreflang="de" href="http://{host}/de{path}">'),
            "/seo/bad-jsonld": ("", canonical + og(host)
                                + '<script type="application/ld+json">{"@type": "Organization",}</script>'
                                + ld),
            "/seo/noindex": ("<p>This page keeps itself out of search.</p>",
                             '<meta name="robots" content="noindex, follow">'),
            "/seo/noindex-orphan": ('<p><a href="/seo/good">Back</a></p>', '<meta name="robots" content="noindex">'),
            "/seo/links-orphan": ('<p><a href="/seo/noindex-orphan">An article link</a></p>', canonical + og(host)),
        }
        if path not in pages:
            return None
        body, head = pages[path]
        return seo_page(host, body, head, title=path.strip("/").replace("/", " "))

    def other_method(self) -> None:
        """Nothing here accepts a write (or HEAD); the log keeps what was tried."""
        with _LOCK:
            STATE["log"].append({"method": self.command, "path": urlsplit(self.path).path})
        self.send("Method not allowed", 405, "text/plain")

    do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = other_method  # noqa: N815

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        host = self.headers.get("Host", "")
        with _LOCK:
            STATE["log"].append({"method": "GET", "path": path})
            mode = STATE["site"]
        if path == "/":
            self.send(FRONT)
        elif path in PAGES_HTML:
            # Only one page names its encoding in the header alone; the others leave it to their meta tag (or to nothing).
            kind = "text/html; charset=utf-8" if path == "/html/charset-header" else "text/html"
            self.send(PAGES_HTML[path], content_type=kind)
        elif path == "/robots.txt":
            text = robots_text(mode, host)
            if text is None and mode == "spa":
                self.send(FRONT)
            elif text is None:
                self.send("Not found", 404, "text/plain")
            else:
                self.send(text, 200, "text/plain")
        elif path in ("/sitemap.xml", "/sitemaps/main.xml"):
            status, body, kind = sitemap_answer(mode, path)
            self.send(body, status, kind)
        elif path == "/seo/bare":  # none of the four basic tags
            self.send("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"></head>"
                      "<body><p>Nothing to read here.</p></body></html>")
        elif path == "/card.png":
            self.send("", 404, "text/plain")
        elif (page := self.seo_pages(path, host)) is not None:
            self.send(page)
        elif path == "/__log":
            self.send(json.dumps(STATE["log"]), 200, "application/json")
        else:
            self.send("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Not found</title></head>"
                      "<body><h1>Not found</h1></body></html>", 404)


def make_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server
