"""The html audit: mistakes in the markup a server sends, read from the document as served.

The browser repairs most of them silently (it closes a tag nobody closed, drops a second ``id``, guesses the
encoding), so the live page shows nothing wrong. The served source is parsed here with the standard library's
tolerant parser instead; one finding per rule per page, with the first few examples and their line numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from playwright.async_api import Page

from ..context import RunContext, url_key
from ..safety import unsafe_url

# Severities: nothing here breaks a page for its visitors today, so none is above low. The doctype and the encoding
# decide how the browser reads the page (quirks mode, a guessed character set), the rest is hygiene.
LOW, INFO = "low", "info"
MAX_EXAMPLES = 5  # examples named in a finding's description; the full count is in its details
MAX_SOURCE = 2_000_000  # characters parsed; a longer document is cut (the log says so)
FETCH_TIMEOUT_MS = 8000

# Elements whose end tag the HTML specification lets an author leave out: the parser closes them when the parent
# closes or a sibling starts. Leaving them open is not a mistake.
OPTIONAL_END = frozenset({"html", "head", "body", "p", "li", "dt", "dd", "rt", "rp", "optgroup", "option",
                          "colgroup", "caption", "thead", "tbody", "tfoot", "tr", "td", "th"})
VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                  "track", "wbr", "keygen", "command"})
# Inside these the slash of ``<path/>`` really closes the element; in HTML proper it is ignored (``<div/>`` opens a div).
FOREIGN_ROOTS = frozenset({"svg", "math"})
DEPRECATED = ("center", "font", "marquee", "blink", "frame", "frameset", "big", "strike", "tt", "acronym")

RULES = {
    "ids": ("Duplicate id values in the HTML", LOW),
    "doctype": ("The page has no doctype", LOW),
    "lang": ("The html element has no lang attribute", LOW),
    "charset": ("The page does not declare its character encoding", LOW),
    "nesting": ("Tags are closed in the wrong order or never opened", LOW),
    "unclosed": ("Elements are never closed", LOW),
    "deprecated": ("The page uses deprecated HTML elements", INFO),
}
CHARSET_IN_CONTENT = re.compile(r"charset\s*=", re.I)


@dataclass
class HtmlFinding:
    rule: str
    title: str
    severity: str
    description: str
    total: int = 0
    examples: list[str] = field(default_factory=list)


class _Scan(HTMLParser):
    """One pass over the source: collects what the rules need and keeps the stack of open elements."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.doctype = False
        self.html_line = 0
        self.lang: str | None = None
        self.charset = False
        self.ids: dict[str, list[int]] = {}
        self.deprecated: dict[str, list[int]] = {}
        self.stack: list[tuple[str, int]] = []
        # Elements that an end tag further out closed while they were still open. If their own end tag comes later
        # the tags were crossed (misnested); if it never does they were never closed.
        self.forced: list[tuple[str, int]] = []
        self.crossed: list[str] = []
        self.stray: list[str] = []

    # --- tokens ---------------------------------------------------------
    def handle_decl(self, decl: str) -> None:
        if decl.strip().lower().startswith("doctype"):
            self.doctype = True

    def unknown_decl(self, data: str) -> None:  # a CDATA section or conditional comment: nothing to read
        pass

    def _open(self, tag: str, attrs: list[tuple[str, str | None]]) -> int:
        line = self.getpos()[0]
        values = {k: (v or "") for k, v in attrs}
        in_template = any(name == "template" for name, _ in self.stack)
        if values.get("id", "").strip() and not in_template:  # a template's content is inert: its ids never clash
            self.ids.setdefault(values["id"], []).append(line)
        if tag in DEPRECATED:
            self.deprecated.setdefault(tag, []).append(line)
        if tag == "html" and not self.html_line:
            self.html_line = line
            self.lang = values.get("lang")
        elif tag == "meta":
            if values.get("charset", "").strip():
                self.charset = True
            elif values.get("http-equiv", "").strip().lower() == "content-type" \
                    and CHARSET_IN_CONTENT.search(values.get("content", "")):
                self.charset = True
        return line

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self._open(tag, attrs)
        if tag not in VOID:
            self.stack.append((tag, line))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self._open(tag, attrs)
        foreign = tag in FOREIGN_ROOTS or any(name in FOREIGN_ROOTS for name, _ in self.stack)
        if tag not in VOID and not foreign:
            self.stack.append((tag, line))  # the browser ignores the slash on an HTML element: it stays open

    def handle_endtag(self, tag: str) -> None:
        line = self.getpos()[0]
        if tag in VOID:  # "</br>" and the like: the browser reads them as the start tag, not as a mistake to flag
            return
        index = next((i for i in range(len(self.stack) - 1, -1, -1) if self.stack[i][0] == tag), None)
        if index is None:
            late = next((i for i, (name, _) in enumerate(self.forced) if name == tag), None)
            if late is not None:
                _, opened = self.forced.pop(late)
                self.crossed.append(f"line {line}: </{tag}> comes after the tag that closed it (<{tag}> opened on "
                                    f"line {opened})")
            else:
                self.stray.append(f"line {line}: </{tag}> closes nothing that is open")
            return
        above = self.stack[index + 1:]
        del self.stack[index:]
        for name, opened in above:
            if name not in OPTIONAL_END:
                self.forced.append((name, opened))

    # --- results --------------------------------------------------------
    def unclosed(self) -> list[tuple[str, int]]:
        left = [(n, ln) for n, ln in self.stack if n not in OPTIONAL_END]
        return sorted(self.forced + left, key=lambda item: item[1])


