"""Turn a semantic :class:`Target` into a Playwright locator, healing it locally when the page changed.

Order of attempts (cheapest first):
1. the target as written;
2. a heal remembered from an earlier run;
3. fuzzy matching against the visible interactive elements (no AI);
4. one small text-model call, only if AI is enabled and step 3 was not confident.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from playwright.async_api import Frame, Locator, Page
from rapidfuzz import fuzz

from ..scenarios.model import Target
from . import js
from .context import RunContext

HEAL_SCORE = 84.0
HEAL_MARGIN = 4.0
FIELDS = ("text", "aria", "label", "placeholder", "name", "dom_id", "testid", "title", "alt")


class TargetNotFound(Exception):
    pass


class StepNotShown(TargetNotFound):
    """The target is on a wizard step or panel that is not open yet: the scenario is a step too early."""


@dataclass
class Resolved:
    locator: Locator
    healed: str = ""  # human description of the heal, empty when found as written
    frame: str = ""  # the iframe it was found in, when not in the page itself


# Attributes test ids are written in by the common test tools (Testing Library, Cypress, Selenium/QA conventions).
TESTID_ATTRIBUTES = ("data-testid", "data-test", "data-cy", "data-qa", "data-test-id")


def testid_attributes(preferred: str = "") -> list[str]:
    """The attributes a ``testid`` target is looked up in, the project's own (testid_attribute) first."""
    first = (preferred or "").strip()
    return list(dict.fromkeys([first, *TESTID_ATTRIBUTES] if first else TESTID_ATTRIBUTES))


# What a click on a text means first: a control with that name, before any text that merely contains the words.
CLICKED_ROLES = ("button", "link", "tab", "menuitem")


def build_locators(page: Page | Frame, target: Target, testid_attr: str = "", acting: bool = False) -> list[Locator]:
    """All ways the target could be found, most reliable first. A test id is looked up in ``testid_attr`` (the
    project's testid_attribute) first, then in data-testid, data-test, data-cy, data-qa and data-test-id.
    ``acting``: the target is about to be clicked, so a text names a control first ("Sign in" is the button, not
    the heading "Sign in to your account"), then the exact text, then any text that contains it."""
    out: list[Locator] = []
    if target.testid:
        for attr in testid_attributes(testid_attr):
            out.append(page.locator(f"[{attr}={json.dumps(target.testid)}]"))
    if target.role:
        if target.name:
            out.append(page.get_by_role(target.role, name=target.name, exact=target.exact))  # type: ignore[arg-type]
        else:
            out.append(page.get_by_role(target.role))  # type: ignore[arg-type]
    elif target.name:
        out.append(page.get_by_label(target.name, exact=target.exact))
        out.append(page.get_by_text(target.name, exact=target.exact))
    if target.label:
        out.append(page.get_by_label(target.label, exact=target.exact))
    if target.placeholder:
        out.append(page.get_by_placeholder(target.placeholder, exact=target.exact))
    if target.text:
        if acting and not target.exact:
            for role in CLICKED_ROLES:
                out.append(page.get_by_role(role, name=target.text, exact=True))  # type: ignore[arg-type]
            out.append(page.get_by_text(target.text, exact=True))
        out.append(page.get_by_text(target.text, exact=target.exact))
    if target.alt:
        out.append(page.get_by_alt_text(target.alt, exact=target.exact))
    if target.title:
        out.append(page.get_by_title(target.title, exact=target.exact))
    if target.css:
        out.append(page.locator(target.css))
    if target.xpath:
        out.append(page.locator(f"xpath={target.xpath}"))
    return out


INERT_JS = """e => {
  const r = e.closest('[inert]');
  if (!r) return '';
  const cls = typeof r.className === 'string' ? r.className.trim().split(/\\s+/).filter(Boolean).slice(0, 2).join('.') : '';
  return '<' + r.tagName.toLowerCase() + (r.id ? ' id=' + r.id : '') + (cls ? ' class=' + cls : '') + ' inert>';
}"""


async def _inert(candidate: Locator) -> str:
    """The inert region the element is in ("<aside id=sidebar inert>"), or "": the browser lets nobody click,
    focus or type into an inert region, though the element may still have a box."""
    try:
        return str(await candidate.evaluate(INERT_JS, timeout=1000) or "")
    except Exception:
        return ""


async def _inert_region(locators: list[Locator]) -> str:
    """When the target exists only inside an inert region: that region."""
    for locator in locators:
        try:
            count = await locator.count()
        except Exception:
            continue
        for index in range(min(count, 8)):
            region = await _inert(locator.nth(index))
            if region:
                return region
    return ""


