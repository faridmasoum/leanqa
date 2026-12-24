"""Dialogs and banners that cover the page: recognise them, say what they are, close the harmless ones.

Apps put things on top of their pages: "install this app" prompts, cookie banners, notification requests,
newsletters, onboarding tours. Left open, they hide the content from every audit and from the screenshots. Most are
recognised locally from their words (English and Persian). One that is not is shown to the cheapest text model;
without one, LeanQA says plainly that it did not understand the dialog instead of guessing.
"""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any

from playwright.async_api import Page

from . import human, js

if TYPE_CHECKING:
    from .context import RunContext

# Order matters: the first kind whose words match wins.
KIND_WORDS: list[tuple[str, re.Pattern[str]]] = [
    ("confirm", re.compile(r"are you sure|delete|remove (this|your)|permanently|log ?out|sign ?out|pay now",
                           re.I)),
    ("install", re.compile(r"install|add to home ?screen|home screen|get the app|download (the|our) app|open in app|"
                           r"\bpwa\b", re.I)),
    ("cookies", re.compile(r"cookie|consent|gdpr|privacy preferences", re.I)),
    ("notifications", re.compile(r"notification|push|allow alerts|stay updated", re.I)),
    ("update", re.compile(r"new version|update available|refresh to update|reload to", re.I)),
    ("newsletter", re.compile(r"newsletter|subscribe|sign up for|join our", re.I)),
    ("error", re.compile(r"something went wrong|an error occurred|error|failed|try again later", re.I)),
    ("tour", re.compile(r"welcome|take a tour|get started|what'?s new|step \d+ of \d+", re.I)),
    ("promo", re.compile(r"\d+ ?% off|discount|offer|sale|deal|coupon", re.I)),
    ("rating", re.compile(r"rate (us|this)|feedback|how (was|did)|survey", re.I)),
]
PURPOSE = {
    "install": "asks to install the web app (PWA)", "cookies": "cookie consent banner",
    "notifications": "asks to allow notifications", "update": "says a new version is available",
    "newsletter": "asks to subscribe to a newsletter", "error": "shows an error message",
    "tour": "welcome or onboarding tour", "promo": "promotion or discount offer", "rating": "asks for feedback",
    "confirm": "asks to confirm an action with side effects", "signin": "asks to sign in",
}
HARMLESS = {"install", "cookies", "notifications", "update", "newsletter", "error", "tour", "promo", "rating", "info"}
# After a scenario opens an address, only these are closed: they block the page and are not what the scenario came
# to see. A tour, an error or an unknown dialog may be exactly what the address opened (``?tour=start``).
CONSENT = {"cookies", "newsletter", "notifications", "promo", "install", "rating", "update"}
SIGNIN_HINT = re.compile(r"log ?in|sign ?in|password|verification code", re.I)

DISMISS = re.compile(r"^(×|✕|✖|x)$|close|dismiss|not now|later|no,? thanks|skip|cancel|got it|^ok(ay)?$|understood",
                     re.I)
ACCEPT_COOKIES = re.compile(r"accept|agree|allow all|ok", re.I)
NEVER_CLICK = re.compile(r"delete|remove|pay|buy|purchase|subscribe|install|allow|enable|log ?out|sign ?out", re.I)
CLOSE_CLASS = re.compile(r"close|dismiss|btn-x|icon-x", re.I)
MAX_MODEL_QUESTIONS = 4
DISMISS_MAX_LEN = 24  # longer labels are sentences, not "Not now" / "Close" buttons


LOADING_WORDS = re.compile(r"\b(loading|please wait|one moment|preparing|signing you in|redirecting)\b|…\s*$|"
                           r"\.\.\.\s*$", re.I)
LOADING_WAIT_MS = 8000


async def loading(page: Page) -> str:
    """The text of a loading screen on the page now, or ""."""
    try:
        return await page.evaluate(js.LOADING) or ""
    except Exception:
        return ""


async def wait_loading(page: Page, ctx: RunContext | None = None, timeout_ms: int = LOADING_WAIT_MS) -> str:
    """Wait for a loading screen to go away. Returns "" once it is gone, or its text when it is still there after
    ``timeout_ms`` (then a notice says so: a screen that loads forever is not a dialog that cannot be closed)."""
    text = await loading(page)
    if not text:
        return ""
    code = f"loading-stuck|{page.url.split('?')[0]}"
    if ctx is not None and code in ctx.notices:
        return text  # already waited it out once on this address: do not wait again for every click
    waited = 0
    while waited < timeout_ms:
        await page.wait_for_timeout(250)
        waited += 250
        text = await loading(page)
        if not text:
            if ctx is not None:
                ctx.log(f"waited {waited / 1000:.1f}s for a loading screen to go away")
            return ""
    if ctx is not None:
        ctx.notice(code, f"A loading screen did not go away: «{text[:60]}»",
                   f"«{text[:120]}» was still on {page.url} after {timeout_ms / 1000:.0f}s. Checks that need the "
                   "page went ahead with the loading screen in front of it.", url=page.url)
    return text


