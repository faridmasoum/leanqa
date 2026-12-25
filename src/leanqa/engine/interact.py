"""Clicking through a page: the controls a person could use, one at a time.

On every page the crawler opens, the buttons, tabs, menus, toggles and other clickable elements that are not plain
links are found in the DOM (``js.ACTIONS``), clicked one by one, and what each click did is looked at:

* a dialog opened  -> its accessibility is checked, the controls inside it are tried, it is closed again (with
                      Escape first), and a form inside it is tested like any other form;
* the address changed -> the new page goes into the crawler's queue and the original page is opened again;
* part of the page changed (a tab, an accordion, a menu) -> fine, noted;
* nothing happened at all -> reported, because a button that does nothing is a defect.

Controls that look destructive (delete, pay, sign out, send a code) are never clicked unless the project allows
it. Everything is decided from the DOM; no model is asked. The DOM is more exact here than an image detector
would be: it knows each element's role, label, state and whether something covers it.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Dialog, Locator, Page

from . import human, js, overlays, sidefx, unlock
from .checks.monitor import PageMonitor
from .context import RunContext, url_key, url_pattern
from .netwatch import NetWatch

PAGE_BUDGET = 12  # clicks per page
GATE_BUDGET = 25  # extra clicks to satisfy a page whose main button waits for every item to be done
GATE_STEPS = 4
TOP_WORDS = re.compile(r"(back|scroll|go) to top|^\s*top\s*$", re.I)
HOME_WORDS = re.compile(r"^\s*(home|homepage)\s*$", re.I)
FIELD_KINDS = {"input", "select", "radio", "checkbox", "choice"}  # what the page-level unlock may touch  # a box that turns into its next step after its main button is followed this far
RUN_BUDGET = 200  # clicks per run
DIALOG_BUDGET = 6  # clicks inside one dialog
SAME_GROUP = 2  # of a list of look-alike items (cards, rows), only this many are clicked
SETTLE_MS = 150  # the first moment after a click; the rest is waited only while the page is still changing
NETWORK_QUIET_MS = 800  # longest wait for the network to go idle after a click (polling apps never do)
PAGE_TIME_S = 60.0  # clicking through one page stops after this long (project setting click_page_budget_s)
GLOBAL_REGIONS = {"header", "nav", "footer", "float"}  # the same on every page: clicked once per run
INNER_STEP = re.compile(r"next|continue|more|details|show|expand", re.I)
RESULTS = {
    "dialog": "opened a dialog", "navigated": "opened another page", "left": "left the site",
    "changed": "changed the page", "native": "showed a browser dialog", "tab": "opened a new tab",
    "nothing": "did nothing", "failed": "could not be clicked",
    "refetched": "asked the server again; nothing on the page changed",
    "blocked": "tried to change data; the request was held back",
}


# --- finding controls --------------------------------------------------------------------------------------------
async def discover(page: Page, root: str | None = None) -> list[dict[str, Any]]:
    try:
        return await page.evaluate(js.ACTIONS, {"root": root}) or []
    except Exception:
        return []


def locate(page: Page, control: dict[str, Any]) -> Locator:
    selector = f'[data-leanqa-act="{control["id"]}"]'
    if control.get("frame"):
        return page.frame_locator(control["frame"]).locator(selector).first
    return page.locator(selector).first


async def find(page: Page, control: dict[str, Any], root: str | None = None) -> dict[str, Any] | None:
    """The control again, after the page may have re-rendered or been reloaded."""
    try:
        if await locate(page, control).is_visible(timeout=500):
            return control
    except Exception:
        pass
    for fresh in await discover(page, root):
        if fresh["sig"] == control["sig"] and fresh["group"] == control["group"]:
            return fresh
    return None


def key_of(control: dict[str, Any], base: str) -> str:
    if control["region"] in GLOBAL_REGIONS:
        return f"g|{control['region']}|{control['sig']}|{control['group']}"
    return f"{url_pattern(base)}|{control['sig']}|{control['group']}"


CHAT_CONTROL = re.compile(r"\bchat\b|live ?chat|message us|send (a )?message|\bsupport\b|talk to us|help desk|"
                          r"\bmessenger\b|whats ?app|contact us", re.I)


def choose(controls: list[dict[str, Any]], ctx: RunContext, base: str,
           allow_destructive: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What to click on this page, most promising first, and what was left alone because it looks destructive."""
    plan: list[dict[str, Any]] = []
    risky: list[dict[str, Any]] = []
    groups: dict[str, int] = {}
    keys: set[str] = set()
    for control in sorted(controls, key=_priority):
        if control.get("submit"):
            continue  # submitting forms is the form tests' job
        key = key_of(control, base)
        if key in ctx.acted or key in keys:
            continue
        if control.get("danger") and not allow_destructive:
            risky.append(control)
            keys.add(key)
            continue
        if control.get("writes") and not sidefx.approved(ctx):
            # The label says clicking it changes data (Mark done, Dismiss, Send...) and nobody approved side effects:
            # not clicked at all. allow_destructive does not unlock these, only approval does (round 18).
            _left_alone_by_label(ctx, control, key)
            keys.add(key)
            continue
        if _sends_nothing(ctx) and (control["sig"] in ctx.writing_controls
                                           or CHAT_CONTROL.search(control.get("label") or "")):
            # Forms are not to be filled (declined, or a read-only goal): a chat launcher or a control that already
            # sent data is left alone, so the run writes nothing (round 14: a declined run still opened a chat).
            ctx.log(f"left alone {describe(control)}: it "
                    + ("sent data when clicked" if control["sig"] in ctx.writing_controls else "opens a chat or a "
                       "message box") + ", and forms are not to be filled in this run")
            _count(ctx, "left alone (it would send data)")
            keys.add(key)
            continue
        if _list_item(control):
            # Cards, rows, list entries: the first couple tell how the rest behave.
            if groups.get(control["group"], 0) >= SAME_GROUP:
                continue
            groups[control["group"]] = groups.get(control["group"], 0) + 1
        keys.add(key)
        plan.append(control)
    return plan[:PAGE_BUDGET], risky