# What a step can act on: fill types into a text field, select picks in a list, check ticks a box. A label lookup
# that matches anything else (a link whose name mentions "email") is not the field the scenario means.
KINDS = {"fill": "field", "select": "choice", "check": "toggle", "uncheck": "toggle"}
KIND_NAMES = {"field": "field", "choice": "select list", "toggle": "checkbox or radio button"}
KIND_JS = """(el, kind) => {
  const ok = (e) => {
    const tag = e.tagName.toLowerCase(), role = (e.getAttribute('role') || '').toLowerCase();
    const type = (e.getAttribute('type') || 'text').toLowerCase();
    if (tag === 'label' && e.control) return ok(e.control);
    if (kind === 'field') {
      if (e.isContentEditable || tag === 'textarea') return true;
      if (tag === 'input') return !['checkbox', 'radio', 'submit', 'button', 'reset', 'image', 'hidden', 'file',
                                    'range', 'color'].includes(type);
      return ['textbox', 'searchbox', 'combobox', 'spinbutton'].includes(role);
    }
    if (kind === 'choice') return tag === 'select' || role === 'listbox' || role === 'combobox';
    if (kind === 'toggle') return (tag === 'input' && (type === 'checkbox' || type === 'radio'))
      || ['checkbox', 'radio', 'switch', 'menuitemcheckbox', 'menuitemradio'].includes(role);
    return true;
  };
  return ok(el);
}"""


async def kind_ok(candidate: Locator, kind: str) -> bool:
    """Whether the element is the kind of control the step acts on (always true without a kind)."""
    if not kind:
        return True
    try:
        return bool(await candidate.evaluate(KIND_JS, kind, timeout=1000))
    except Exception:
        return True  # cannot tell: the step itself says what went wrong


NEAREST_JS = """(els, path) => {
  const last = path && document.querySelector(path);
  if (!last) return -1;
  const depth = (el) => { let n = 0; for (let x = el; x; x = x.parentElement) n++; return n; };
  let best = -1, bestDepth = -1;
  els.forEach((el, i) => {
    let a = el; while (a && !a.contains(last)) a = a.parentElement;  // the nearest common ancestor
    const d = a ? depth(a) : 0;
    if (d > bestDepth) { best = i; bestDepth = d; }
  });
  return best;
}"""


async def _nearest_of(locator: Locator, visible: list[int], near: str) -> int | None:
    """Of several visible same-named controls, the one nearest the element the previous step acted on (the
    "Add to cart" in the chat box just answered, not the product's own button). None: no way to tell."""
    try:
        index = await locator.evaluate_all(f"(els, path) => ({NEAREST_JS})(els.filter((e, i) => "
                                           f"{visible!r}.includes(i)), path)", near)
    except Exception:
        return None
    return visible[index] if isinstance(index, int) and 0 <= index < len(visible) else None


async def _first_match(locators: list[Locator], nth: int | None, want_visible: bool,
                       skip_inert: bool = False, kind: str = "", ctx: RunContext | None = None) -> Locator | None:
    for locator in locators:
        try:
            count = await locator.count()
        except Exception:
            continue
        if not count:
            continue
        if nth is not None:
            found = locator.nth(nth) if nth < count else None
            return found if found is not None and await kind_ok(found, kind) else None
        if not want_visible:
            if await kind_ok(locator.first, kind):
                return locator.first
            continue
        visible: list[int] = []
        for index in range(min(count, 8)):  # prefer the first visible match
            candidate = locator.nth(index)
            try:
                if (await candidate.is_visible() and not (skip_inert and await _inert(candidate))
                        and await kind_ok(candidate, kind)):
                    visible.append(index)
                    if not (skip_inert and ctx is not None and ctx.last_acted):
                        break  # a check, or nothing acted on yet: the first visible one, as before
            except Exception:
                continue
        if len(visible) > 1 and ctx is not None:
            chosen = await _nearest_of(locator, visible, ctx.last_acted)
            if chosen is not None and chosen != visible[0]:
                ctx.log(f"{len(visible)} visible matches; took number {chosen} (0 is the first), the one nearest "
                        "the last element acted on; nth: N or a testid picks another")
                ctx.pick_note = (f"{len(visible)} matches: took the one nearest the last step's element "
                                 f"(nth: {chosen}); nth or a testid picks another")
                return locator.nth(chosen)
        if visible:
            return locator.nth(visible[0])
        if not skip_inert:  # a check: a host of no size whose widget is drawn is there for a person
            for index in range(min(count, 8)):
                candidate = locator.nth(index)
                try:
                    if await candidate.evaluate(js.DRAWN_HOST, timeout=1000):
                        return candidate
                except Exception:
                    continue
    return None


