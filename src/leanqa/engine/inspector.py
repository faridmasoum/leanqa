"""One look at a page with everything a browser's developer tools show: its markup, visible text, accessibility
outline, speed numbers, cookies and storage (names and sizes, never values), and a screenshot.

The ``inspect`` step gathers these and writes them into the run's artifact folder; the request log
(``network.jsonl``) and the console record (``console.jsonl``) of the run complete the picture. Nothing here changes
the page or sends a request: it only reads.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Page

from ..db import new_id
from . import js
from .context import RunContext

PARTS = ("html", "text", "outline", "perf", "storage", "screenshot")
TEXT_MAX = 40_000  # characters of visible text kept
OUTLINE_MAX = 40_000  # characters of the accessibility outline kept

FACTS = r"""
() => {
  const count = (selector) => document.querySelectorAll(selector).length;
  const meta = (name) => (document.querySelector(`meta[name="${name}" i]`) || {}).content || '';
  const sizes = (store) => {
    const out = [];
    try {
      for (let i = 0; i < store.length && i < 60; i++) {
        const key = store.key(i);
        out.push({ key, chars: (store.getItem(key) || '').length });
      }
    } catch (e) { /* storage can be denied to the page */ }
    return out;
  };
  const headings = [...document.querySelectorAll('h1, h2, h3')].slice(0, 30)
    .map((h) => ({ level: Number(h.tagName[1]), text: (h.innerText || '').trim().slice(0, 100) }));
  return {
    title: document.title,
    lang: document.documentElement.lang || '',
    charset: document.characterSet || '',
    doctype: document.doctype ? document.doctype.name : '',
    description: meta('description').slice(0, 300),
    viewport_meta: meta('viewport'),
    counts: {
      nodes: count('*'), forms: count('form'), inputs: count('input, select, textarea'), buttons: count('button'),
      links: count('a[href]'), images: count('img'), scripts: count('script'), stylesheets: count('link[rel~="stylesheet" i]'),
      iframes: count('iframe'),
    },
    headings,
    local_storage: sizes(window.localStorage),
    session_storage: sizes(window.sessionStorage),
    service_worker: !!(navigator.serviceWorker && navigator.serviceWorker.controller),
  };
}
"""


def wanted_parts(value: Any) -> tuple[str, list[str]]:
    """``(name, parts)`` of an inspect step's value: a name, a list of parts, or {name, parts}. Unknown parts are
    left out; no parts given means all of them."""
    name, parts = "", []
    if isinstance(value, dict):
        name, parts = str(value.get("name") or ""), value.get("parts") or []
    elif isinstance(value, list | tuple):
        parts = list(value)
    elif value:
        name = str(value)
    chosen = [p for p in PARTS if p in [str(x).strip().lower() for x in parts]] if parts else list(PARTS)
    return name, chosen or list(PARTS)


async def inspect_page(page: Page, ctx: RunContext, value: Any = None) -> dict[str, Any]:
    """Gather the parts asked for and write them beside the run's other artifacts. Returns the record that is also
    saved as ``inspect-<id>.json``: facts inline, larger parts as file paths relative to the artifacts directory.
    A part that cannot be read is named in ``missing`` with the reason; the step itself never fails for it."""
    name, parts = wanted_parts(value)
    ident = new_id()
    found: dict[str, Any] = {"url": ctx.redact(page.url), "path": urlsplit(page.url).path or "/", "name": name,
                             "viewport": ctx.viewport, "parts": parts, "files": {}, "missing": {}}

    async def part(key: str, work: Any) -> None:
        if key not in parts:
            return
        try:
            await work()
        except Exception as exc:  # one unreadable part must not lose the others
            found["missing"][key] = str(exc).splitlines()[0][:160] if str(exc) else type(exc).__name__

    def save(key: str, suffix: str, text: str, limit: int) -> None:
        cut = len(text) > limit
        body = ctx.redact(text[:limit]) + (f"\n[cut: the page has {len(text)} characters]" if cut else "")
        filename = f"inspect-{ident}.{suffix}"
        (ctx.run_dir / filename).write_text(body, encoding="utf-8")
        found["files"][key] = f"{ctx.run_id}/{filename}"

    async def facts() -> None:
        found.update(await page.evaluate(FACTS))

    async def html() -> None:
        saved = await ctx.snapshot_html(page, "inspect")
        if not saved:
            raise RuntimeError("the page's markup could not be saved")
        found["files"]["html"] = saved

    async def text() -> None:
        save("text", "txt", await page.evaluate("() => document.body ? document.body.innerText : ''"), TEXT_MAX)

    async def outline() -> None:
        save("outline", "aria.yml", await page.locator("body").aria_snapshot(timeout=5000), OUTLINE_MAX)

    async def perf() -> None:
        found["perf"] = await page.evaluate(js.PERF)

    async def storage() -> None:
        cookies = await page.context.cookies(page.url)
        found["cookies"] = [{"name": c.get("name", ""), "domain": c.get("domain", ""), "path": c.get("path", ""),
                             "secure": bool(c.get("secure")), "http_only": bool(c.get("httpOnly")),
                             "same_site": c.get("sameSite", ""), "session": (c.get("expires") or -1) < 0,
                             "chars": len(str(c.get("value") or ""))} for c in cookies[:60]]

    async def screenshot() -> None:
        saved = await ctx.screenshot(page, "inspect")
        if not saved:
            raise RuntimeError("the screenshot could not be taken")
        found["files"]["screenshot"] = saved

    try:
        await facts()  # always: small, and every other part is read against it
    except Exception as exc:
        found["missing"]["facts"] = str(exc).splitlines()[0][:160]
    for key, work in (("html", html), ("text", text), ("outline", outline), ("perf", perf), ("storage", storage),
                      ("screenshot", screenshot)):
        await part(key, work)
    if "storage" not in parts:  # names of stored keys are part of "storage": not asked, not kept
        found.pop("local_storage", None)
        found.pop("session_storage", None)
    filename = f"inspect-{ident}.json"
    (ctx.run_dir / filename).write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
    found["file"] = f"{ctx.run_id}/{filename}"
    ctx.log(f"inspect {found['path']}: {', '.join(parts)} saved as {found['file']}"
            + (f"; not read: {', '.join(f'{k} ({v})' for k, v in found['missing'].items())}"
               if found["missing"] else ""))
    return found