def _left_alone_by_label(ctx: RunContext, control: dict[str, Any], key: str) -> None:
    """A control whose label says it changes data is set aside on a run without approval: said once per control,
    counted, and named in one notice for the run."""
    label = control.get("label") or ""
    if not ctx.say_once(f"left-alone|{key}", f"left alone {describe(control)}: its label says it changes data, and "
                        f"{sidefx.NOT_APPROVED}"):
        return
    _count(ctx, sidefx.LEFT_ALONE_COUNT)
    ctx.left_alone_writes += 1
    if label and label not in ctx.left_alone_labels and len(ctx.left_alone_labels) < 40:
        ctx.left_alone_labels.append(label)
    shown = ", ".join(f"«{name}»" for name in ctx.left_alone_labels[:8])
    more = f" and {ctx.left_alone_writes - 8} more" if ctx.left_alone_writes > 8 else ""
    detail = (f"Buttons whose label says they change data were not clicked: {shown}{more}. Side effects were not "
              "approved, so LeanQA's own exploring clicks change nothing in the app. approve_side_effects=true (or "
              "answering yes to the forms permission) lets LeanQA click them.")
    known = ctx.notices.get("writes-not-approved")
    if known is None:
        ctx.notice("writes-not-approved", "Buttons that change data were not clicked", detail, level="info")
    else:
        known["detail"] = ctx.redact(detail)[:2000]  # the notice names the labels met so far


def _list_item(control: dict[str, Any]) -> bool:
    """Buttons and tabs with their own labels are each worth a click; look-alike entries of a list are not."""
    return control.get("how") == "pointer" or control["role"] not in ("button", "tab", "menuitem", "switch", "summary")


def _priority(control: dict[str, Any]) -> tuple[int, int, int]:
    score = 0
    if control.get("popup"):
        score += 3
    if control.get("expanded") is not None:
        score += 2
    if control["role"] in ("tab", "menuitem", "switch"):
        score += 2
    if control["role"] == "button":
        score += 1
    if control.get("how") == "pointer":
        score -= 2
    if not control.get("label"):
        score -= 1
    if control["region"] in GLOBAL_REGIONS:
        score -= 1
    return (-score, control.get("y", 0), control.get("x", 0))


def describe(control: dict[str, Any]) -> str:
    label = control.get("label") or "(no label)"
    return f"«{label}» ({control['role']})"


# --- permission ---------------------------------------------------------------------------------------------------
async def allowed(ctx: RunContext) -> bool:
    """Clicking is on unless the project turns it off. It needs no question: what could delete, pay, sign out or
    send a code is never clicked, and a form a click reveals is only submitted with the form permission."""
    return ctx.project_settings.get("explore_clicks") is not False


# --- the page ----------------------------------------------------------------------------------------------------
async def explore_page(page: Page, ctx: RunContext, monitor: PageMonitor, *,
                       push: Callable[[str], None] | None = None) -> int:
    """Click the controls of the page that is open. Returns how many were clicked."""
    if not page.url.startswith("http") or not ctx.same_origin(page.url) or ctx.signing_in:
        return 0
    if not ctx.wants("clicks"):
        return 0
    if ctx.actions.get("clicked", 0) >= _run_budget(ctx):
        ctx.cover(page.url, "clicks", "skipped", f"the run's limit of {_run_budget(ctx)} clicks was reached "
                  "(project setting max_clicks)")
        return 0
    if not await allowed(ctx):
        ctx.cover(page.url, "clicks", "skipped", "clicking through controls is off (project setting explore_clicks)")
        return 0
    base = page.url
    allow_destructive = bool(ctx.project_settings.get("allow_destructive"))
    controls = await discover(page, ctx.scope.get("selector") or None)
    plan, risky = choose(controls, ctx, base, allow_destructive)
    held = not sidefx.approved(ctx) and any(c.get("writes") and not c.get("submit") for c in controls)
    try:
        modal = await page.evaluate(js.OPEN_MODAL)
    except Exception:
        modal = ""
    if modal:  # a modal is open on purpose: only its own controls can be reached
        _note_modal(ctx, base, modal)
        plan = [c for c in plan if c.get("region") == "dialog"]
    ctx.cover(base, "clicks", "done" if plan else "skipped",
              "" if plan else ("only controls that change data or look destructive were found" if held else
                               "only controls that look destructive were found" if risky else
                               "no clickable control was found"))
    for control in risky:
        ctx.acted.add(key_of(control, base))
        _count(ctx, "skipped")
        ctx.log(f"did not click {describe(control)} on {_path(base)}: it looks destructive")
    if not plan and not await unlock.gates(page):
        return 0
    native: list[str] = []

    def on_dialog(dialog: Dialog) -> None:
        native.append(f"{dialog.type}: {dialog.message[:160]}")
        asyncio.ensure_future(_dismiss(dialog))

    page.on("dialog", on_dialog)
    clicked = 0
    began = time.monotonic()
    budget = _page_budget(ctx)
    try:
        for n, control in enumerate(plan):
            await ctx.checkpoint()
            if ctx.actions.get("clicked", 0) >= _run_budget(ctx):
                ctx.log(f"stopped clicking: the run's limit of {_run_budget(ctx)} clicks was reached")
                break
            if time.monotonic() - began > budget:
                ctx.log(f"stopped clicking on {_path(base)} after {budget:.0f}s ({len(plan) - n} controls left; "
                        "project setting click_page_budget_s)", "warning")
                ctx.cover(base, "clicks", "done", f"stopped after {budget:.0f}s with {len(plan) - n} controls left")
                break
            if control.get("href") and not within(ctx, urljoin(base, control["href"])):
                ctx.acted.add(key_of(control, base))
                continue
            ctx.acted.add(key_of(control, base))
            await ctx.pause(0.5)
            if url_key(page.url) != url_key(base):
                await back_to(page, ctx, base)
            found = await find(page, control)
            if found is None:
                await back_to(page, ctx, base)
                found = await find(page, control)
            if found is None:
                continue
            clicked_at = time.monotonic()
            result = await try_control(page, ctx, monitor, found, base, push=push, native=native, opener=[found])
            ctx.phase_times["clicks"] = ctx.phase_times.get("clicks", 0.0) + time.monotonic() - clicked_at
            clicked += result != "failed"
            await monitor.flush()
        if url_key(page.url) != url_key(base):
            await back_to(page, ctx, base)
        if time.monotonic() - began <= budget:
            clicked += await _page_gate(page, ctx, monitor, base, push=push, native=native)
    finally:
        page.remove_listener("dialog", on_dialog)
        ctx.action = ""
        ctx.phase_times["pages_clicked"] = ctx.phase_times.get("pages_clicked", 0.0) + 1
    if url_key(page.url) != url_key(base):
        await back_to(page, ctx, base)
    return clicked