def is_loader(overlay: dict[str, Any]) -> bool:
    """A loading screen, not a dialog: no buttons, no fields, and words that say it is loading."""
    return (not overlay.get("buttons") and not overlay.get("inputs")
            and bool(LOADING_WORDS.search((overlay.get("text") or "")[:200])))


async def probe(page: Page) -> list[dict[str, Any]]:
    try:
        return await page.evaluate(js.OVERLAY_PROBE) or []
    except Exception:
        return []


def classify(overlay: dict[str, Any]) -> str:
    """What the dialog is, from its words alone. ``unknown`` when nothing matches."""
    text = " ".join([overlay.get("text") or "", *(b.get("text", "") for b in overlay.get("buttons") or [])])
    if is_loader(overlay):
        return "loading"
    if overlay.get("inputs") and SIGNIN_HINT.search(text):
        return "signin"
    for kind, words in KIND_WORDS:
        if words.search(text):
            return kind
    # A dialog with fields and no recognisable words is a form the app wants filled: never closed blindly.
    return "signin" if overlay.get("inputs") else "unknown"


def dismiss_button(overlay: dict[str, Any], kind: str) -> int | None:
    """The button that closes the dialog without side effects, or ``None``."""
    best, best_score = None, 0
    for index, button in enumerate(overlay.get("buttons") or []):
        label = (button.get("text") or button.get("aria") or "").strip()
        score = 0
        # "Later" or "close" in a short label is a dismiss button; inside a sentence it is content (a card, an
        # answer to choose), and clicking it may do anything.
        if (DISMISS.search(label) and len(label) <= DISMISS_MAX_LEN) or DISMISS.search(button.get("aria") or ""):
            score += 5
        if CLOSE_CLASS.search(button.get("cls") or ""):
            score += 4
        if button.get("icon") and not label:  # an icon-only button showing an X
            score += 6
        if kind == "cookies" and ACCEPT_COOKIES.search(label):
            score += 3  # accepting cookies in a test browser has no consequence
        if NEVER_CLICK.search(label) and not (kind == "cookies" and ACCEPT_COOKIES.search(label)):
            score -= 10
        if score > best_score:
            best, best_score = index, score
    return best


def fingerprint(overlay: dict[str, Any]) -> str:
    text = re.sub(r"\d+", "#", (overlay.get("text") or "")[:200].lower())
    return hashlib.sha1(text.encode()).hexdigest()[:12]


async def handle(page: Page, ctx: RunContext, mode: str = "all") -> int:
    """Close the dialogs covering the page. Returns how many are still open.

    ``mode``: "all" (crawls, forms, clicking through: every harmless dialog), "step" (right after a scenario opened
    an address: only consent, newsletter and similar banners), "blocked" (a scenario's click or fill was blocked by
    a dialog: whatever blocks it, except a confirmation). Every dialog closed is listed in ``ctx.page_actions``."""
    if not page.url.startswith("http") or ctx.project_settings.get("close_dialogs") is False:
        return 0
    await wait_loading(page, ctx)  # a loading screen is not a dialog: let it go away first
    overlays = await probe(page)
    still_open = 0
    for overlay in overlays:
        if ctx.signing_in and overlay.get("inputs"):
            continue  # while signing in, a dialog with fields is the sign-in step itself
        if is_loader(overlay):
            still_open += 1  # still loading after the wait (noted by wait_loading): nothing to close
            continue
        if not await _handle_one(page, ctx, overlay, mode):
            still_open += 1
    return still_open


