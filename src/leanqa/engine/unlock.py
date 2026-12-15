"""Getting past a button that stays disabled until the box around it is satisfied.

Many apps hold a step back until something is done: a text read to the end, every item of a checklist ticked, at
least one entry added, a question answered, an audio played. A tester does not stop at the grey button; they try
the box until it lets them through. This does the same, cheapest first, and looks after every action whether the
button became usable:

1. fill the fields with valid values in the app's language (engine.testdata), then Enter or the box's "add" button;
2. choose options: radios, a checkbox (then all of them), selects, chips and toggles;
3. scroll every scrollable area to its end;
4. play audio and video to the end;
5. click everything else in the box that reacts to a click and is not a close or destructive control.

What worked is logged and kept per project, so the next run tries it first. When nothing works, that is reported
with everything that was tried: a button that can never be enabled is a defect, or a missing instruction.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Page

from . import fields, js, testdata
from .context import RunContext

ACTION_BUDGET = 30  # actions per box
ROUNDS = 3  # passes over the box while it keeps changing (a quiz shows the next question)
SETTLE_MS = 350
MAX_WAIT_S = 150  # a box that plays something (an audio lesson, a countdown) is waited for, at most this long
PLAY = re.compile(r"play|start|پخش|شروع|گوش", re.I)
FAST = re.compile(r"^\s*(2|1\.75|1\.5)\s*[x×]\s*$", re.I)
# Never pressed, even when it becomes usable: it deletes, pays, signs out or sends a code (SMS, email).
DANGER = re.compile(
    r"delete|remove|destroy|erase|\bpay\b|payment|purchase|\bbuy\b|checkout|place order|unsubscribe|log ?out|sign ?out|"
    r"deactivate|send (a |the )?(code|sms|otp)|resend|get (a |the )?code|verification code|"
    r"حذف|پاک ?کردن|پرداخت|خرید|خروج|لغو اشتراک|ارسال (مجدد|کد)|دریافت کد|کد تایید|کد تأیید|غیر ?فعال", re.I)
ADD_WORD = re.compile(r"^\+$|add|insert|plus|افزودن|اضافه|ثبت|\+", re.I)


@dataclass
class Unlock:
    ok: bool
    gate: dict[str, Any]
    tried: list[str] = field(default_factory=list)
    recipe: list[str] = field(default_factory=list)
    closed: bool = False  # the box went away while trying: not a verdict on its button


async def gates(page: Page, root: str | None = None) -> list[dict[str, Any]]:
    try:
        return await page.evaluate(js.GATES, root) or []
    except Exception:
        return []


async def reason(page: Page, gate: dict[str, Any]) -> dict[str, Any]:
    """``{"reason": why the page says it is disabled ("" if it does not), "save": it saves a form, "form": in one}``."""
    try:
        return await page.evaluate(js.GATE_REASON, gate["selector"]) or {}
    except Exception:
        return {}


async def is_open(page: Page, gate: dict[str, Any]) -> bool:
    try:
        return bool(await page.evaluate(js.GATE_OPEN, gate["selector"]))
    except Exception:
        return False


async def _present(page: Page, root: str) -> bool:
    try:
        return await page.locator(root).first.is_visible(timeout=500)
    except Exception:
        return False


async def _scan(page: Page, root: str | None, gate: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        return await page.evaluate(js.UNLOCK_SCAN, {"root": root, "gate": gate["selector"]}) or []
    except Exception:
        return []


def _key(ctx: RunContext, gate: dict[str, Any]) -> str:
    label = re.sub(r"\d+", "#", (gate.get("label") or "").lower())[:60]
    return f"unlock|{ctx.project['id']}|{label}"


def _recall(ctx: RunContext, gate: dict[str, Any]) -> list[str]:
    try:
        row = ctx.db.one("SELECT value FROM kv WHERE key = ?", [_key(ctx, gate)])
        return json.loads(row["value"]) if row else []
    except Exception:
        return []


def _remember(ctx: RunContext, gate: dict[str, Any], recipe: list[str]) -> None:
    try:
        ctx.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", [_key(ctx, gate), json.dumps(recipe[:40])])
    except Exception:
        pass


def _describe(item: dict[str, Any]) -> str:
    label = item.get("label") or item.get("placeholder") or item.get("tag") or ""
    return f"{item['kind']}:{label[:40]}"


async def satisfy(page: Page, ctx: RunContext, gate: dict[str, Any], root: str | None = None, *,
                  kinds: set[str] | None = None) -> Unlock:
    """Act inside ``root`` until ``gate`` is usable. Nothing is submitted: the gate itself is not clicked here.
    ``kinds`` limits what is touched (``{"input", "select", ...}``); everything by default."""
    result = Unlock(ok=False, gate=gate)
    if await is_open(page, gate):
        result.ok = True
        return result
    gen = testdata.for_run(ctx, await testdata.page_locale(page, ctx))
    preferred = _recall(ctx, gate)
    done: set[str] = set()
    budget = ACTION_BUDGET
    start_url = page.url
    ctx.log(f"«{gate.get('label') or 'the main button'}» is disabled; trying what the box asks for")

    async def act(item: dict[str, Any], how: str) -> bool:
        nonlocal budget
        budget -= 1
        signature = f"{_describe(item)}|{how}"
        done.add(signature)
        locator = page.locator(item["selector"]).first
        try:
            if how == "fill":
                value = gen.valid({"type": item.get("type") or "text", "name": item.get("name") or "",
                                   "label": item.get("label") or "", "placeholder": item.get("placeholder") or "",
                                   "autocomplete": item.get("autocomplete") or "", "inputmode": item.get("inputmode"),
                                   "min": item.get("min"), "max": item.get("max"), "minlength": item.get("minlength"),
                                   "maxlength": item.get("maxlength"), "pattern": item.get("pattern"),
                                   "required": item.get("required"), "tag": item.get("tag")}) or "1"
                outcome = await fields.smart_fill(page, locator, value, ctx=ctx, hint=item)
                result.tried.append(f"typed “{value[:30]}” into {item.get('label') or item.get('placeholder') or 'a field'}"
                                    + (f" and {outcome.describe()}" if outcome.describe() else ""))
                await page.wait_for_timeout(150)
                if not await is_open(page, gate):
                    if not await _press_add(page, item, root):
                        await locator.press("Enter", timeout=1000)
            elif how == "select":
                await locator.select_option(index=1, timeout=2000)
                result.tried.append(f"chose an option in {item.get('label') or 'a list'}")
            elif how == "scroll":
                await page.evaluate(js.UNLOCK_SCROLL, item["selector"])
                result.tried.append("scrolled to the end")
            elif how == "media":
                await page.evaluate(js.UNLOCK_MEDIA, item["selector"])
                result.tried.append("played the audio/video to the end")
            else:  # click, check, choice
                await locator.click(timeout=2000, no_wait_after=True)
                result.tried.append(f"clicked {('«' + item['label'] + '»') if item.get('label') else 'an item'}")
        except Exception:
            return False
        await page.wait_for_timeout(SETTLE_MS)
        result.recipe.append(signature)
        if await is_open(page, gate):
            return True
        if page.url != start_url:  # an action led to another page: this is not the box any more
            result.closed = True
            budget = 0
            result.tried.append("(an action opened another page)")
            return False
        if root and not await _present(page, root):
            result.closed = True
            budget = 0
            result.tried.append("(the box closed by itself)")
        return False

    async def scan() -> list[dict[str, Any]]:
        found = await _scan(page, root, gate)
        return [i for i in found if kinds is None or i["kind"] in kinds]

    for round_ in range(ROUNDS):
        items = await scan()
        if not items:
            break
        before = len(done)
        plan = _plan(items, preferred if round_ == 0 else [])
        for item, how in plan:
            if budget <= 0:
                break
            if f"{_describe(item)}|{how}" in done:
                continue
            await ctx.checkpoint()
            if await act(item, how):
                result.ok = True
                break
        if result.ok or budget <= 0 or len(done) == before:
            break
        # Checkboxes: one ticked was not enough; tick all that are still unticked.
        for item in await scan():
            if item["kind"] == "checkbox" and not item.get("checked") and budget > 0:
                if await act(item, "check-all"):
                    result.ok = True
                    break
        if result.ok:
            break
    if not result.ok and not result.closed:
        result.ok = await _wait_for_clock(page, ctx, gate, root, result)
    if result.ok:
        _remember(ctx, gate, result.recipe)
        steps = "; ".join(result.tried[-8:])
        ctx.log(f"«{gate.get('label') or 'the main button'}» became usable after: {steps}")
    return result


async def _clock(page: Page, root: str | None) -> str | None:
    try:
        return await page.evaluate(js.BOX_CLOCK, root)
    except Exception:
        return None


async def _ticking(page: Page, root: str | None) -> bool:
    first = await _clock(page, root)
    await page.wait_for_timeout(2200)
    second = await _clock(page, root)
    return first is not None and second is not None and first != second


async def _wait_for_clock(page: Page, ctx: RunContext, gate: dict[str, Any], root: str | None, result: Unlock) -> bool:
    """The box plays something (an audio lesson, a countdown) and its button waits for the end: start it if needed,
    take the fastest speed it offers, and wait."""
    if not await _ticking(page, root):
        items = await _scan(page, root, gate)
        players = [i for i in items if i["kind"] == "click" and (PLAY.search(i.get("label") or "") or not i.get("label"))]
        for item in players[:3]:
            try:
                await page.locator(item["selector"]).first.click(timeout=2000, no_wait_after=True)
            except Exception:
                continue
            if await _ticking(page, root):
                result.tried.append(f"started {('«' + item['label'] + '»') if item.get('label') else 'the player'}")
                break
        else:
            return False
    for item in await _scan(page, root, gate):
        if FAST.search(item.get("label") or ""):
            try:
                await page.locator(item["selector"]).first.click(timeout=2000, no_wait_after=True)
                result.tried.append(f"chose the fastest speed «{item['label']}»")
            except Exception:
                pass
            break
    ctx.log(f"«{gate.get('label') or 'the main button'}» waits for something playing in the box; waiting for it "
            f"(at most {MAX_WAIT_S}s)")
    last, still, waited = await _clock(page, root), 0, 0
    while waited < MAX_WAIT_S:
        await ctx.checkpoint()
        await page.wait_for_timeout(2000)
        waited += 2
        if await is_open(page, gate):
            result.tried.append(f"waited {waited}s for it to finish")
            return True
        now = await _clock(page, root)
        still = still + 2 if now == last else 0
        last = now
        if still >= 8:  # it stopped and the button is still disabled
            break
    result.tried.append(f"waited {waited}s while it played")
    return False


def _plan(items: list[dict[str, Any]], preferred: list[str]) -> list[tuple[dict[str, Any], str]]:
    """The order to try things in: what worked last time, then the cheapest and most likely."""
    plan: list[tuple[dict[str, Any], str]] = []
    radios_done: set[str] = set()
    for item in items:
        kind = item["kind"]
        if kind == "input" and not item.get("filled"):
            plan.append((item, "fill"))
    for item in items:
        kind = item["kind"]
        if kind == "radio":
            group = item.get("group") or item["id"]
            if group in radios_done or item.get("checked"):
                continue
            radios_done.add(group)
            plan.append((item, "click"))
        elif kind == "checkbox" and not item.get("checked"):
            plan.append((item, "click"))
        elif kind == "select" and (item.get("options") or 0) > 1:
            plan.append((item, "select"))
        elif kind == "choice" and not item.get("checked"):
            plan.append((item, "click"))
    for item in items:
        if item["kind"] == "scroll" and (item.get("left") or 0) > 2:
            plan.append((item, "scroll"))
    for item in items:
        if item["kind"] == "media":
            plan.append((item, "media"))
    clicks = [i for i in items if i["kind"] == "click" and not i.get("pressed")]
    clicks.sort(key=lambda i: 0 if i.get("label") else 1)  # unlabelled icons last: they are often close buttons
    for item in clicks:
        plan.append((item, "click"))
    if preferred:
        rank = {sig: i for i, sig in enumerate(preferred)}
        plan.sort(key=lambda pair: rank.get(f"{_describe(pair[0])}|{pair[1]}", len(rank) + 1))
    return plan


async def _press_add(page: Page, item: dict[str, Any], root: str | None) -> bool:
    """A field with its own "add" button next to it (lists you build entry by entry)."""
    try:
        clicked = await page.evaluate(
            r"""([sel, word]) => {
              const el = document.querySelector(sel);
              if (!el) return false;
              const re = new RegExp(word, 'i');
              let box = el.parentElement;
              for (let depth = 0; depth < 3 && box; depth++, box = box.parentElement) {
                const b = Array.from(box.querySelectorAll('button, [role=button]')).find((x) =>
                  !x.disabled && window.__leanqa.visible(x) && (re.test((x.innerText || '').trim()) || re.test(x.getAttribute('aria-label') || '')));
                if (b) { b.click(); return true; }
              }
              return false;
            }""",
            [item["selector"], ADD_WORD.pattern],
        )
        return bool(clicked)
    except Exception:
        return False


async def report_stuck(page: Page, ctx: RunContext, outcome: Unlock, where: str, base: str) -> None:
    gate = outcome.gate
    if outcome.closed:
        ctx.log(f"in {where}, the box closed while LeanQA was trying to enable «{gate.get('label') or 'its button'}»; "
                "not reported", "warning")
        return
    label = gate.get("label") or "the main button"
    why = (await reason(page, gate)).get("reason") if gate.get("selector") else ""
    if why:
        ctx.log(f"in {where}, «{label}» stays disabled, and the page says why ({why[:100]}); not reported")
        return
    if gate.get("selector") and await opens_when_changed(page, gate):
        ctx.log(f"in {where}, «{label}» becomes usable once a field is changed by typing; not reported")
        return
    tried = "\n".join(f"- {t}" for t in outcome.tried[:20]) or "- nothing in the box could be acted on"
    await ctx.add_issue(
        "interaction", "medium", f"«{label[:80]}» never becomes usable",
        f"In {where}, «{label}» stays disabled. LeanQA tried what a person would to enable it:\n{tried}\n\n"
        "If the step needs something else, show what is missing next to the button; if it should be usable, its "
        "condition is broken.", page=page, highlight=gate.get("selector"),
        details={"button": label, "tried": outcome.tried[:30]},
        fingerprint=f"interaction|gate|{base}|{re.sub(r'[0-9۰-۹]+', '#', label)[:60]}",
    )


DIRTY_FIELDS = r"""
(sel) => {
  const gate = document.querySelector(sel);
  if (!gate) return [];
  const box = gate.closest('form') || gate.closest('[role=dialog], dialog, section, .wrap, main') || document.body;
  const out = [];
  let n = 0;
  for (const el of box.querySelectorAll('input, textarea, select')) {
    if (out.length >= 4) break;
    if (el.disabled || el.readOnly || !window.__leanqa.visible(el)) continue;
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'file', 'password', 'image', 'reset'].includes(type)) continue;
    const kind = el.tagName === 'SELECT' ? 'select' : (type === 'checkbox' || type === 'radio') ? 'toggle' : 'text';
    if (kind === 'select' && el.options.length < 2) continue;
    el.setAttribute('data-leanqa-dirty', String(n));
    out.push({ selector: `[data-leanqa-dirty="${n++}"]`, kind, value: el.value, checked: !!el.checked });
  }
  return out;
}
"""


async def opens_when_changed(page: Page, gate: dict[str, Any]) -> bool:
    """A "Save changes" button that waits for a change: change one field like a person (keys, a click, another
    option), see whether the button becomes usable, then put the field back. True when it did."""
    try:
        fields = await page.evaluate(DIRTY_FIELDS, gate["selector"])
    except Exception:
        return False
    for item in fields:
        locator = page.locator(item["selector"]).first
        try:
            if item["kind"] == "text":
                await locator.click(timeout=2000)
                await page.keyboard.press("End")
                await page.keyboard.type("1")
                opened = await is_open(page, gate)
                await page.keyboard.press("Backspace")
            elif item["kind"] == "toggle":
                await locator.click(timeout=2000)
                opened = await is_open(page, gate)
                if not item["checked"] or await locator.get_attribute("type") != "radio":
                    await locator.click(timeout=2000)
            else:
                options = await locator.evaluate("(el) => Array.from(el.options).map((o) => o.value)")
                other = next((o for o in options if o != item["value"]), None)
                if other is None:
                    continue
                await locator.select_option(other, timeout=2000)
                opened = await is_open(page, gate)
                await locator.select_option(item["value"], timeout=2000)
        except Exception:
            continue
        if opened:
            return True
    return False


__all__ = ["Unlock", "gates", "is_open", "satisfy", "report_stuck", "opens_when_changed"]