async def try_control(page: Page, ctx: RunContext, monitor: PageMonitor, control: dict[str, Any], base: str, *,
                      push: Callable[[str], None] | None, native: list[str], opener: list[dict[str, Any]],
                      inside: str | None = None) -> str:
    """Click one control and work out what it did."""
    label = describe(control)
    ctx.action = label
    before = {overlays.fingerprint(o) for o in await overlays.probe(page)}
    tabs_before = len(ctx.session.popups) if ctx.session is not None else 0
    native_before = len(native)
    mark = monitor.mark()
    net = NetWatch.of(page)
    net_mark = net.mark()
    url_before = page.url
    writes_before = _data_writes(ctx)
    pending_before = len(monitor.pending)
    blocked_before = len(ctx.blocked_writes)
    note = ""
    try:
        await page.evaluate(js.WATCH_START, None if control.get("frame") else f'[data-leanqa-act="{control["id"]}"]')
    except Exception:
        pass
    try:  # the click scrolls the control into view first: that scroll is not the control's effect
        if human.real_input(ctx):
            await human.prepare(page, locate(page, control), ctx)
        else:
            await locate(page, control).scroll_into_view_if_needed(timeout=1500)
    except Exception:
        pass
    scroll_before = await _scroll(page)
    await page.wait_for_timeout(120)
    still = abs(await _scroll(page) - scroll_before) < 2  # a page still scrolling by itself says nothing
    ctx.exploring_click = label  # the network guard holds back a write this click starts, unless approved
    try:
        try:
            await locate(page, control).click(timeout=3000, no_wait_after=True)
        except Exception as exc:
            ctx.action = ""
            reason = str(exc).splitlines()[0][:200]
            if "intercepts pointer events" in str(exc):
                await _report_covered(page, ctx, control, base, label, str(exc))
            _record(ctx, base, control, "failed", reason)
            return "failed"
        _count(ctx, "clicked")
        await _settle(page, ctx=ctx)
        # Every xhr/fetch the click started, GETs too, waited for until answered: a "Today" button that asks for the
        # same data again did send a request, even if the page looks the same afterwards.
        fetched = await net.settle(net_mark, grace_ms=250, timeout_ms=4000)
    finally:
        ctx.exploring_click = ""
    try:
        watch = await page.evaluate(js.WATCH_STOP)
    except Exception:
        watch = {"changes": 0}
    if len(ctx.blocked_writes) > blocked_before:
        return await _held_back(page, ctx, monitor, control, base, label, blocked_before, pending_before)
    seen = monitor.since(mark)
    if _sends_nothing(ctx) and _data_writes(ctx) > writes_before:
        ctx.writing_controls.add(control["sig"])
        ctx.log(f"{label} sent data when clicked; it is not clicked again in this run (forms are not to be filled)")

    if not ctx.same_origin(page.url):
        result = "left"
        await back_to(page, ctx, base)
    elif url_key(page.url) != url_key(url_before):
        result = "navigated"
        if push is not None and within(ctx, page.url):
            push(page.url)
        await back_to(page, ctx, base)
    else:
        await overlays.wait_loading(page, ctx)  # a loading screen after the click is not a dialog it opened
        opened = [o for o in await overlays.probe(page)
                  if overlays.fingerprint(o) not in before and not overlays.is_loader(o)]
        if opened and inside is None:
            result = "dialog"
            await explore_dialog(page, ctx, monitor, opened[0], control, base, opener=opener, native=native)
        elif opened:
            result = "dialog"  # a dialog from a dialog: noted and closed, not explored further
            await overlays._close(page, opened[0], overlays.dismiss_button(opened[0], "info"))
        elif len(native) > native_before:
            result = "native"
            ctx.log(f"{label} showed a browser dialog ({native[-1]}); LeanQA dismissed it")
        elif ctx.session is not None and len(ctx.session.popups) > tabs_before:
            result = "tab"
        elif (watch.get("changes") or seen["requests"] or seen["page_errors"] or seen["server_errors"]
              or (still and await _scrolled_by(page, control, scroll_before))):
            result = "changed"
            why = []
            if watch.get("handed"):
                why.append(f"called {watch['handed']}")
            elif watch.get("changes"):
                why.append(f"{watch['changes']} changes on the page, first: {watch.get('first')}")
            elif still:
                why.append("scrolled the page")
            if seen["requests"]:
                method, target = seen["requests"][0]
                why.append(f"sent {method} {urlsplit(target).path}")
            if seen["page_errors"]:
                why.append("threw an error")
            note = ", ".join(why)
        elif fetched:
            result = "refetched"
            note = "sent " + _same_url_counts(fetched.urls) + "; the answer changed nothing visible"
        else:
            result = "nothing"
            if not (scroll_before < 5 and TOP_WORDS.search(control.get("label") or "")):
                await _report_inert(page, ctx, control, base)  # (back to top, already at the top: nothing to do)
    _record(ctx, base, control, result, note)
    ctx.action = ""
    return result


async def _held_back(page: Page, ctx: RunContext, monitor: PageMonitor, control: dict[str, Any], base: str,
                     label: str, blocked_before: int, pending_before: int) -> str:
    """The click tried to send a write on a run without approval and the network guard stopped it. The control is
    not clicked again, what the aborted request caused (console errors, a failed request) is not reported, and the
    page is opened afresh to leave any error state the page showed."""
    held = ctx.blocked_writes[blocked_before:]
    sent = ", ".join(f"{b['method']} {b['path']}" for b in held[:3])
    ctx.writing_controls.add(control["sig"])
    await page.wait_for_timeout(150)  # the page's own handling of the aborted request (a console error) arrives now
    if len(monitor.pending) >= pending_before:
        dropped = len(monitor.pending) - pending_before
        del monitor.pending[pending_before:]
        if dropped:
            ctx.log(f"{dropped} finding(s) that followed the held-back request of {label} were not reported")
    for entry in held:  # it never reached the app: not a write the run made
        for write in reversed(ctx.writes):
            if write["method"] == entry["method"] and write["path"] == entry["path"] and write["status"] is None:
                ctx.writes.remove(write)
                break
    _count(ctx, sidefx.BLOCKED_COUNT)
    ctx.log(f"{label} tried to send {sent}; {sidefx.NOT_APPROVED}, so the request was held back and the control "
            "is not clicked again in this run")
    _record(ctx, base, control, "blocked", f"it tried to send {sent}; {sidefx.NOT_APPROVED}")
    ctx.action = ""
    await back_to(page, ctx, base)
    return "blocked"