async def _hidden_reason(locators: list[Locator]) -> str:
    """Why the first element that matches is not drawn ("has no size (0x0)", "display: none on ..."); "" when
    nothing matches or it cannot be told."""
    for locator in locators:
        try:
            if await locator.count():
                return str(await locator.first.evaluate(js.HIDDEN_BY, timeout=1000) or "")
        except Exception:
            continue
    return ""


async def _hidden_step(locators: list[Locator]) -> dict | None:
    """The step a hidden target is on and the control that shows it (js.STEP_OF); None when not on one."""
    for locator in locators:
        try:
            if await locator.count():
                found = await locator.first.evaluate(js.STEP_OF, timeout=1000)
                return found if isinstance(found, dict) else None
        except Exception:
            continue
    return None


def _step_message(target: Target, hidden: str, step: dict) -> str:
    title = f" “{step['name']}”" if step.get("name") else ""
    reveal = step.get("reveal") or {}
    example = (f" Open that step first, for example: - click: {{role: {reveal.get('role') or 'button'}, name: "
               f"\"{reveal['name']}\"}}" if reveal.get("name") else
               " Open that step first (a step before this one that shows it)")
    return (f"could not find element: {target.describe()} as a visible element; it is in the page, but on a step "
            f"that is not shown yet ({step.get('step')}{title}, {step.get('size') or hidden}).{example}")


FIELD_MARK = "data-leanqa-field"


async def resolve(page: Page, target: Target, ctx: RunContext, *, timeout_ms: int | None = None,
                  want_visible: bool = True, heal: bool = True, acting: bool = False, kind: str = "") -> Resolved:
    found = await _resolve(page, target, ctx, timeout_ms=timeout_ms, want_visible=want_visible, heal=heal,
                           acting=acting, kind=kind)
    if (acting or kind == "field") and not found.frame:
        try:  # where this step acts: the next step's same-named controls are told apart by nearness to it
            ctx.last_acted = str(await found.locator.evaluate(
                "e => window.__leanqa && window.__leanqa.path ? window.__leanqa.path(e) : ''", timeout=1000) or "")
        except Exception:
            pass
    if kind == "field" and not found.frame and not found.healed.startswith("the same field"):
        # Marked, so the same field is found again in this run when the app changes its placeholder or label
        # (a chat box that says "Type your message…", then "Search…").
        try:
            path = await found.locator.evaluate(
                f"(e, v) => {{ e.setAttribute('{FIELD_MARK}', v); "
                "return window.__leanqa && window.__leanqa.path ? window.__leanqa.path(e) : ''; }",
                _field_key(target), timeout=1000)
            if path:  # the mark goes with a reload; where the field was is kept for the rest of the run
                ctx.field_paths[_field_key(target)] = str(path)
        except Exception:
            pass
    return found


def _field_key(target: Target) -> str:
    import hashlib

    return hashlib.sha1(target.key().encode()).hexdigest()[:12]


async def _same_field(page: Page, target: Target, ctx: RunContext) -> Resolved | None:
    """The field this target found earlier in the run, still on the page and editable, though its placeholder or
    label changed. Only that very element: never a guess at another field."""
    locator = page.locator(f"[{FIELD_MARK}='{_field_key(target)}']")
    try:
        if not await locator.count() and ctx.field_paths.get(_field_key(target)):
            # Opened again (a new scenario, a reload): the field where this target found it earlier in the run.
            locator = page.locator(ctx.field_paths[_field_key(target)])
            if await locator.count() != 1 or not await locator.first.evaluate(
                    "e => e.matches('input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, "
                    "[contenteditable=true], [contenteditable=\"\"]')"):
                return None
            ctx.log(f"{target.describe()}: looking where its field was earlier in this run "
                    f"({ctx.field_paths[_field_key(target)][:80]})")
        if not await locator.count() or not await locator.first.is_visible() or not await locator.first.is_editable():
            return None
        now = await locator.first.evaluate("e => e.getAttribute('placeholder') || e.getAttribute('aria-label') || "
                                           "(e.labels && e.labels[0] ? e.labels[0].innerText : '') || ''")
    except Exception:
        return None
    what = f"its placeholder or label is now “{now.strip()[:60]}”" if now.strip() else "it no longer has that name"
    ctx.log(f"{target.describe()}: the same field as earlier in this run, though {what}")
    return Resolved(locator.first, healed=f"the same field as earlier in this run; {what}")


