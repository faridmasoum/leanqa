"""Real input: the mouse travels to what it clicks, pages scroll with the wheel, pages open by clicking their link.

Some front-end frameworks only react to trusted pointer and wheel events, and client-side routers only run their
route code when a link is clicked (opening the address reloads the whole app instead). So, like a person, LeanQA
moves the mouse, scrolls with the wheel and follows links by clicking them. Everything here is quick (a move takes
about a quarter of a second) and falls back to the direct way when the real one cannot be done.

Two settings, global or per project, turn it off: ``real_input`` (mouse and wheel) and ``click_links`` (open pages
through their link). Off means exactly the old behaviour: instant clicks, script scrolling, ``page.goto``.
"""

from __future__ import annotations

import asyncio
import contextvars
import math
import random
import time
import weakref
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from playwright.async_api import Locator, Page, Response

from .context import url_key

if TYPE_CHECKING:
    from .context import RunContext

MOVE_MS = (140, 320)  # how long one mouse move takes, depending on the distance
MOVE_STEP_MS = 16  # one frame
WHEEL_STEP = 320  # pixels per wheel notch group
SCROLL_MS = 650  # the longest a scroll to one element takes before falling back to the script way
PAGE_SCROLL_MS = 1400  # the longest a top-to-bottom pass over a page takes
LINK_WAIT_MS = 5000  # how long a clicked link has to change the address

# The run this task belongs to (set by the runner), so helpers called without the run context still follow its
# settings. Each run is its own asyncio task, so runs never see each other's value.
current: contextvars.ContextVar[RunContext | None] = contextvars.ContextVar("leanqa_run", default=None)

_positions: weakref.WeakKeyDictionary[Page, tuple[float, float]] = weakref.WeakKeyDictionary()

# Finds a visible link on the page whose address matches; normalised like context.url_key (no trailing slash,
# sorted query, host in lower case). The fragment counts only when the wanted address has one: a link to /page
# does not open /page#pricing. Marks the link so a locator can reach it.
FIND_LINK = r"""
(target) => {
  let hash = '';
  try { hash = new URL(target, location.href).hash; } catch (e) {}
  const key = (href) => {
    try {
      const u = new URL(href, location.href);
      const path = u.pathname.replace(/\/+$/, '') || '/';
      const query = u.search.replace(/^\?/, '').split('&').filter(Boolean).sort().join('&');
      return u.protocol + '//' + u.host.toLowerCase() + path + (query ? '?' + query : '') + (hash ? u.hash : '');
    } catch (e) { return ''; }
  };
  const want = key(target);
  const here = key(location.href);
  if (!want || want === here) return null;
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity || 1) > 0.05;
  };
  for (const old of document.querySelectorAll('[data-leanqa-link]')) old.removeAttribute('data-leanqa-link');
  let best = null;
  for (const a of document.querySelectorAll('a[href]')) {
    if (a.hasAttribute('download')) continue;
    const t = (a.getAttribute('target') || '').toLowerCase();
    if (t && t !== '_self' && t !== '_top' && t !== '_parent') continue;
    if (key(a.getAttribute('href')) !== want || !shown(a)) continue;
    const r = a.getBoundingClientRect();
    const inView = r.top >= 0 && r.bottom <= innerHeight;
    if (!best || (inView && !best.inView)) best = { a, inView };
    if (inView) break;
  }
  if (!best) return null;
  best.a.setAttribute('data-leanqa-link', '1');
  return { text: (best.a.innerText || best.a.getAttribute('aria-label') || '').trim().slice(0, 80) };
}
"""


def real_input(ctx: RunContext | None) -> bool:
    ctx = ctx or current.get()
    return ctx is None or bool(ctx.option("real_input", True))


def click_links(ctx: RunContext | None) -> bool:
    ctx = ctx or current.get()
    return ctx is not None and bool(ctx.option("click_links", True))


# --- the mouse ---------------------------------------------------------------------------------------------------
async def move_to(page: Page, x: float, y: float) -> None:
    """Move the mouse to (x, y) along a slightly curved path, like a hand, in a fraction of a second."""
    x0, y0 = _positions.get(page, (x - 120, y - 60))
    distance = math.hypot(x - x0, y - y0)
    if distance < 2:
        await page.mouse.move(x, y)
        _positions[page] = (x, y)
        return
    total = MOVE_MS[0] + min(1.0, distance / 1200) * (MOVE_MS[1] - MOVE_MS[0])
    steps = max(4, int(total / MOVE_STEP_MS))
    # a single control point off the straight line gives the gentle arc of a real movement
    bend = random.uniform(-0.12, 0.12) * distance
    cx = (x0 + x) / 2 + bend * (-(y - y0) / distance)
    cy = (y0 + y) / 2 + bend * ((x - x0) / distance)
    for i in range(1, steps + 1):
        t = i / steps
        t = t * t * (3 - 2 * t)  # ease in and out
        px = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x
        py = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y
        await page.mouse.move(px, py)
        await asyncio.sleep(MOVE_STEP_MS / 1000)
    _positions[page] = (x, y)


