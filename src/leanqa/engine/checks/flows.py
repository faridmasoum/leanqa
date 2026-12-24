"""Behavioural checks that need more than one page state: keyboard use, error pages, slow networks."""

from __future__ import annotations

import uuid
from typing import Any

from playwright.async_api import Page

from .. import js
from ..context import RunContext, url_key
from .monitor import PageMonitor


async def keyboard_nav(page: Page, ctx: RunContext, max_tabs: int = 40) -> None:
    """Tab through the page like a keyboard-only user."""
    focusable = await page.evaluate(js.FOCUSABLE_COUNT)
    if focusable < 2:
        # Recorded, so a keyboard check asked for shows why it did not run instead of vanishing from the report.
        reason = f"the page has {focusable} focusable element{'s' if focusable != 1 else ''}, so there is no Tab order"
        ctx.cover(page.url, "keyboard", "skipped", reason)
        ctx.log(f"keyboard_nav: {reason} ({page.url})")
        return
    ctx.cover(page.url, "keyboard")
    await page.evaluate("() => { if (document.activeElement) document.activeElement.blur(); window.scrollTo(0, 0); }")
    visited: list[dict[str, Any]] = []
    for _ in range(min(max_tabs, focusable + 3)):
        await page.keyboard.press("Tab")
        info = await page.evaluate(js.FOCUS_INFO)
        if info is None:
            continue
        if info["in_frame"]:
            break
        visited.append(info)
    where = url_key(page.url)
    unique = list({v["selector"]: v for v in visited}.values())
    if not unique:
        await ctx.add_issue(
            "a11y", "high", "Page cannot be used with the keyboard",
            f"Pressing Tab never moved focus to any of the {focusable} interactive elements. People who cannot "
            "use a mouse are locked out.", page=page, fingerprint=f"keyboard|none|{where}",
        )
        return
    if len(visited) >= 8 and len(unique) <= 2 and focusable > 4:
        await ctx.add_issue(
            "a11y", "medium", "Keyboard focus gets trapped",
            f"Tab keeps cycling between {len(unique)} elements although the page has {focusable}. "
            f"Stuck on: {unique[0]['selector']}", page=page, highlight=unique[0]["selector"],
            details={"visited": [v["selector"] for v in unique]}, fingerprint=f"keyboard|trap|{where}",
        )
    hidden = [v for v in unique if not v["indicator"]]
    if len(unique) >= 3 and len(hidden) / len(unique) > 0.5:
        listing = "\n".join(f"- {v['selector']} “{v['text']}”" for v in hidden[:6])
        await ctx.add_issue(
            "a11y", "low", f"{len(hidden)} of {len(unique)} focused elements show no focus indicator",
            "Keyboard users cannot see where they are. Do not remove outlines without providing a replacement "
            f"(:focus-visible).\n\n{listing}",
            page=page, highlight=hidden[0]["selector"], details={"elements": [v["selector"] for v in hidden]},
            fingerprint=f"keyboard|indicator|{where}",
        )


async def not_found(page: Page, ctx: RunContext, monitor: PageMonitor) -> None:
    """Visit an address that cannot exist and see how the site copes."""
    url = ctx.resolve(f"/leanqa-missing-{uuid.uuid4().hex[:8]}")
    monitor.muted = True
    try:
        response = await page.goto(url, wait_until="domcontentloaded")
        await page.wait_for_timeout(400)
        status = response.status if response else 0
        text = (await page.evaluate("() => (document.body ? document.body.innerText : '').trim()"))[:3000]
    finally:
        monitor.muted = False
    mentions = any(word in text.lower() for word in ("404", "not found", "doesn't exist", "does not exist",
                                                     "no such page", "introuvable",
                                                     "no encontrada", "nicht gefunden"))
    if status >= 500:
        await ctx.add_issue(
            "network", "high", f"Unknown address crashes the server ({status})",
            f"Requesting a page that does not exist returned HTTP {status} instead of a 404 page.",
            page=page, fingerprint="notfound|500",
        )
    elif not text:
        await ctx.add_issue(
            "layout", "medium", "Unknown address shows a blank page",
            "A page that does not exist renders nothing. Show a helpful “not found” page with a way back.",
            page=page, fingerprint="notfound|blank",
        )
    elif status == 200 and not mentions:
        await ctx.add_issue(
            "seo", "low", "Unknown address looks like a normal page (soft 404)",
            "A page that does not exist returned HTTP 200 and does not say it was not found. Visitors with a "
            "mistyped link get no hint, and search engines may index empty pages.",
            page=page, fingerprint="notfound|soft",
        )


async def slow_network(page: Page, ctx: RunContext, url: str) -> None:
    """Load the page on a slow connection and check the visitor is not left staring at nothing."""
    cdp = await page.context.new_cdp_session(page)
    try:
        await cdp.send("Network.enable")
        await cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 400, "downloadThroughput": 50 * 1024, "uploadThroughput": 25 * 1024,
        })
        await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
        try:
            await page.goto(url, wait_until="commit", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(5000)
        has_content = await page.evaluate(
            "() => !!document.body && ((document.body.innerText || '').trim().length > 0 "
            "|| document.querySelectorAll('img,svg,canvas,[role=progressbar],[aria-busy=true],.spinner,.loading,.skeleton').length > 0)"
        )
        if not has_content:
            await ctx.add_issue(
                "perf", "medium", "Blank screen for 5+ seconds on a slow connection",
                "On a slow mobile connection (about 400 kbit/s) nothing at all is visible five seconds after "
                "navigation. Show a skeleton or loading state, and keep the first render independent of large "
                "scripts.", page=page, fingerprint=f"slow|blank|{url_key(url)}",
            )
    finally:
        try:
            await cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1,
            })
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": False})
            await cdp.detach()
        except Exception:
            pass


async def nav_resilience(page: Page, ctx: RunContext, monitor: PageMonitor, urls: list[str]) -> None:
    """Back, forward and reload: the things real users do that scripted tests rarely cover."""
    if len(urls) < 2:
        return
    first, second = urls[0], urls[1]
    await page.goto(first, wait_until="domcontentloaded")
    await page.goto(second, wait_until="domcontentloaded")
    mark = monitor.mark()
    await page.go_back(wait_until="domcontentloaded")
    await page.wait_for_timeout(400)
    if url_key(page.url) != url_key(first):
        await ctx.add_issue(
            "network", "medium", "Browser Back button does not return to the previous page",
            f"After going from {first} to {second}, Back landed on {page.url}.", page=page,
            fingerprint=f"nav|back|{url_key(first)}|{url_key(second)}",
        )
    elif await _blank(page):
        await ctx.add_issue(
            "layout", "medium", "Page is blank after using the Back button",
            f"Going back to {first} rendered nothing.", page=page, fingerprint=f"nav|back-blank|{url_key(first)}",
        )
    await page.go_forward(wait_until="domcontentloaded")
    await page.wait_for_timeout(300)
    await page.reload(wait_until="domcontentloaded")
    await page.wait_for_timeout(400)
    if await _blank(page):
        await ctx.add_issue(
            "layout", "medium", "Page is blank after a reload",
            f"Reloading {page.url} rendered nothing. Deep links and refreshes must work.", page=page,
            fingerprint=f"nav|reload-blank|{url_key(page.url)}",
        )
    if monitor.since(mark)["page_errors"]:
        ctx.log("JavaScript errors appeared during back/forward/reload", "warning")


async def _blank(page: Page) -> bool:
    return await page.evaluate(
        "() => !document.body || ((document.body.innerText || '').trim().length === 0 "
        "&& document.querySelectorAll('img,svg,canvas,video').length === 0)"
    )