async def _resolve(page: Page, target: Target, ctx: RunContext, *, timeout_ms: int | None = None,
                   want_visible: bool = True, heal: bool = True, acting: bool = False, kind: str = "") -> Resolved:
    timeout_ms = timeout_ms if timeout_ms is not None else ctx.settings.step_timeout_ms
    deadline = time.monotonic() + timeout_ms / 1000
    testid_attr = testid_attribute(ctx)
    locators = build_locators(page, target, testid_attr, acting)
    # An action cannot reach into an inert region (a collapsed sidebar, the page behind a dialog); a check still
    # sees what is drawn there.
    live = heal and want_visible

    # A check must find what it names: neither a new similarity match nor an earlier one stands in for it.
    remembered = heal and ctx.db.one(
        "SELECT healed FROM heals WHERE project_id = ? AND target_key = ?", [ctx.project["id"], target.key()]
    )
    remembered_locators: list[Locator] = []
    if remembered:
        try:
            remembered_locators = build_locators(page, Target(**json.loads(remembered["healed"])), testid_attr)
        except Exception:
            remembered_locators = []
    wrong_kind = False  # the remembered heal found something the step cannot act on (a link for a fill)

    strict = heal  # an action must know which element it acts on; a check is satisfied by any match
    while True:
        # A role lookup while a modal dialog is open means the dialog's control, not a same-named one behind it;
        # several matches in the dialog are an error, not a guess. Not in the dialog: looked up on the page as
        # before, and a click on it is then blocked by the dialog (closed when allowed, else "covered by").
        modal = await open_modal(page) if target.role and not target.frame and want_visible else None
        found = await _in_modal(modal, target, testid_attr, strict, acting) if modal is not None else None
        if found is not None and await kind_ok(found, kind):
            return Resolved(found)
        if target.frame:  # only in the frames named
            for frame in _frames(page, target.frame):
                found = await _first_match(build_locators(frame, target, testid_attr, acting), target.nth,
                                           want_visible, live, kind)
                if found is not None:
                    return Resolved(found, frame=frame.url or frame.name)
        else:
            found = await _on_page(page, target) if strict and modal is None and want_visible else None
            if found is not None and not await kind_ok(found, kind):
                found = None
            if found is None:
                found = await _first_match(locators, target.nth, want_visible, live, kind, ctx if acting else None)
            if found is not None:
                return Resolved(found)
            # Not in the page itself: fields of a payment form or an embedded widget live in iframes.
            for frame in page.frames[1:]:
                found = await _first_match(build_locators(frame, target, testid_attr, acting), target.nth,
                                           want_visible, live, kind)
                if found is not None:
                    return Resolved(found, frame=frame.url or frame.name)
        if remembered_locators and modal is None and not wrong_kind:
            found = await _first_match(remembered_locators, None, want_visible, live)
            if found is not None and not await kind_ok(found, kind):
                wrong_kind = True
                ctx.db.execute("DELETE FROM heals WHERE project_id = ? AND target_key = ?",
                               [ctx.project["id"], target.key()])
                ctx.log(f"forgot an earlier heal of {target.describe()}: it now finds something that is not a "
                        f"{KIND_NAMES[kind]}")
            elif found is not None:
                return Resolved(found, healed="reused a previous heal")
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.15)

    if modal is not None:
        heal = False  # nothing behind the dialog may stand in for the dialog's control
    if target.frame and not _frames(page, target.frame):
        raise TargetNotFound(f"could not find element: {target.describe()} (no frame on the page matches "
                             f"“{target.frame}”; frames: {', '.join(_frame_names(page)) or 'none'})")
    if live and not target.frame:
        region = await _inert_region(locators)
        if region:  # it is there as written, only out of reach: a look-alike elsewhere must not stand in for it
            raise TargetNotFound(f"no such enabled control: {target.describe()} is inside an inert region ({region}), "
                                 "so nobody can click, focus or type into it until the app opens that region. "
                                 "Open it first (a step before this one), or target the control that is in use")
    if not heal and want_visible and not target.frame:
        hidden = await _hidden_reason(locators)
        if hidden:  # it is there, only not drawn: say so instead of "not found"
            step = await _hidden_step(locators)
            if step:  # on a wizard step not opened yet (round 16): name the step and what opens it
                reveal = (step.get("reveal") or {}).get("name") or "no control found"
                ctx.log(f"{target.describe()} is on a step not shown yet: {step.get('step')}; revealed by {reveal}")
                raise StepNotShown(_step_message(target, hidden, step))
            ctx.log(f"{target.describe()} is in the page but not drawn: {hidden}")
            raise TargetNotFound(f"could not find element: {target.describe()} as a visible element; it is in the "
                                 f"page, but not drawn where a person sees it ({hidden})")
    if kind == "field" and heal and not target.frame and modal is None:
        same = await _same_field(page, target, ctx)
        if same is not None:
            return same
    if heal and target.words() and not target.frame:
        healed = await _heal(page, target, ctx, kind)
        if healed is not None:
            return healed
    tried = (f" (looked for the test id in {', '.join(testid_attributes(testid_attr))}; set testid_attribute "
             "when the app uses another attribute)") if target.testid else ""
    closed = await _closed_roots(page, target) if not target.frame else {}
    if closed.get("first"):
        ctx.log(f"{target.describe()} starts at {closed['first']}, whose shadow root is closed")
        raise TargetNotFound(f"could not find element: {target.describe()} ({closed['first']} has a closed shadow "
                             "root: its page code chose mode \"closed\", so no test tool can look inside it. Selectors "
                             "reach into open shadow roots only)")
    tried += (f" (the page also has closed shadow roots, which no test tool can look into: "
              f"{', '.join(closed['hosts'])})") if closed.get("hosts") else ""
    if kind and not target.frame:
        what = target.label or target.placeholder or target.name or target.text or target.describe()
        how = "labelled" if target.label else "named"
        raise TargetNotFound(f"could not find element: {target.describe()} (no {KIND_NAMES[kind]} {how} “{what}”: a "
                             f"{KIND_NAMES[kind]} is matched by its own label, never by a link or a text that "
                             f"mentions it){tried}" + await _what_is_there(page, target))
    if not heal and target.words() and not target.frame:
        closest = await _closest(page, target)
        if closest:
            raise TargetNotFound(f"could not find element: {target.describe()} (closest on the page: {closest}; "
                                 f"checks are never matched by similarity){tried}")
    raise TargetNotFound(f"could not find element: {target.describe()}{tried}" + await _what_is_there(page, target))