async def _viewport(page: Page) -> tuple[float, float]:
    size = page.viewport_size
    if size:
        return float(size["width"]), float(size["height"])
    try:
        w, h = await page.evaluate("() => [innerWidth, innerHeight]")
        return float(w), float(h)
    except Exception:
        return 1366.0, 800.0


async def scroll_to(page: Page, locator: Locator) -> None:
    """Bring ``locator`` into view with the mouse wheel; the script way when the wheel cannot (nested scrollers)."""
    deadline = time.monotonic() + SCROLL_MS / 1000
    _, height = await _viewport(page)
    last_top: float | None = None
    while time.monotonic() < deadline:
        box = await locator.bounding_box(timeout=1000)
        if box is None:
            break
        top, bottom = box["y"], box["y"] + box["height"]
        if top >= 0 and bottom <= height:
            return
        if last_top is not None and abs(top - last_top) < 1:
            break  # the wheel moves something else (the element sits in its own scroll box)
        last_top = top
        delta = (top - height / 3) if top > 0 else (top - height / 4)
        delta = max(-WHEEL_STEP * 3, min(WHEEL_STEP * 3, delta))
        await _ensure_mouse_on_page(page)
        await page.mouse.wheel(0, delta)
        await asyncio.sleep(0.05)
    try:
        await locator.scroll_into_view_if_needed(timeout=1500)
    except Exception:
        pass


async def _ensure_mouse_on_page(page: Page) -> None:
    """Wheel events go to what is under the mouse; before the first move that is the top-left corner."""
    if page not in _positions:
        width, height = await _viewport(page)
        await move_to(page, width / 2, height / 2)


async def prepare(page: Page, locator: Locator, ctx: RunContext | None) -> None:
    """Scroll ``locator`` into view and move the mouse onto it. Never raises: the click itself reports problems."""
    if not real_input(ctx):
        return
    try:
        await scroll_to(page, locator)
        box = await locator.bounding_box(timeout=1000)
        if box is None:
            return
        await move_to(page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    except Exception:
        pass


async def click(page: Page, locator: Locator, ctx: RunContext | None, **options: Any) -> None:
    """Click like a person: scroll to it, move the mouse there, click. Playwright's own click then does the
    press and release at that same spot, so its checks (covered, disabled, moving) still apply."""
    await prepare(page, locator, ctx)
    await locator.click(**options)


async def dblclick(page: Page, locator: Locator, ctx: RunContext | None, **options: Any) -> None:
    await prepare(page, locator, ctx)
    await locator.dblclick(**options)


async def hover(page: Page, locator: Locator, ctx: RunContext | None, **options: Any) -> None:
    await prepare(page, locator, ctx)
    await locator.hover(**options)


async def scroll_page(page: Page, ctx: RunContext | None) -> None:
    """One pass from top to bottom with the wheel and back to the top, so content that loads or animates in on
    scroll is there when the page is checked. Bounded in time; nothing happens for a page that does not scroll."""
    if not real_input(ctx):
        return
    try:
        sizes = await page.evaluate(
            "() => [scrollY, Math.max(document.documentElement.scrollHeight, document.body ? "
            "document.body.scrollHeight : 0), innerHeight]")
    except Exception:
        return
    _, full, height = sizes
    if full <= height + 40:
        return
    await _ensure_mouse_on_page(page)
    deadline = time.monotonic() + PAGE_SCROLL_MS / 1000
    step = max(WHEEL_STEP, (full - height) / 8)  # at most about 8 notches down, whatever the page length
    try:
        while time.monotonic() < deadline:
            y, full, height = await page.evaluate(
                "() => [scrollY, Math.max(document.documentElement.scrollHeight, document.body ? "
                "document.body.scrollHeight : 0), innerHeight]")
            if y + height >= full - 4:
                break
            await page.mouse.wheel(0, step)
            await asyncio.sleep(0.07)
        for _ in range(12):
            y = await page.evaluate("() => scrollY")
            if y <= 0:
                break
            await page.mouse.wheel(0, -max(step * 2, y))
            await asyncio.sleep(0.04)
        if await page.evaluate("() => scrollY") > 0:
            await page.evaluate("() => window.scrollTo(0, 0)")
    except Exception:
        pass


# --- opening pages -----------------------------------------------------------------------------------------------
async def click_link_to(page: Page, ctx: RunContext, url: str) -> tuple[Response | None, str] | None:
    """Open ``url`` by clicking a visible link to it on the page that is open. Returns (the document response, or
    None for a client-side route change; the link text) or None when there is no such link or the click did not
    lead anywhere (then nothing has changed and the caller opens the address)."""
    if not click_links(ctx) or not page.url.startswith("http"):
        return None
    try:
        found = await page.evaluate(FIND_LINK, url)
    except Exception:
        return None
    if not found:
        return None
    locator = page.locator('[data-leanqa-link="1"]').first
    responses: list[Response] = []

    def on_response(response: Response) -> None:
        try:
            if response.request.is_navigation_request() and response.frame == page.main_frame:
                responses.append(response)
        except Exception:
            pass

    before = url_key(page.url)
    page.on("response", on_response)
    try:
        try:
            await click(page, locator, ctx, timeout=3000, no_wait_after=True)
        except Exception:
            return None
        try:
            await page.wait_for_url(lambda u: url_key(u) != before, timeout=LINK_WAIT_MS,
                                    wait_until="commit")
        except Exception:
            ctx.log(f"the link “{found.get('text') or url}” on {page.url} did not change the address within "
                    f"{LINK_WAIT_MS // 1000}s when clicked; opening {url} by its address instead", "warning")
            ctx.actions["links_inert"] = ctx.actions.get("links_inert", 0) + 1
            ctx.inert_links.append({"from": page.url, "to": url, "text": found.get("text") or ""})
            return None
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=ctx.settings.nav_timeout_ms)
        except Exception:
            pass
    finally:
        page.remove_listener("response", on_response)
    return (responses[-1] if responses else None), (found.get("text") or "")