COVER_HTML = re.compile(r"(<[a-zA-Z][^>]*>)[^\n]*?intercepts pointer events")


def _same_url_counts(urls: list[str], limit: int = 3) -> str:
    """"GET /api/packer?date=… ×2, POST /x": requests to the same address counted, not listed twice."""
    counts: dict[str, int] = {}
    for text in urls:
        text = text.replace(" (pending)", "").replace(" (failed)", "")
        method, _, url = text.partition(" ")
        parts = urlsplit(url)
        key = f"{method} {parts.path}" + (f"?{parts.query[:60]}" if parts.query else "")
        counts[key] = counts.get(key, 0) + 1
    shown = [k + (f" ×{n}" if n > 1 else "") for k, n in list(counts.items())[:limit]]
    more = f" and {len(counts) - limit} more" if len(counts) > limit else ""
    return ", ".join(shown) + more


def _note_modal(ctx: RunContext, base: str, title: str) -> None:
    """A dialog is open on purpose over this page: say so once, and do not report the page behind it."""
    if any(code.startswith("overlay") and base in (n.get("pages") or [n.get("url")])
           for code, n in ctx.notices.items()):
        return  # the dialog handling already told about this page's dialog: one message per dialog
    ctx.notice(f"modal-open|{url_pattern(base)}", f"A dialog is open on {_path(base)}: «{title}»",
               f"While «{title}» is open, the controls behind it cannot be reached, as intended. Only the dialog's "
               "own controls were tried; the page behind it was not tested.", url=base)


async def _report_covered(page: Page, ctx: RunContext, control: dict[str, Any], base: str, label: str,
                          error: str) -> None:
    """Something lies on top of the control: name it, unless it is LeanQA's own bar or the control was never
    meant to be reached (a closed panel)."""
    coverer: dict[str, Any] | None = None
    if not control.get("frame"):
        try:
            coverer = await page.evaluate(js.COVERER, f'[data-leanqa-act="{control["id"]}"]')
        except Exception:
            coverer = None
    html = COVER_HTML.search(error)
    if (coverer or {}).get("hud") or "leanqa" in (html.group(1).lower() if html else ""):
        ctx.log(f"{label} on {_path(base)} was under LeanQA's own test bar; not reported", "warning")
        return
    if coverer and (coverer.get("offscreen") or coverer.get("hidden")):
        return  # not on the screen at all (a closed panel, a skip link for screen readers): nothing covers it
    if coverer and coverer.get("modal"):
        _note_modal(ctx, base, coverer["modal"])
        return  # a dialog opened on purpose: the page behind it is meant to be out of reach
    if coverer and coverer.get("tag"):
        name = coverer["tag"] + (f"#{coverer['id']}" if coverer.get("id") else "") \
            + (f".{coverer['cls']}" if coverer.get("cls") else "")
        what = f"{name} ({coverer.get('w')}×{coverer.get('h')}px)"
    else:
        what = html.group(1)[:120] if html else "another element"
    await ctx.add_issue(
        "interaction", "low", f"{label} cannot be clicked: something covers it",
        f"On {_path(base)}, {what} lies on top of {label}, so a click does not reach it. Check overlapping layers "
        "(z-index) and invisible overlays.",
        page=page, highlight=None if control.get("frame") else f'[data-leanqa-act="{control["id"]}"]',
        details={"control": control.get("label"), "covered_by": coverer or (html.group(1)[:200] if html else "")},
        fingerprint=f"interaction|covered|{key_of(control, base)}",
    )


async def _selected_toggle(page: Page, ctx: RunContext, control: dict[str, Any]) -> bool | None:
    """The control is the selected half of a toggle. True: its sibling works (so the pair works, and the selected
    one is expected to do nothing); False: the sibling does nothing either; None: it is not a selected toggle."""
    if control.get("frame"):
        return None
    selector = f'[data-leanqa-act="{control["id"]}"]'
    try:
        found = await page.evaluate(js.SELECTED, selector)
    except Exception:
        return None
    if not found:
        return None
    if not found.get("sibling"):
        return True  # a single selected item: nothing to switch to, nothing to report
    try:
        await page.evaluate(js.WATCH_START, found["sibling"])
        await page.locator(found["sibling"]).first.click(timeout=3000, no_wait_after=True)
        await page.wait_for_timeout(400)
        watch = await page.evaluate(js.WATCH_STOP)
        changed = bool(watch.get("changes") or watch.get("handed"))
        if changed:  # put it back the way it was
            await page.locator(selector).first.click(timeout=3000, no_wait_after=True)
            await page.wait_for_timeout(200)
        ctx.log(f"{describe(control)} is already selected; its sibling «{found.get('label')}» "
                + ("works, so the pair is fine" if changed else "does nothing either"))
        return changed
    except Exception:
        return True
    finally:
        try:
            await page.evaluate("() => document.querySelectorAll('[data-leanqa-sibling]').forEach((x) => "
                                "x.removeAttribute('data-leanqa-sibling'))")
        except Exception:
            pass


async def _names_this_page(page: Page, label: str) -> bool:
    """Is ``label`` the name of the page already open (its title or main heading)?"""
    label = re.sub(r"\s+", " ", label).strip()
    if len(label) < 2:
        return False
    try:
        names = await page.evaluate(
            "() => [document.title, ...Array.from(document.querySelectorAll('h1')).map((h) => h.innerText)]")
    except Exception:
        return False
    return any(label in re.sub(r"\s+", " ", name or "") for name in names)