async def _closed_roots(page: Page, target: Target) -> dict[str, Any]:
    """Closed shadow roots on the page; ``first`` when the target's selector starts at one of their hosts."""
    try:
        return await page.evaluate(js.CLOSED_ROOTS, target.css or "") or {}
    except Exception:
        return {}


MODAL = '[aria-modal="true"], dialog:modal'
ROLE_DIALOGS = '[role="dialog"]:not([aria-modal="false"]), [role="alertdialog"]:not([aria-modal="false"])'
# The index (in ROLE_DIALOGS order) of the last visible dialog that sits over a fixed layer covering the window,
# or -1. The layer is found at the window's corners: the backdrop, not a fixed header or a side panel.
BACKDROP_DIALOG_JS = """() => {
  const dialogs = [...document.querySelectorAll('[role="dialog"]:not([aria-modal="false"]), '
                                                + '[role="alertdialog"]:not([aria-modal="false"])')];
  const covering = el => {
    for (let e = el; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const r = e.getBoundingClientRect();
      if (getComputedStyle(e).position === 'fixed' && r.width >= innerWidth * 0.95 && r.height >= innerHeight * 0.95)
        return e;
    }
    return null;
  };
  const corners = [[2, 2], [innerWidth - 3, innerHeight - 3]]
    .map(([x, y]) => document.elementFromPoint(x, y)).map(e => e && covering(e));
  if (!corners[0] || corners[0] !== corners[1]) return -1;
  const layer = corners[0];
  for (let i = dialogs.length - 1; i >= 0; i--) {
    const d = dialogs[i], r = d.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(d).visibility === 'hidden') continue;
    if (layer.contains(d) || d.contains(layer) || covering(d) || layer.parentElement === d.parentElement) return i;
  }
  return -1;
}"""
TITLE_JS = """e => {
  const id = e.getAttribute('aria-labelledby');
  const label = id && document.getElementById(id);
  const heading = e.querySelector('h1, h2, h3, h4, [role=heading]');
  return ((label && label.innerText) || e.getAttribute('aria-label') || (heading && heading.innerText) || '')
    .trim().replace(/\\s+/g, ' ').slice(0, 80);
}"""
DESCRIBE_JS = """e => e.tagName.toLowerCase() + ' “' + ((e.innerText || e.value || e.getAttribute('aria-label') || '')
  .trim().replace(/\\s+/g, ' ').slice(0, 60)) + '”'"""


async def open_modal(page: Page) -> Locator | None:
    """The modal dialog on top (the last visible one: a dialog opened from another sits after it), or None. A
    dialog is modal when it says so (aria-modal, a modal <dialog>) or, as many UI libraries build it, when it is a
    role=dialog over a fixed layer that covers the whole window (its backdrop)."""
    dialogs = page.locator(MODAL)
    try:
        count = await dialogs.count()
    except Exception:
        return None
    for index in reversed(range(min(count, 10))):
        candidate = dialogs.nth(index)
        try:
            if await candidate.is_visible():
                return candidate
        except Exception:
            continue
    try:
        index = await page.evaluate(BACKDROP_DIALOG_JS)
    except Exception:
        return None
    return page.locator(ROLE_DIALOGS).nth(int(index)) if isinstance(index, int) and index >= 0 else None


