"""Behavioural checks that need more than one page state: keyboard use, error pages, slow networks, no network."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any
from urllib.parse import urljoin

from playwright.async_api import CDPSession, Page

from ...scenarios.model import BYTES_PER_KBIT, resolve_throttle
from .. import interact, js, sidefx
from ..context import RunContext, url_key
from .monitor import PageMonitor

# slow_network's own connection (kept as it always was): 400 ms, 400 kbit/s down, 200 kbit/s up.
SLOW_NETWORK = {"latency_ms": 400, "down_kbps": 400, "up_kbps": 200}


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


async def cdp_session(page: Page, ctx: RunContext, what: str) -> CDPSession | None:
    """A DevTools session on the page, or None where there is none (Firefox, WebKit): the check says it cannot
    measure there instead of failing."""
    try:
        return await page.context.new_cdp_session(page)
    except Exception as exc:
        ctx.log(f"{what}: not measurable on this browser (no DevTools protocol: {str(exc).splitlines()[0][:120]})")
        return None


async def set_network(cdp: CDPSession, *, offline: bool = False, latency_ms: float = 0, down_kbps: float | None = None,
                      up_kbps: float | None = None) -> None:
    """Network conditions on a session. None is unlimited. One helper for the throttle step, slow_network and
    offline, so a preset means the same numbers everywhere."""
    def speed(kbps: float | None) -> int:
        return -1 if kbps is None else max(int(kbps * BYTES_PER_KBIT), 1)

    await cdp.send("Network.enable")
    await cdp.send("Network.emulateNetworkConditions", {
        "offline": offline, "latency": latency_ms, "downloadThroughput": speed(down_kbps),
        "uploadThroughput": speed(up_kbps),
    })


async def throttle(page: Page, ctx: RunContext, value: Any) -> None:
    """The throttle step: network and CPU conditions for the rest of the scenario, until the next throttle step or
    its end (reset_conditions). One DevTools session is kept on the context for it; the working tab is the same
    for the whole scenario (tabs the app opens are closed at once), so there is no other page to apply it to."""
    spec = resolve_throttle(value)
    await reset_conditions(ctx)
    plain = spec["network"] == "none" and spec["cpu"] == 1
    if plain:
        ctx.log("throttle: back to normal speed (no network or CPU limits)")
        return
    cdp = await cdp_session(page, ctx, "throttle")
    if cdp is None:
        return
    try:
        await set_network(cdp, offline=spec["offline"], latency_ms=spec["latency_ms"], down_kbps=spec["down_kbps"],
                          up_kbps=spec["up_kbps"])
        await cdp.send("Emulation.setCPUThrottlingRate", {"rate": spec["cpu"]})
    except Exception as exc:
        ctx.log(f"throttle: could not be applied: {str(exc).splitlines()[0][:160]}", "warning")
        return
    ctx.conditions_cdp = cdp
    if spec["offline"]:
        await page.context.set_offline(True)  # reaches a service worker's own requests, which the page's session does not
        ctx.conditions_context = page.context
    # The perf audit reads this: timings taken while throttled are not comparable with an unthrottled run.
    ctx.conditions = {"network": spec["network"], "cpu": spec["cpu"]}
    ctx.log(f"throttle: network {spec['network']}, CPU slowdown x{spec['cpu']:g}; timings in this scenario are not "
            "comparable with an unthrottled run")


async def reset_conditions(ctx: RunContext) -> None:
    """Take the scenario's throttle off (also when the scenario failed): network, CPU and the session itself."""
    cdp, ctx.conditions_cdp, ctx.conditions = ctx.conditions_cdp, None, None
    context, ctx.conditions_context = ctx.conditions_context, None
    if context is not None:
        try:
            await context.set_offline(False)
        except Exception:
            pass
    if cdp is None:
        return
    try:
        await set_network(cdp)
        await cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
    except Exception:
        pass
    try:
        await cdp.detach()
    except Exception:
        pass
    ctx.log("throttle: conditions reset")


async def slow_network(page: Page, ctx: RunContext, url: str) -> None:
    """Load the page on a slow connection and check the visitor is not left staring at nothing."""
    cdp = await page.context.new_cdp_session(page)
    try:
        await set_network(cdp, **SLOW_NETWORK)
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
            await set_network(cdp)
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": False})
            await cdp.detach()
        except Exception:
            pass


SW_STATE_JS = """async () => {
  if (!('serviceWorker' in navigator)) return 'none';
  const registration = await navigator.serviceWorker.getRegistration();
  if (!registration) return 'none';
  return navigator.serviceWorker.controller ? 'controlling' : 'registered';
}"""
SW_READY_JS = "() => navigator.serviceWorker.ready.then(() => true)"
MAIN_BLANK_JS = """() => {
  const main = document.querySelector('main, [role=main], #root, #app') || document.body;
  if (!main) return true;
  return (main.innerText || '').trim().length === 0
    && main.querySelectorAll('img,svg,canvas,video,iframe,input,button,select,textarea,table').length === 0;
}"""
OFFLINE_SETTLE_MS = 2000  # how long an in-page action gets to show its error or its message while offline
OFFLINE_NOTE = ("An offline fallback is a service worker that keeps the page (or a small “you are offline” page) in "
                "the browser's cache, so a visitor who loses the connection sees the app instead of the browser's "
                "error page. Most sites do not need one; this is information, not a defect.")