async def _scrolled_by(page: Page, control: dict[str, Any], before: float) -> bool:
    """Did the click scroll the page (to a section, to the top)? Playwright itself scrolls a covered control into
    view before clicking it: that scroll keeps the control on screen, a real one moves away from it."""
    if abs(await _scroll(page) - before) <= 40:
        return False
    if control.get("frame"):
        return True
    try:
        where = await page.evaluate(js.IN_VIEW, f'[data-leanqa-act="{control["id"]}"]')
    except Exception:
        return True
    return bool(where.get("fixed")) or not where.get("inView")


async def _scroll(page: Page) -> float:
    try:
        return float(await page.evaluate("() => window.scrollY"))
    except Exception:
        return 0.0


async def _report_inert(page: Page, ctx: RunContext, control: dict[str, Any], base: str) -> None:
    _count(ctx, "inert")
    # Only what clearly presents itself as a control: a pointer cursor alone may be decoration.
    if control.get("how") != "role" or not control.get("label") or control.get("inForm"):
        return
    if control["role"] not in ("button", "tab", "menuitem", "link", "switch", "summary"):
        return
    if HOME_WORDS.search(control.get("label") or "") and urlsplit(base).path.rstrip("/") in ("", "/pwa", "/app"):
        return  # "Home" on the home page: nothing to do, as expected
    if await _names_this_page(page, control.get("label") or ""):
        return  # the menu item of the page already open: nothing to do, as expected
    if not control.get("frame"):
        try:
            if await page.evaluate(js.CURRENT_ITEM, f'[data-leanqa-act="{control["id"]}"]'):
                return  # styled as the current item of its menu
        except Exception:
            pass
    if not control.get("frame"):
        try:
            if not await page.evaluate(js.REALLY_CLICKABLE, f'[data-leanqa-act="{control["id"]}"]'):
                return  # it had faded out or lets clicks through (a back-to-top button at the top of the page)
        except Exception:
            return
    toggle = await _selected_toggle(page, ctx, control)
    if toggle is True:
        return  # the selected half of a toggle that works: clicking it again is expected to do nothing
    await ctx.add_issue(
        "interaction", "low", f"{describe(control)} does nothing when clicked",
        f"On {_path(base)}, clicking {describe(control)} changed nothing on the page, sent no request and opened "
        "nothing. If it should do something, its click handler is missing or failing; if it is not meant to be "
        "used, it should not look like a control.",
        page=page, highlight=None if control.get("frame") else f'[data-leanqa-act="{control["id"]}"]',
        details={"control": control.get("label"), "role": control["role"]},
        fingerprint=f"interaction|inert|{key_of(control, base)}",
    )


# --- dialogs a click opened --------------------------------------------------------------------------------------
async def explore_dialog(page: Page, ctx: RunContext, monitor: PageMonitor, overlay: dict[str, Any],
                         opener_control: dict[str, Any], base: str, *, opener: list[dict[str, Any]],
                         native: list[str]) -> None:
    _count(ctx, "dialogs")
    selector = overlay.get("selector") or ""
    fp = overlays.fingerprint(overlay)
    where = f"|dialog:{fp}"
    # This dialog was asked for: the page-load dialog handling must not report or close it as uninvited.
    ctx.overlays.setdefault(fp, {"kind": "info", "purpose": f"opened by {describe(opener_control)}",
                                 "dismiss": overlays.dismiss_button(overlay, "info"), "seen": 1, "source": "click"})
    ctx.log(f"{describe(opener_control)} opened a dialog: «{overlays._quote(overlay, 100)}»")
    marker = (url_key(base), "*", f"a11y{where}")
    info: dict[str, Any] | None = None
    try:
        info = await page.evaluate(js.DIALOG_CHECK, selector)
    except Exception:
        pass
    if marker not in ctx.audited:
        ctx.audited.add(marker)
        await _dialog_a11y(page, ctx, overlay, info, fp, base)
        try:
            from .checks.page import audit_a11y

            await audit_a11y(page, ctx, scope=(info or {}).get("selector") or selector, where=where)
        except Exception:
            pass
        await ctx.screenshot(page, "dialog", selector or None)

    # Controls inside the dialog that move it along without committing anything: tabs, steps, "more".
    inner_budget = DIALOG_BUDGET
    root = (info or {}).get("selector") or selector
    inner = [c for c in await discover(page, root) if not c.get("danger") and not c.get("submit")
             and (c["role"] in ("tab", "switch", "option") or c.get("expanded") is not None
                  or INNER_STEP.search(c.get("label") or ""))]
    for control in inner[:inner_budget]:
        key = f"{key_of(control, base)}{where}"
        if key in ctx.acted:
            continue
        ctx.acted.add(key)
        await try_control(page, ctx, monitor, control, base, push=None, native=native,
                          opener=[*opener, control], inside=root)
        if url_key(page.url) != url_key(base) or not await _still_open(page, overlay):
            break

    # A main button that waits for something (read to the end, tick every item...): satisfy it and go through.
    completed, stuck = False, False
    if await _still_open(page, overlay) and url_key(page.url) == url_key(base):
        completed, stuck = await _complete_box(page, ctx, monitor, root, overlay, opener_control, base)

    # Closing it: Escape first, as a keyboard user would; then its own close button.
    if not completed and await _still_open(page, overlay):
        escaped = await overlays._press_escape(page, overlay)
        closed = escaped or await overlays._close(page, overlay, overlays.dismiss_button(overlay, "info"))
        if not escaped and closed and (info or {}).get("role"):
            await ctx.add_issue(
                "a11y", "low", "A dialog does not close with Escape",
                f"«{overlays._quote(overlay)}», opened by {describe(opener_control)} on {_path(base)}, stays open "
                "when Escape is pressed. Keyboard users expect Escape to close a dialog.",
                page=page, fingerprint=f"a11y|dialog-escape|{urlsplit(base).netloc}|{fp}",
            )
        if not closed and stuck:
            await back_to(page, ctx, base)  # its button never enabled (reported): start the page afresh
        elif not closed:
            await ctx.add_issue(
                "interaction", "medium", "A dialog cannot be closed",
                f"«{overlays._quote(overlay)}», opened by {describe(opener_control)} on {_path(base)}, closes neither "
                "with Escape, nor with a close button, nor with a click outside it. People who opened it by mistake "
                "are stuck.", page=page, highlight=selector or None,
                fingerprint=f"interaction|dialog-stuck|{urlsplit(base).netloc}|{fp}",
            )
        elif not opener_control.get("frame"):
            try:
                back = await page.evaluate(js.FOCUS_IS, f'[data-leanqa-act="{opener_control["id"]}"]')
            except Exception:
                back = True
            if not back and (info or {}).get("role"):
                await ctx.add_issue(
                    "a11y", "low", "Focus is lost after a dialog closes",
                    f"After «{overlays._quote(overlay, 80)}» closed, keyboard focus did not return to "
                    f"{describe(opener_control)}, which opened it. Keyboard and screen-reader users lose their place.",
                    page=page, fingerprint=f"a11y|dialog-focus|{urlsplit(base).netloc}|{fp}",
                )
        if not closed and await _still_open(page, overlay):
            await back_to(page, ctx, base)  # never leave a dialog over the page for the next click

    # A form inside it is tested last: the form tests reload the page and open the dialog again themselves.
    if overlay.get("inputs"):
        from .checks import forms

        tested = await forms.test_dialog_forms(page, ctx, monitor, base, opener)
        if tested:
            _count(ctx, "forms", tested)
    if url_key(page.url) != url_key(base):
        await back_to(page, ctx, base)