def _landed_on(page: Page, response: Response | None, url: str) -> bool:
    """Is the page on the address a link click was meant to open? Same address as ``url_key`` reads it (no
    trailing slash, no fragment, sorted query). A server redirect from that address to another one still counts:
    the app moved the visitor, the link was the right one."""
    wanted = url_key(urljoin(page.url, url)) if not url.startswith("http") else url_key(url)
    if url_key(page.url) == wanted:
        return True
    request = response.request if response is not None else None
    while request is not None:
        if url_key(request.url) == wanted:
            return True
        request = request.redirected_from
    return False


async def open_page(page: Page, ctx: RunContext, url: str, *, source: str = "") -> tuple[Response | None, str]:
    """Open ``url`` the way a person would: click its link on the open page; else go to the page the link was
    found on and click it there; else open the address. Returns (the document response, how: "click", "click
    (client-side)" or "address"). Raises like ``page.goto`` when the address itself cannot be opened."""
    from ..scenarios.model import has_template

    if has_template(url):
        raise ValueError(f"the address {url} still holds a placeholder (${{...}}, {{{{...}}}}); it was not opened. "
                         "Write the real path in the scenario")
    if click_links(ctx):
        clicked = await click_link_to(page, ctx, url)
        if clicked is None and source and url_key(source) != url_key(page.url) and ctx.same_origin(source):
            try:
                back = await page.goto(source, wait_until="domcontentloaded")
                if back is None or back.status < 400:
                    clicked = await click_link_to(page, ctx, url)
            except Exception:
                clicked = None
        if clicked is not None and not _landed_on(page, clicked[0], url):
            # the click led somewhere else (a menu link whose handler goes elsewhere): open the address asked for
            landed = page.url
            ctx.log(f"clicked «{clicked[1] or url}» to open {url} but landed on {landed}: opening {url} directly",
                    "warning")
            clicked = None
        if clicked is not None:
            response, text = clicked
            how = "click" if response is not None else "click (client-side)"
            ctx.nav_kind[url_key(page.url)] = how
            ctx.page_actions.append(f"opened {url} by clicking the link «{text or url}» instead of typing the address"
                                    + (f"; the address became {page.url}" if page.url != url else ""))
            return response, how
    response = await page.goto(url, wait_until="domcontentloaded")
    ctx.nav_kind[url_key(page.url)] = "address"
    return response, "address"