async def dialog_title(modal: Locator) -> str:
    try:
        return str(await modal.evaluate(TITLE_JS))
    except Exception:
        return ""


async def _visible(locator: Locator, limit: int = 8, skip_inert: bool = True) -> list[Locator]:
    try:
        count = await locator.count()
    except Exception:
        return []
    out = []
    for index in range(min(count, limit)):
        candidate = locator.nth(index)
        try:
            if await candidate.is_visible() and not (skip_inert and await _inert(candidate)):
                out.append(candidate)
        except Exception:
            continue
    return out


async def _in_modal(modal: Locator, target: Target, testid_attr: str, strict: bool = True,
                    acting: bool = False) -> Locator | None:
    """The target inside the open dialog. Several visible matches fail with the candidates listed, unless exactly
    one of them has the name exactly or ``nth`` chooses."""
    for locator in build_locators(modal, target, testid_attr, acting):  # type: ignore[arg-type]
        visible = await _visible(locator, skip_inert=strict)
        if not visible:
            continue
        if target.nth is not None:
            return visible[target.nth] if target.nth < len(visible) else None
        if not strict:
            return visible[0]
        title = await dialog_title(modal) or "untitled"
        return await _one_of(modal, target, visible, f"in the open dialog “{title}”", same_name_ok=False)
    return None


async def _on_page(page: Page, target: Target) -> Locator | None:
    """A {role, name} lookup on the page. Several visible matches with different names ("Save" matches "Save draft"
    and "Save and publish") are a guess: the one named exactly wins, else the step fails with the candidates.
    Matches with the same name (a Delete button on every row) keep the first, as before."""
    if not (target.role and target.name) or target.nth is not None or target.testid:
        return None
    visible = await _visible(page.get_by_role(target.role, name=target.name, exact=target.exact))  # type: ignore[arg-type]
    if len(visible) < 2:
        return None  # zero or one: the usual lookup decides
    return await _one_of(page, target, visible, "on the page", same_name_ok=True)


async def _one_of(scope: Page | Locator, target: Target, visible: list[Locator], where: str, *,
                  same_name_ok: bool) -> Locator:
    if len(visible) == 1:
        return visible[0]
    if target.role and target.name and not target.exact:
        exact = await _visible(scope.get_by_role(target.role, name=target.name, exact=True))  # type: ignore[arg-type]
        if len(exact) == 1:
            return exact[0]
    names = []
    for candidate in visible:
        try:
            names.append(str(await candidate.evaluate(DESCRIBE_JS)))
        except Exception:
            names.append("?")
    if same_name_ok and len({n.lower() for n in names}) == 1:
        return visible[0]  # the same control repeated (one per row): the first, as a person reads the page
    raise TargetNotFound(f"{len(visible)} elements match {target.describe()} {where}: "
                         + "; ".join(f"{i}: {n}" for i, n in enumerate(names))
                         + ". Add exact: true, nth: N (0 is the first) or a testid to choose one")


def testid_attribute(ctx: RunContext) -> str:
    """The attribute the app writes its test ids in: the project setting, else leanqa.yml, else data-testid."""
    value = ctx.option("testid_attribute") or ""
    if not value and ctx.spec is not None:
        value = getattr(ctx.spec, "testid_attribute", "") or ""
    return str(value).strip()


async def _closest(page: Page, target: Target) -> str:
    """The most similar element, named in a failed check so the reader sees what the page shows instead."""
    try:
        candidates: list[dict[str, Any]] = await page.evaluate(js.HEAL_CANDIDATES)
    except Exception:
        return ""
    if not candidates:
        return ""
    score, cand = rank_candidates(target, candidates)[0]
    if score < 60:
        return ""
    label = cand.get("text") or cand.get("aria") or cand.get("label") or cand.get("placeholder") or cand["tag"]
    attr = cand.get("testid_attr") or ""
    if target.testid and cand.get("testid") == target.testid and attr:
        return (f"{cand['tag']} with {attr}=“{target.testid}”, the same test id in another attribute: set "
                f"testid_attribute: {attr}")
    return f"{cand['tag']} “{label[:80]}”, {score:.0f}%"


FIELD_ROLES = {"textbox", "searchbox", "combobox", "spinbutton"}
CONTROL_ROLES = FIELD_ROLES | {"button", "checkbox", "radio", "switch", "tab", "menuitem", "link", "slider"}