async def _dialog_a11y(page: Page, ctx: RunContext, overlay: dict[str, Any], info: dict[str, Any] | None,
                       fp: str, base: str) -> None:
    if info is None:
        return
    site = urlsplit(base).netloc
    quote = overlays._quote(overlay, 80)
    layout = await _navigation_drawer(page, overlay.get("selector") or "")
    if not info.get("role"):
        if layout:
            ctx.log(f"the overlay «{quote[:40]}» is the site's navigation drawer: reported as shared layout")
        await ctx.add_issue(
            "a11y", "low", "A dialog is not marked as a dialog" + (" (shared navigation drawer)" if layout else ""),
            (f"The site's navigation opened as a drawer over {_path(base)} (a layout every page shares, not this "
             "page's content)" if layout else f"«{quote}» on {_path(base)}")
            + " covers the page but has no role=dialog or aria-modal, so screen readers do not announce it and let "
            "users wander behind it.",
            page=page, highlight=overlay.get("selector") or None,
            details={"layout": "navigation"} if layout else None,
            fingerprint=f"a11y|dialog-role|{site}|" + ("layout|navigation" if layout else fp),
        )
    elif not info.get("name"):
        await ctx.add_issue(
            "a11y", "low", "A dialog has no accessible name",
            f"«{quote}» on {_path(base)} has neither aria-label nor aria-labelledby, so screen readers announce "
            "just “dialog”.", page=page, highlight=info.get("selector") or None,
            fingerprint=f"a11y|dialog-name|{site}|{fp}",
        )
    if info.get("role") and not info.get("focusInside"):
        await ctx.add_issue(
            "a11y", "low", "Focus stays behind an open dialog",
            f"When «{quote}» opened on {_path(base)}, keyboard focus stayed on the page behind it. Move focus into "
            "the dialog when it opens.", page=page, fingerprint=f"a11y|dialog-focus-in|{site}|{fp}",
        )
    if not info.get("closer") and not overlay.get("inputs"):
        ctx.log(f"the dialog «{quote}» has no visible close button")


async def open_by(page: Page, ctx: RunContext, url: str, opener: list[dict[str, Any]]) -> bool:
    """Open ``url`` and click the same controls again, to get back into a dialog. ``True`` when that worked."""
    await back_to(page, ctx, url)
    for control in opener:
        found = await find(page, control)
        if found is None:
            return False
        try:
            await locate(page, found).click(timeout=3000, no_wait_after=True)
        except Exception:
            return False
        await _settle(page)
    return True


# --- boxes whose main button waits ----------------------------------------------------------------------------------
async def _complete_box(page: Page, ctx: RunContext, monitor: PageMonitor, root: str | None, overlay: dict[str, Any],
                        opener_control: dict[str, Any], base: str) -> tuple[bool, bool]:
    """Satisfy a dialog's disabled main button and press it. ``(completed, stuck)``: completed when the dialog went
    away through its own button; stuck when the button never became usable (reported)."""
    from .checks import forms

    where = f"«{overlays._quote(overlay, 60)}» (opened by {describe(opener_control)} on {_path(base)})"
    for _step in range(GATE_STEPS):
        found = await unlock.gates(page, root)
        if not found:
            # Nothing waits. While a page is being completed (its own button waits for every item), the box's
            # usable main button is what finishes the item.
            # Outside that, only a box without fields (an info or "ready?" step): a box with fields is the form
            # tests' to submit.
            if not root or not (ctx.completing or not overlay.get("inputs")):
                return False, False
            try:
                primary = await page.evaluate(js.PRIMARY, root)
            except Exception:
                primary = None
            if not primary:
                return False, False
            found = [primary]
        gate = found[0]
        if unlock.DANGER.search(gate.get("label") or "") and not ctx.project_settings.get("allow_destructive"):
            ctx.log(f"«{gate['label']}» in {where} looks destructive or sends a code; left alone")
            return False, False
        if overlay.get("inputs") and not await forms.forms_allowed(ctx):
            # Filling the box's fields can submit them (Enter in a field): not without consent.
            ctx.say_once("forms-declined", f"«{gate['label']}» waits for fields in {where}; left alone, because "
                         "submitting data was not allowed (said once; the coverage lists each page)")
            ctx.cover(base, "forms", "skipped", f"a form in the dialog opened by {describe(opener_control)} was left "
                      "alone: submitting test data was not allowed")
            return False, False
        outcome = await unlock.satisfy(page, ctx, gate, root)
        if not outcome.ok:
            await unlock.report_stuck(page, ctx, outcome, where, base)
            _count(ctx, "gates_stuck")
            return False, True
        _count(ctx, "gates_opened")
        if not await forms.forms_allowed(ctx):
            ctx.say_once("forms-declined", f"«{gate['label']}» is usable now; not pressed, because submitting data "
                         "was not allowed (said once; the coverage lists each page)")
            return False, False
        if overlays.NEVER_CLICK.search(gate.get("label") or "") or unlock.DANGER.search(gate.get("label") or ""):
            ctx.log(f"«{gate['label']}» is usable now; not pressed, because it looks destructive")
            return False, False
        mark = monitor.mark()
        try:
            await human.click(page, page.locator(gate["selector"]).first, ctx, timeout=3000, no_wait_after=True)
        except Exception as exc:
            ctx.log(f"«{gate['label']}» could not be pressed: {str(exc).splitlines()[0][:160]}", "warning")
            return False, False
        await _settle(page)
        seen = monitor.since(mark)
        if seen["server_errors"]:
            ctx.log(f"pressing «{gate['label']}» got a server error", "warning")
        if url_key(page.url) != url_key(base) or not await _still_open(page, overlay):
            ctx.log(f"{where} was completed with «{gate['label']}»")
            if url_key(page.url) != url_key(base) and ctx.same_origin(page.url):
                ctx.found_pages.append(page.url)  # the crawler queues it
            return True, False
        # Still open: a next step of the same box, or a final "done" screen; go round again.
    return False, False