async def _handle_one(page: Page, ctx: RunContext, overlay: dict[str, Any], mode: str = "all") -> bool:
    key = fingerprint(overlay)
    decision = ctx.overlays.get(key)
    if decision is None:
        kind = classify(overlay)
        decision = {"kind": kind, "purpose": PURPOSE.get(kind, ""), "dismiss": None, "seen": 0, "source": "local"}
        if kind == "unknown" and mode != "step":
            await _ask_model(page, ctx, overlay, decision)
        if decision["dismiss"] is None and decision["kind"] in HARMLESS:
            decision["dismiss"] = dismiss_button(overlay, decision["kind"])
        ctx.overlays[key] = decision
        await _report_first_sighting(page, ctx, overlay, decision)
    kind = decision["kind"]
    if mode == "step" and kind not in CONSENT:
        if kind != "signin":
            note = f"left the dialog «{_quote(overlay, 60)}» open ({decision['purpose'] or kind}): it may be what the address opened"
            if note not in ctx.page_actions:
                ctx.page_actions.append(note)
            if kind == "unknown":
                await _open_on_load(page, ctx, overlay, key)
        return False
    decision["seen"] += 1
    if kind == "signin":
        return True  # the sign-in logic deals with it
    if kind == "confirm":
        ctx.notice(
            f"overlay-confirm-{key}", "A dialog asks to confirm an action, and LeanQA did not answer it",
            f"«{_quote(overlay)}» covers {page.url}. It looks like it has side effects (deleting, paying, signing "
            "out), so it was left open; the page was tested behind it.", url=page.url,
        )
        return False
    if kind == "unknown":
        how = "pressing Escape" if await _press_escape(page, overlay) else ""
    else:
        how = await _close(page, overlay, decision.get("dismiss"))
    if how:
        what = f"closed the dialog «{_quote(overlay, 60)}» ({decision['purpose'] or 'not recognised'}) by {how}"
        ctx.page_actions.append(what)
        if decision["seen"] == 1:
            ctx.log(f"{what} on {page.url}")
        return True
    if kind == "unknown":
        return False
    ctx.notice(
        f"overlay-stuck-{key}", f"A dialog could not be closed: {decision['purpose'] or kind}",
        f"«{_quote(overlay)}» covers the page, and neither its buttons, Escape nor a click outside closed it. Pages "
        "were tested behind it, so audits and screenshots may describe the dialog instead of the page. If it is "
        "expected in tests, add a `click` step that closes it to the sign-in steps or a scenario.", url=page.url,
    )
    return False


async def _open_on_load(page: Page, ctx: RunContext, overlay: dict[str, Any], key: str) -> None:
    """A dialog LeanQA cannot name, open as soon as an address loads (a shop's "Your cart is empty" on the home
    page): once per run, an info issue and a notice, since it changes the page for the next step of every
    scenario that opens it. It is left open: it may be what the address is for."""
    if ctx.overlays.get(key, {}).get("reported_on_load"):
        return
    ctx.overlays[key]["reported_on_load"] = True
    text = _quote(overlay, 300)
    ctx.log(f"a dialog is open when {page.url} loads: «{_quote(overlay, 80)}»; left open", "warning")
    ctx.notice(f"overlay-on-load-{key}", "A dialog is open as soon as the page loads",
               f"«{text}» covers {page.url} right after it loads, so the next step of every scenario that opens it "
               "starts with that dialog on top. If it is not meant to open there, it is a bug; if it is, add a step "
               "that closes it.", url=page.url, level="attention")
    await ctx.add_issue(
        "overlay", "info", "A dialog is open when the page loads",
        f"«{text}» covers about {int(overlay.get('share', 0) * 100)}% of the screen as soon as {page.url} loads. "
        "LeanQA left it open (it may be what the address opens); steps after it act with it on top.",
        page=page, highlight=overlay.get("selector") or None,
        details={"overlay_kind": "unknown", "text": overlay.get("text"), "on_load": True},
        fingerprint=f"overlay|on-load|{key}",
    )


async def _report_first_sighting(page: Page, ctx: RunContext, overlay: dict[str, Any], decision: dict[str, Any]) -> None:
    kind = decision["kind"]
    if kind in ("signin", "unknown"):
        return
    severity = "medium" if kind == "error" else "info"
    title = ("The page shows an error in a dialog" if kind == "error"
             else f"A dialog covers the page: {decision['purpose'] or kind}")
    buttons = ", ".join(f"«{b.get('text') or b.get('aria')}»" for b in overlay.get("buttons") or [] if b.get("text") or b.get("aria"))
    await ctx.add_issue(
        "overlay", severity, title,
        f"«{_quote(overlay, 400)}»\n\nButtons: {buttons or 'none'}. It covers about {int(overlay.get('share', 0) * 100)}% "
        f"of the screen. Recognised {'by a text model' if decision['source'] == 'model' else 'from its words'}; "
        "LeanQA closes it on every page so the content underneath can be tested.",
        page=page, highlight=overlay.get("selector") or None,
        details={"overlay_kind": kind, "text": overlay.get("text"), "source": decision["source"]},
        fingerprint=f"overlay|{kind}|{fingerprint(overlay)}",
    )