async def _worker_state(page: Page) -> str:
    """none | registered | controlling: does a service worker control this page? A worker registered by the load
    only controls pages opened after it, so the page is reloaded once (online) to see whether it takes over."""
    state = "none"
    for _ in range(6):  # a registration shows up a moment after the load
        state = await page.evaluate(SW_STATE_JS)
        if state != "none":
            break
        await page.wait_for_timeout(100)
    if state == "registered":
        try:
            await asyncio.wait_for(page.evaluate(SW_READY_JS), 5)
            state = await page.evaluate(SW_STATE_JS)
            if state == "registered":
                await page.reload(wait_until="load")
                state = await page.evaluate(SW_STATE_JS)
        except Exception:
            pass
    return state


async def _reload_offline(page: Page, url: str) -> tuple[bool, str]:
    """Open the page with the connection cut: (does it show content, what stopped it)."""
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=10000)
    except Exception as exc:
        return False, str(exc).splitlines()[0][:200]
    if page.url.startswith("chrome-error:"):
        return False, "the browser's own error page"
    if await _blank(page):
        return False, "the page is blank"
    return True, ""


async def safe_control(page: Page, ctx: RunContext, url: str) -> dict[str, Any] | None:
    """The first control a click can safely use to make the page fetch something: a plain control of the page,
    on this origin, whose label does not say it changes data (never a form submit, a dialog opener or a danger)."""
    controls = [
        c for c in await interact.discover(page)
        if not (c.get("writes") or sidefx.writes_label(c.get("label")) or c.get("danger") or c.get("submit")
                or c.get("frame") or c.get("popup") or c.get("region") == "dialog")
        and (not c.get("href") or ctx.same_origin(urljoin(url, c["href"])))
    ]
    # choose() leaves out what an earlier click of this run already used; this check wants the page's best control
    # whatever the crawl did before it.
    used, ctx.acted = ctx.acted, set()
    try:
        plan, _ = interact.choose(controls, ctx, url, allow_destructive=False)
    finally:
        ctx.acted = used
    return plan[0] if plan else None


async def offline(page: Page, ctx: RunContext, monitor: PageMonitor, urls: list[str]) -> None:
    """The pages with the connection cut. Half one: reload offline (a service worker may serve it). Half two: with
    the page open and the connection cut afterwards, an in-page action that fetches must not break the page."""
    muted, monitor.muted = monitor.muted, True  # the cut connection fails requests and scripts on purpose
    try:
        for url in urls:
            await _offline_page(page, ctx, url)
    finally:
        try:
            await page.context.set_offline(False)  # always back online, whatever happened
        except Exception:
            pass
        monitor.muted = muted
        ctx.log("offline: back online")


async def _offline_page(page: Page, ctx: RunContext, url: str) -> None:
    where = url_key(url)
    # The whole browser context goes offline, not only the page: a service worker has its own network, and one that
    # can still reach the server would make a page that fails offline look as if it works.
    online = page.context.set_offline
    await online(False)
    await page.goto(url, wait_until="load")
    state = await _worker_state(page)
    await online(True)
    shown, why = await _reload_offline(page, url)
    ctx.cover(url, "offline")
    if shown and state == "controlling":
        ctx.log(f"offline: {url} works offline (a service worker serves it)")
    elif shown:
        ctx.log(f"offline: {url} showed content offline without a service worker (the browser's cache)")
    else:
        ctx.log(f"offline: {url} does not open offline ({why}); service worker: {state}")
        sees = "a blank page" if why == "the page is blank" else "the browser's own error page"
        await ctx.add_issue(
            "network", "info", "The page does not work offline",
            f"Reloading the page without a connection shows {sees}"
            + (", although the app registers a service worker" if state != "none" else ", and the app has no "
               "service worker") + f". {OFFLINE_NOTE}",
            url=url, fingerprint=f"offline|reload|{where}", details={"service_worker": state, "reason": why},
        )
    # Half two starts from a loaded page with the connection up, then cuts it.
    await online(False)
    await page.goto(url, wait_until="load")
    control = await safe_control(page, ctx, url)
    if control is None:
        reason = "no control on the page is safe to click (none that only reads, on this site)"
        ctx.cover(url, "offline:in-page", "skipped", reason)
        ctx.log(f"offline: in-page half skipped on {url}: {reason}")
        return
    errors: list[str] = []

    def collect(error: Exception) -> None:
        errors.append(str(error).splitlines()[0][:300] if str(error) else "Unknown error")

    await online(True)
    page.on("pageerror", collect)
    label = interact.describe(control)
    try:
        try:
            await interact.locate(page, control).click(timeout=3000)
        except Exception as exc:
            ctx.cover(url, "offline:in-page", "skipped", f"{label} could not be clicked")
            ctx.log(f"offline: {label} on {url} could not be clicked: {str(exc).splitlines()[0][:120]}")
            return
        await page.wait_for_timeout(OFFLINE_SETTLE_MS)
        moved = page.url.startswith("chrome-error:") or url_key(page.url) != where
        blank = False if moved else await page.evaluate(MAIN_BLANK_JS)
    finally:
        page.remove_listener("pageerror", collect)
    ctx.cover(url, "offline:in-page")
    if moved:
        ctx.log(f"offline: {label} on {url} opens another page, not an in-page action; nothing to judge")
        return
    if errors or blank:
        ctx.log(f"offline: {label} on {url} broke the page while offline ({errors[0] if errors else 'blank'})")
        await ctx.add_issue(
            "network", "low", "The page breaks when the connection drops",
            f"With the page open and the connection cut, clicking {label} "
            + (f"raised an uncaught error: {errors[0]}" if errors else "left the main area of the page blank")
            + ". A failed request should show a message (“You are offline, try again”) and leave the page usable.",
            page=page, url=url, fingerprint=f"offline|inpage|{where}",
            details={"control": control.get("label") or "", "errors": errors[:5], "blank": blank},
        )
    else:
        ctx.log(f"offline: {label} on {url} left the page intact while offline")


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