async def _page_gate(page: Page, ctx: RunContext, monitor: PageMonitor, base: str, *,
                     push: Callable[[str], None] | None, native: list[str]) -> int:
    """The page's main button waits until its items are done (every mission of a step, every lesson): open the
    items not tried yet (their dialogs are completed by explore_dialog), then press the button."""
    from .checks import forms

    found = await unlock.gates(page)
    if not found or found[0]["wide"] < 0.4:
        return 0
    label = found[0]["label"]
    marker = f"gate|{url_pattern(base)}|{label}"
    if marker in ctx.acted:
        return 0
    ctx.acted.add(marker)
    if unlock.DANGER.search(label) and not ctx.project_settings.get("allow_destructive"):
        ctx.log(f"«{label}» on {_path(base)} is disabled; not completing the page, because the button looks "
                "destructive or sends a code")
        return 0
    clicked, tried = 0, []
    failed: list[dict[str, Any]] = []
    gate = await _gate_by_label(page, label)
    why = await unlock.reason(page, gate) if gate is not None else {}
    if why.get("reason"):
        # Disabled on purpose, and the page says why (the current plan, a tooltip, a hint): not a defect, and no
        # reason to click through the whole page.
        ctx.log(f"«{label}» on {_path(base)} is disabled; the page explains it ({why['reason'][:100]}), not tested")
        return 0
    # Fields first (a nickname, a choice of goal): typed and chosen on the page itself, never navigation.
    changed = False
    if gate is not None and await forms.forms_allowed(ctx):
        filled = await unlock.satisfy(page, ctx, gate, kinds=FIELD_KINDS)
        tried += filled.tried
        changed = bool(filled.tried)
        if filled.ok:
            _count(ctx, "gates_opened")
    gate = await _gate_by_label(page, label)
    if gate is not None and why.get("save") and not await unlock.is_open(page, gate):
        # "Save changes" waits until something is changed: that is all it waits for. Report it only when it stays
        # disabled after the form was changed; clicking every other control of the page would prove nothing.
        if changed:
            await unlock.report_stuck(page, ctx, unlock.Unlock(ok=False, gate=gate, tried=tried), _path(base), base)
        else:
            ctx.log(f"«{label}» on {_path(base)} is disabled until the form is changed; LeanQA did not change it "
                    "(form submission not allowed, or no field could be changed), so it is not reported")
        return 0
    if gate is not None and not await unlock.is_open(page, gate):
        ctx.log(f"«{label}» on {_path(base)} is disabled; doing every item on the page to enable it")
    ctx.completing = True
    try:
        if gate is not None and not await unlock.is_open(page, gate):
            clicked = await _do_items(page, ctx, monitor, base, label, push, native, tried, failed)
        for control in failed[:4]:  # a click that timed out (covered by a toast, still animating): once more
            await back_to(page, ctx, base)
            again = await find(page, control)
            if again is None:
                continue
            await ctx.pause(1)
            result = await try_control(page, ctx, monitor, again, base, push=push, native=native, opener=[again])
            tried.append(f"opened {describe(again)} again: {RESULTS.get(result, result)}")
            clicked += result != "failed"
            if url_key(page.url) != url_key(base):
                await back_to(page, ctx, base)
    finally:
        ctx.completing = False
    gate = await _gate_by_label(page, label)
    if gate is None:
        return clicked
    if not await unlock.is_open(page, gate):
        await unlock.report_stuck(page, ctx, unlock.Unlock(ok=False, gate=gate, tried=tried), _path(base), base)
        return clicked
    if overlays.NEVER_CLICK.search(label) or unlock.DANGER.search(label) or not await forms.forms_allowed(ctx):
        ctx.log(f"«{label}» on {_path(base)} is usable now (not pressed)")
        return clicked
    ctx.log(f"«{label}» on {_path(base)} is usable now; pressing it")
    # Pressed like any control, so what it opens is followed: another page joins the queue; a dialog (a
    # "ready to start?" step) is explored and its own main button pressed too.
    control = next((c for c in await discover(page) if (c.get("label") or "").startswith(label[:30])), None)
    if control is not None:
        ctx.completing = True
        try:
            result = await try_control(page, ctx, monitor, control, base, push=push, native=native, opener=[control])
        finally:
            ctx.completing = False
        ctx.log(f"pressing «{label}» {RESULTS.get(result, result)}")
        if url_key(page.url) != url_key(base):
            await back_to(page, ctx, base)
        return clicked + 1
    url_before = page.url
    try:
        await human.click(page, page.locator(gate["selector"]).first, ctx, timeout=3000, no_wait_after=True)
    except Exception:
        return clicked
    await _settle(page)
    if url_key(page.url) != url_key(url_before) and push is not None and ctx.same_origin(page.url):
        push(page.url)
        await back_to(page, ctx, base)
    return clicked + 1


async def _do_items(page: Page, ctx: RunContext, monitor: PageMonitor, base: str, label: str,
                    push: Callable[[str], None] | None, native: list[str], tried: list[str],
                    failed: list[dict[str, Any]]) -> int:
    clicked = 0
    for _ in range(GATE_BUDGET):
        await ctx.checkpoint()
        gate = await _gate_by_label(page, label)
        if gate is None or await unlock.is_open(page, gate):
            break
        items = [c for c in await discover(page) if c["region"] == "main" and not c.get("danger")
                 and not c.get("submit") and f"{key_of(c, base)}|gate" not in ctx.acted]
        if not items:
            break
        control = items[0]
        ctx.acted.add(f"{key_of(control, base)}|gate")
        ctx.acted.add(key_of(control, base))
        await ctx.pause(0.5)
        result = await try_control(page, ctx, monitor, control, base, push=push, native=native, opener=[control])
        tried.append(f"opened {describe(control)}: {RESULTS.get(result, result)}")
        clicked += result != "failed"
        await monitor.flush()
        if result == "failed":
            failed.append(control)
        if url_key(page.url) != url_key(base):
            await back_to(page, ctx, base)
    return clicked