async def _ask_model(page: Page, ctx: RunContext, overlay: dict[str, Any], decision: dict[str, Any]) -> None:
    ai = ctx.ai
    asked = sum(1 for d in ctx.overlays.values() if d.get("source") == "model")
    if ai is None or ctx.settings.ai_mode == "off" or not ai.can_ask_text(ctx.run_id) or \
            asked >= MAX_MODEL_QUESTIONS:
        shot = await ctx.screenshot(page, "overlay", overlay.get("selector") or None)
        reason = ("no text model is configured" if ai is None or not ai.can_ask_text(ctx.run_id)
                  else "the run already asked about several dialogs")
        ctx.notice(
            "overlay-unknown", "A dialog covered the page and LeanQA could not tell what it is",
            f"«{_quote(overlay)}». It was not recognised from its words, and {reason}, so LeanQA only pressed "
            "Escape and went on; content behind it may not have been tested. For better accuracy, add a cheap text "
            "model in Settings → AI (for example gemini-3.5-flash-lite, or a free local Ollama model).",
            needs_model="text", url=page.url, screenshot=shot,
        )
        return
    buttons = "\n".join(f"{i}) {b.get('text') or ''} {('[' + b['aria'] + ']') if b.get('aria') else ''}".strip()
                        for i, b in enumerate(overlay.get("buttons") or []))
    prompt = (
        "During an automated test of a web app, this dialog appeared on top of the page.\n"
        f"Text: {overlay.get('text', '')[:400]}\nInput fields: {overlay.get('inputs', 0)}\nButtons:\n{buttons or '(none)'}\n"
        "What is it, and which button closes it WITHOUT side effects (no purchase, deletion, subscription, install, "
        "sign-out or permission grant)? Answer with JSON only: "
        '{"kind": "install|cookies|notifications|update|newsletter|error|tour|promo|rating|signin|confirm|info", '
        '"purpose": "<at most 8 words>", "dismiss": <button number or null>}'
    )
    count = len(overlay.get("buttons") or [])
    answer = await ai.ask_json(
        "classify_overlay", prompt, run_id=ctx.run_id, project_id=ctx.project["id"], max_tokens=80,
        accept=lambda v: isinstance(v, dict) and isinstance(v.get("kind"), str)
        and (v.get("dismiss") is None or (isinstance(v.get("dismiss"), int) and 0 <= v["dismiss"] < count)),
    )
    if answer is None:
        ctx.notice(
            "overlay-unknown", "A dialog covered the page and LeanQA could not tell what it is",
            f"«{_quote(overlay)}». The text model gave no usable answer ({ai.explain_failure(ctx.run_id)}), so LeanQA "
            "only pressed Escape. A stronger text model in Settings → AI would decide such dialogs.",
            needs_model="text", url=page.url,
        )
        return
    kind = answer["kind"] if answer["kind"] in PURPOSE or answer["kind"] == "info" else "info"
    decision.update(kind=kind, purpose=str(answer.get("purpose") or PURPOSE.get(kind, ""))[:80], source="model")
    dismiss = answer.get("dismiss")
    if isinstance(dismiss, int):
        label = (overlay["buttons"][dismiss].get("text") or "")
        decision["dismiss"] = None if NEVER_CLICK.search(label) else dismiss


async def _close(page: Page, overlay: dict[str, Any], dismiss: int | None) -> str:
    """Close the dialog; returns how ("clicking «Not now»", "pressing Escape", ...) or "" when it stayed."""
    buttons = overlay.get("buttons") or []
    if dismiss is not None and dismiss < len(buttons):
        try:
            await human.click(page, page.locator(buttons[dismiss]["selector"]).first, None, timeout=3000)
            if await _gone(page, overlay):
                label = _button_label(overlay, dismiss)
                return f"clicking «{label}»" if label else "clicking its close button"
        except Exception:
            pass
    if await _press_escape(page, overlay):
        return "pressing Escape"
    if overlay.get("how") == "backdrop":  # a click outside the dialog, on its backdrop
        try:
            await page.mouse.click(4, 4)
            if await _gone(page, overlay):
                return "clicking outside it"
        except Exception:
            pass
    return ""


async def _press_escape(page: Page, overlay: dict[str, Any]) -> bool:
    try:
        await page.keyboard.press("Escape")
    except Exception:
        return False
    return await _gone(page, overlay)


async def _gone(page: Page, overlay: dict[str, Any]) -> bool:
    await page.wait_for_timeout(400)  # closing animations
    key = fingerprint(overlay)
    return all(fingerprint(o) != key for o in await probe(page))


def _quote(overlay: dict[str, Any], limit: int = 160) -> str:
    text = (overlay.get("text") or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _button_label(overlay: dict[str, Any], index: int | None) -> str:
    buttons = overlay.get("buttons") or []
    if index is None or index >= len(buttons):
        return ""
    return (buttons[index].get("text") or buttons[index].get("aria") or "").strip()