async def _what_is_there(page: Page, target: Target, limit: int = 5) -> str:
    """After any not-found: the visible fields and buttons nearest to what was asked, so a wrong name, or a field
    that only shows after a toggle ("Type a message" opens the chat input), is plain from the failure alone."""
    try:
        candidates: list[dict[str, Any]] = await page.evaluate(js.HEAL_CANDIDATES)
    except Exception:
        return ""
    controls = [c for c in candidates if c.get("role") in CONTROL_ROLES]
    if not controls:
        return ". No field or button is visible on the page"
    if target.words():
        ranked = [cand for _score, cand in rank_candidates(target, controls)]
    else:  # nothing to compare names with (a css or a bare role): the controls of that kind first, named ones first
        wanted = target.role or _css_role(target.css or "")
        ranked = sorted(controls, key=lambda c: (c.get("role") != wanted if wanted else False,
                                                 not (c.get("text") or c.get("aria") or c.get("label")
                                                      or c.get("placeholder"))))
    fields = [c for c in ranked if c.get("role") in FIELD_ROLES]
    others = [c for c in ranked if c.get("role") not in FIELD_ROLES]
    wants_field = bool(target.placeholder or target.label or target.role in FIELD_ROLES)
    shown = (fields + others if wants_field else ranked)[:limit]
    text = ". On the page: " + "; ".join(_describe_candidate(c) for c in shown)
    if wants_field and not fields:
        text += (". No text field is visible: it may show only after a click on one of these (use that click as "
                 "the step before, then fill)")
    return text


def _css_role(css: str) -> str:
    """The kind of control a css selector asks for, read from its last tag: "form button.primary" is a button."""
    last = re.split(r"[\s>+~]+", css.strip())[-1] if css.strip() else ""
    tag = re.match(r"[a-zA-Z]+", last)
    return {"button": "button", "a": "link", "input": "textbox", "textarea": "textbox", "select": "combobox"}.get(
        tag.group(0).lower() if tag else "", "")


def _describe_candidate(cand: dict[str, Any]) -> str:
    role = cand.get("role") or cand.get("tag") or "element"
    if cand.get("placeholder"):
        return f"{role} placeholder “{cand['placeholder'][:60]}”"
    name = cand.get("aria") or cand.get("label") or cand.get("text") or cand.get("title") or cand.get("name")
    if name:
        return f"{role} “{' '.join(str(name).split())[:60]}”"
    return f"{role} #{cand['dom_id'][:40]}" if cand.get("dom_id") else role


def _frames(page: Page, wanted: str) -> list[Frame]:
    return [f for f in page.frames[1:] if wanted in (f.url or "") or (f.name and f.name == wanted)]


def _frame_names(page: Page) -> list[str]:
    return [(f.url or f.name)[:80] for f in page.frames[1:6]]


def score_candidate(target: Target, cand: dict[str, Any]) -> float:
    words = target.words().lower()
    best = 0.0
    for name in FIELDS:
        value = (cand.get(name) or "").lower()
        if not value:
            continue
        ratio = max(fuzz.ratio(words, value), fuzz.token_set_ratio(words, value) - 4)
        if len(value) > 3 and len(words) > 3 and (words in value or value in words):
            ratio = max(ratio, 86.0)
        best = max(best, ratio)
    if target.role and cand.get("role"):
        best += 3 if cand["role"] == target.role else -12
    if cand.get("tag") == "label":
        best -= 6  # a <label> and its field describe the same control; the field is the one to act on
    return best


def rank_candidates(target: Target, candidates: list[dict[str, Any]]) -> list[tuple[float, dict[str, Any]]]:
    scored = [(score_candidate(target, cand), cand) for cand in candidates]
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored


def stable_target(cand: dict[str, Any]) -> dict[str, Any]:
    """A description of a candidate that survives a page reload."""
    if cand.get("testid"):
        return {"testid": cand["testid"]}
    if cand.get("dom_id"):
        return {"css": f"[id={json.dumps(cand['dom_id'])}]"}
    name = cand.get("aria") or cand.get("text") or cand.get("label")
    if cand.get("role") and name and cand["role"] != "label":
        return {"role": cand["role"], "name": name}
    if cand.get("label"):
        return {"label": cand["label"]}
    if cand.get("placeholder"):
        return {"placeholder": cand["placeholder"]}
    if cand.get("text"):
        return {"text": cand["text"]}
    return {}


CANDIDATE_KINDS = {
    "field": lambda c: c.get("editable") or (c.get("role") in FIELD_ROLES and c.get("tag") != "select"),
    "choice": lambda c: c.get("tag") == "select" or c.get("role") in ("listbox", "combobox"),
    "toggle": lambda c: c.get("role") in ("checkbox", "radio", "switch"),
}