async def _gate_by_label(page: Page, label: str) -> dict[str, Any] | None:
    """The page's main button again (after a reload it is a new element); also when it is usable now."""
    for gate in await unlock.gates(page):
        if gate["label"] == label:
            return gate
    try:
        selector = await page.evaluate(
            r"""(label) => {
              for (const old of document.querySelectorAll('[data-leanqa-gate]')) old.removeAttribute('data-leanqa-gate');
              const b = Array.from(document.querySelectorAll('button, [role=button]')).find((x) =>
                window.__leanqa.visible(x) && (x.innerText || '').trim().replace(/\s+/g, ' ').startsWith(label.slice(0, 30)));
              if (!b) return null;
              b.setAttribute('data-leanqa-gate', 'found');
              return '[data-leanqa-gate="found"]';
            }""", label)
    except Exception:
        return None
    return {"selector": selector, "label": label, "wide": 1} if selector else None


# --- helpers -----------------------------------------------------------------------------------------------------
async def back_to(page: Page, ctx: RunContext, url: str) -> None:
    began = time.monotonic()
    try:
        await page.goto(url, wait_until="domcontentloaded")
    except Exception:
        return
    await _settle(page, quiet_ms=1500)
    ctx.phase_times["reopen"] = ctx.phase_times.get("reopen", 0.0) + time.monotonic() - began
    if ctx.same_origin(page.url):
        await overlays.handle(page, ctx)


async def _settle(page: Page, quiet_ms: int = 1200, ctx: RunContext | None = None) -> None:
    """Wait until the page is quiet after a click: as soon as the DOM stops changing and the network is idle, not
    a fixed time. Apps that poll (WordPress' heartbeat, chat widgets) never become idle, so every wait is capped."""
    began = time.monotonic()
    await page.wait_for_timeout(SETTLE_MS)
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=3000)
    except Exception:
        pass
    try:
        await page.evaluate(js.DOM_QUIET, {"quiet": 250, "max": min(quiet_ms, 1500)})
    except Exception:
        pass
    try:
        await page.wait_for_load_state("networkidle", timeout=min(quiet_ms, NETWORK_QUIET_MS))
    except Exception:
        pass
    if ctx is not None:
        ctx.phase_times["settle"] = ctx.phase_times.get("settle", 0.0) + time.monotonic() - began


async def _still_open(page: Page, overlay: dict[str, Any]) -> bool:
    key = overlays.fingerprint(overlay)
    return any(overlays.fingerprint(o) == key for o in await overlays.probe(page))


async def _dismiss(dialog: Dialog) -> None:
    try:
        await dialog.dismiss()
    except Exception:
        pass


async def _navigation_drawer(page: Page, selector: str) -> bool:
    """Is the overlay the site's navigation (a sidebar opened as a drawer): a nav, or mostly links inside one?"""
    if not selector:
        return False
    try:
        return bool(await page.evaluate("""(sel) => {
          const el = document.querySelector(sel);
          if (!el) return false;
          if (el.matches('nav, [role=navigation]') || el.closest('nav, [role=navigation]')) return true;
          const nav = el.querySelector('nav, [role=navigation]');
          const all = (el.innerText || '').trim().length;
          if (nav && (nav.innerText || '').length >= all * 0.6) return true;
          // a list of the site's links, or a box named as a sidebar, drawer or menu
          const links = [...el.querySelectorAll('a[href]')];
          const linked = links.reduce((n, a) => n + (a.innerText || '').trim().length, 0);
          const named = /sidebar|drawer|side-?nav|off-?canvas|main-?menu/i.test((el.className || '') + ' ' + el.id);
          return links.length >= 4 && (linked >= all * 0.6 || named) && !el.querySelector('input, textarea, select');
        }""", selector))
    except Exception:
        return False


def within(ctx: RunContext, url: str) -> bool:
    """Inside the area a crawl step was told to stay under (``stay_under``)? Always, when it was not told."""
    prefix = ctx.stay_under
    if not prefix or not url or not url.startswith("http"):
        return True
    from ..projectfile import url_matches

    return ctx.same_origin(url) and url_matches(prefix, url)


def _page_budget(ctx: RunContext) -> float:
    try:
        return float(ctx.project_settings.get("click_page_budget_s") or PAGE_TIME_S)
    except (TypeError, ValueError):
        return PAGE_TIME_S


def _run_budget(ctx: RunContext) -> int:
    try:
        return int(ctx.project_settings.get("max_clicks") or RUN_BUDGET)
    except (TypeError, ValueError):
        return RUN_BUDGET


def _sends_nothing(ctx: RunContext) -> bool:
    """Forms are not to be filled in this run: the permission was declined, or the goal is read-only."""
    from .checks import forms

    return ctx.forms_allowed is False or (ctx.forms_allowed is None and forms.read_only_goal(ctx))


def _data_writes(ctx: RunContext) -> int:
    """Requests so far that may have changed the app's data (signing in and analytics beacons left out)."""
    return sum(1 for w in ctx.writes if not w.get("signin") and not w.get("beacon"))


def _count(ctx: RunContext, what: str, n: int = 1) -> None:
    ctx.actions[what] = ctx.actions.get(what, 0) + n


def _record(ctx: RunContext, base: str, control: dict[str, Any], result: str, note: str = "") -> None:
    ctx.event({"type": "action", "url": base, "control": control.get("label") or "", "role": control["role"],
               "result": result, "note": note})
    ctx.log(f"clicked {describe(control)} on {_path(base)}: {RESULTS.get(result, result)}"
            + (f" ({note})" if note else ""))
    entry = ctx.sitemap.get(url_key(base))
    if entry is not None:
        actions = entry.setdefault("actions", [])
        if len(actions) < 40:
            actions.append({"control": control.get("label") or "", "role": control["role"], "result": result})


def _path(url: str) -> str:
    return urlsplit(url).path or "/"