def _examples(items: list[str]) -> str:
    more = f" (and {len(items) - MAX_EXAMPLES} more)" if len(items) > MAX_EXAMPLES else ""
    return "\n".join(f"- {item}" for item in items[:MAX_EXAMPLES]) + more


def _lines(lines: list[int]) -> str:
    return ", ".join(str(n) for n in lines[:4]) + (", ..." if len(lines) > 4 else "")


def check_html(source: str, content_type: str = "") -> list[HtmlFinding]:
    """The findings for the served document ``source`` (``content_type``: the Content-Type header, whose charset
    parameter counts as a declared encoding)."""
    scan = _Scan()
    scan.feed(source[:MAX_SOURCE])
    scan.close()
    found: list[HtmlFinding] = []

    def add(rule: str, description: str, examples: list[str]) -> None:
        title, severity = RULES[rule]
        found.append(HtmlFinding(rule, title, severity, description, len(examples), examples))

    duplicated = {k: v for k, v in scan.ids.items() if len(v) > 1}
    if duplicated:
        items = [f'id="{name}" is used {len(lines)} times (lines {_lines(lines)})' for name, lines in duplicated.items()]
        add("ids", "An id must be unique in a page: labels, anchors, scripts and screen readers use the first one "
                   "and ignore the rest.\n" + _examples(items), items)
    if not scan.doctype:
        add("doctype", "The document does not start with <!doctype html>, so browsers render it in quirks mode "
                       "(old box sizing and layout rules).", [])
    if not (scan.lang or "").strip():
        where = "the html element has no lang attribute" if scan.html_line else "the document has no html element"
        add("lang", f"Screen readers and translation tools pick the language from it, and {where}.", [])
    if not scan.charset and "charset" not in content_type.lower():
        add("charset", "Neither a <meta charset>, an http-equiv Content-Type nor the Content-Type header names the "
                       "encoding, so the browser guesses it and non-ASCII text can come out garbled.", [])
    nesting = scan.crossed + scan.stray
    if nesting:
        add("nesting", "Tags must close in the opposite order they opened; the browser repairs these, but not always "
                       "the way the author meant.\n" + _examples(nesting), nesting)
    unclosed = scan.unclosed()
    if unclosed:
        items = [f"<{name}> opened on line {line} is never closed" for name, line in unclosed]
        add("unclosed", "An element without an end tag runs on to the end of its parent; p, li, td, tr and option "
                        "may leave theirs out, these may not.\n" + _examples(items), items)
    if scan.deprecated:
        items = [f"<{name}> (lines {_lines(lines)})" for name, lines in scan.deprecated.items()]
        add("deprecated", "These elements are obsolete in HTML5 and browsers may stop supporting them; CSS and "
                          "current elements replace them.\n" + _examples(items), items)
    return found


async def served_html(page: Page, ctx: RunContext, url: str) -> tuple[str, str] | str:
    """The document ``url`` as the server sends it, with the Content-Type header: a GET through the browser
    context's own session. A string is why it could not be read."""
    if not ctx.same_origin(url) or not ctx.allowed(url):
        return "it is not on the project's own address"
    if reason := unsafe_url(url):
        return f"it is not requested again: {reason}"
    try:
        response = await page.context.request.get(url, timeout=FETCH_TIMEOUT_MS, max_redirects=5)
        kind = response.headers.get("content-type", "")
        if not response.ok:
            return f"the server answered {response.status}"
        return await response.text(), kind
    except Exception as exc:
        return f"it could not be fetched ({str(exc).splitlines()[0][:100] if str(exc) else type(exc).__name__})"


async def audit_html(page: Page, ctx: RunContext) -> None:
    url = page.url
    served = await served_html(page, ctx, url)
    if isinstance(served, str):
        ctx.log(f"html: {url} not audited: {served}")
        return
    source, content_type = served
    if "xml" in content_type.lower() and "html" not in content_type.lower():
        ctx.log(f"html: {url} is served as {content_type.split(';')[0]}, not HTML: the HTML rules do not apply")
        return
    if len(source) > MAX_SOURCE:
        ctx.log(f"html: {url}: only the first {MAX_SOURCE} characters of {len(source)} were read")
    found = check_html(source, content_type)
    # axe reports a missing lang itself (html-has-lang) when the accessibility audit ran on this page.
    axe_ran = any(m[0] == url_key(url) and m[2] == "a11y" for m in ctx.audited)
    if axe_ran and any(f.rule == "lang" for f in found):
        found = [f for f in found if f.rule != "lang"]
        ctx.log(f"html: {url}: the missing lang is left to the accessibility audit, which reports it")
    ctx.log(f"html: {url}: {len(source)} characters read, {len(found)} finding(s)"
            + (f" ({', '.join(f.rule for f in found)})" if found else ""))
    for finding in found:
        details: dict[str, Any] = {"rule": finding.rule, "count": finding.total, "examples": finding.examples[:20]}
        await ctx.add_issue("html", finding.severity, finding.title, finding.description, page=page, details=details,
                            fingerprint=f"html|{finding.rule}|{url_key(url)}")