async def _heal(page: Page, target: Target, ctx: RunContext, kind: str = "") -> Resolved | None:
    try:
        candidates: list[dict[str, Any]] = await page.evaluate(js.HEAL_CANDIDATES)
    except Exception:
        return None
    if kind:
        before = len(candidates)
        candidates = [c for c in candidates if CANDIDATE_KINDS[kind](c)]
        if before and not candidates:
            ctx.log(f"no {KIND_NAMES[kind]} on the page to stand in for {target.describe()}; not matched by "
                    "similarity")
    if not candidates:
        return None
    ranked = rank_candidates(target, candidates)
    top_score, top = ranked[0]
    runner_up = ranked[1][0] if len(ranked) > 1 else 0.0
    chosen: dict[str, Any] | None = None
    how = ""
    if top_score >= HEAL_SCORE and top_score - runner_up >= HEAL_MARGIN:
        chosen, how = top, f"fuzzy match {top_score:.0f}%"
    else:
        chosen, how = _one_sharing_a_word(target, candidates, ctx)
    if chosen is None and ctx.ai is not None and ctx.ai.can_ask_text(ctx.run_id):
        chosen = await _heal_with_ai(target, [cand for _, cand in ranked[:40]], ctx)
        how = "text model"
        score = next((sc for sc, cand in ranked if cand is chosen), 0.0) if chosen is not None else 0.0
        if chosen is not None and kind == "field" and score < FIELD_MODEL_FLOOR:
            # A field the model picked that shares almost nothing with the target (a chat box for "Search…"):
            # typing into the wrong field passes steps that test nothing.
            ctx.log(f"the text model picked a field for {target.describe()} that scores {score:.0f}% "
                    f"(under {FIELD_MODEL_FLOOR:.0f}%); not used")
            chosen = None
    if chosen is None:
        return None

    stable = stable_target(chosen)
    if stable:
        ctx.db.insert("heals", {
            "project_id": ctx.project["id"], "target_key": target.key(),
            "healed": json.dumps(stable, ensure_ascii=False), "created_at": time.time(),
        })
    label = chosen.get("text") or chosen.get("aria") or chosen.get("label") or chosen.get("placeholder") or chosen["tag"]
    return Resolved(page.locator(f'[data-leanqa-id="{chosen["id"]}"]'), healed=f"{how}: {chosen['tag']} “{label}”")


FIELD_MODEL_FLOOR = 60.0
COMMON_WORDS = frozenset("a an and as at by for from go here in into is it me more my new now of on open or our "
                         "see show the this to up us view we with you your click tap close start get".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in COMMON_WORDS}


def _one_sharing_a_word(target: Target, candidates: list[dict[str, Any]],
                        ctx: RunContext) -> tuple[dict[str, Any] | None, str]:
    """A control that was renamed ("Chat with us" -> "Open chat"): the only candidate of the same role that shares
    a word that names something (not "with", "open", "us") with the target. Two such candidates: no guess."""
    wanted = _words(target.words())
    if not wanted:
        return None, ""
    role = target.role or ""
    sharing = []
    for cand in candidates:
        if role and cand.get("role") != role:
            continue
        label = " ".join(str(cand.get(k) or "") for k in ("text", "aria", "label", "placeholder", "title"))
        common = wanted & _words(label)
        if common:
            sharing.append((cand, sorted(common)))
    if len(sharing) != 1:
        if len(sharing) > 1:
            ctx.log(f"{target.describe()}: {len(sharing)} controls share a word with it; not matched by a word")
        return None, ""
    cand, common = sharing[0]
    ctx.log(f"{target.describe()}: the only {role or 'control'} that shares the word “{common[0]}” stands in for it")
    return cand, f"the only {role or 'control'} sharing the word “{common[0]}”"


async def _heal_with_ai(target: Target, candidates: list[dict[str, Any]], ctx: RunContext) -> dict[str, Any] | None:
    lines = []
    for cand in candidates:
        label = cand.get("text") or cand.get("aria") or cand.get("label") or cand.get("placeholder") or cand.get("name")
        lines.append(f"{cand['id']} | {cand.get('role') or cand['tag']} | {label[:60]}")
    prompt = (
        "A UI test cannot find an element. Pick the candidate that is the same control, or null if none is.\n"
        f"Wanted: {target.describe()}\nCandidates (id | role | text):\n" + "\n".join(lines) +
        '\nAnswer with JSON only: {"id": "<id>"} or {"id": null}'
    )
    assert ctx.ai is not None
    answer = await ctx.ai.ask_json("heal_locator", prompt, run_id=ctx.run_id, project_id=ctx.project["id"])
    if not isinstance(answer, dict) or answer.get("id") in (None, ""):
        return None
    wanted = str(answer["id"])
    return next((cand for cand in candidates if cand["id"] == wanted), None)
