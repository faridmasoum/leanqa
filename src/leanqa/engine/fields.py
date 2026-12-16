"""Filling one field the way a person does: type, watch what the page does, wait for it, and choose a suggestion when
the field offers some.

Many fields are not plain text boxes: a city or a product field searches the server as you type and only accepts a
value picked from its list (it stores an id next to it); a country select loads its states; a select drawn by a
library (select2/selectWoo, Choices, ...) hides the real ``<select>``. Writing the text and moving on leaves such a
form invalid, and the test then blames the app. Here every field is bracketed: the requests it starts are waited for
(``netwatch``), the list that appears is found (``js.SUGGESTIONS``), and its first real entry is clicked. What a field
turned out to be is remembered per project, so known plain fields cost nothing on the next run. No model is asked.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Locator, Page

from . import human, js
from .netwatch import Activity, NetWatch, describe

FIELD_WAIT_MS = 5000  # default of the field_wait_ms setting: the longest one field waits for its requests
GRACE_PROBE_MS = 400  # a field never seen before: how long a request (or a list) may take to start after typing
GRACE_WIDGET_MS = 700  # a field that says it suggests: its debounce can be longer
GRACE_PLAIN_MS = 60  # a field known to be plain
MAX_QUERIES = 4  # different texts tried before a suggesting field is given up
TYPED = ("text", "search", "email", "tel", "url", "input")  # types typed key by key (others take fill())
SEED = {"ar": "\u0645\u062d\u0645\u062f",  # "Muhammad" in Arabic: a common first word
        "ru": "санкт", "de": "berlin", "fr": "paris", "es": "san"}
SEED_DEFAULT = "san"


@dataclass
class Outcome:
    kind: str = "plain"  # plain | waited | picked | no_results | failed
    picked: str = ""  # the text of the suggestion chosen
    query: str = ""  # the text that brought it
    requests: list[str] = field(default_factory=list)
    note: str = ""

    def describe(self) -> str:
        if self.kind == "picked":
            return f"chose “{self.picked}” from its suggestions" + (f" (searched “{self.query}”)" if self.query else "")
        if self.kind == "no_results":
            return "offered no suggestion to choose" + (f" ({self.note})" if self.note else "")
        if self.kind == "waited" and self.requests:
            return f"waited for {describe(Activity(started=len(self.requests), urls=self.requests))}"
        return ""


# --- memory ------------------------------------------------------------------------------------------------------
def _ident(info: dict[str, Any], hint: dict[str, Any] | None) -> str:
    hint = hint or {}
    name = hint.get("name") or hint.get("label") or hint.get("placeholder") or hint.get("selector") or ""
    return re.sub(r"\d+", "#", str(name).lower())[:80]


def _key(ctx: Any, page: Page, ident: str) -> str | None:
    if ctx is None or not ident:
        return None
    try:
        from .context import url_key

        path = url_key(page.url).split("?")[0]
        return f"field|{ctx.project['id']}|{path}|{ident}"
    except Exception:
        return None


def _recall(ctx: Any, key: str | None) -> dict[str, Any]:
    if key is None:
        return {}
    cache = getattr(ctx, "_field_kinds", None)
    if cache is None:
        cache = {}
        try:
            ctx._field_kinds = cache
        except Exception:
            pass
    if key in cache:
        return cache[key]
    try:
        row = ctx.db.one("SELECT value FROM kv WHERE key = ?", [key])
        cache[key] = json.loads(row["value"]) if row else {}
    except Exception:
        cache[key] = {}
    return cache[key]


def _remember(ctx: Any, key: str | None, **facts: Any) -> None:
    if key is None:
        return
    known = dict(_recall(ctx, key))
    if all(known.get(k) == v for k, v in facts.items()):
        return
    known.update(facts)
    try:
        ctx._field_kinds[key] = known
    except Exception:
        pass
    try:
        ctx.db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", [key, json.dumps(known)])
    except Exception:
        pass


def wait_ms(ctx: Any) -> int:
    try:
        return int(ctx.option("field_wait_ms", FIELD_WAIT_MS)) if ctx is not None else FIELD_WAIT_MS
    except Exception:
        return FIELD_WAIT_MS


def _log(ctx: Any, text: str) -> None:
    if ctx is not None:
        try:
            ctx.log(text)
        except Exception:
            pass


# --- typing ------------------------------------------------------------------------------------------------------
async def _type(locator: Locator, value: str, info: dict[str, Any], timeout: int) -> None:
    """Text fields get real key presses (search-as-you-type code often listens to keydown/keyup, which fill() does
    not send): a short value is typed whole, a long one is set and its last character typed."""
    if not value or info.get("type") not in TYPED:
        await locator.fill(value, timeout=timeout)
        return
    if info.get("widget") and len(value) <= 24:
        await locator.fill("", timeout=timeout)
        await locator.press_sequentially(value, delay=35, timeout=max(timeout, 60 * len(value)))
        return
    await locator.fill(value[:-1], timeout=timeout)
    await locator.press_sequentially(value[-1], timeout=timeout)


async def _suggestions(locator: Locator, info: dict[str, Any], *, stop: bool = False) -> dict[str, Any]:
    try:
        return await locator.evaluate(js.SUGGESTIONS, {"popup": info.get("popup") or "", "stop": stop}, timeout=2000) \
            or {}
    except Exception:
        return {}


async def _state(locator: Locator) -> str:
    try:
        return await locator.evaluate(js.FIELD_STATE, timeout=1500)
    except Exception:
        return ""


async def _quiet(page: Page, quiet: int = 150, cap: int = 900) -> None:
    try:
        await page.evaluate(js.DOM_QUIET, {"quiet": quiet, "max": cap})
    except Exception:
        pass


async def _look(page: Page, locator: Locator, info: dict[str, Any], net: NetWatch, mark: int, grace: int,
                wait: int) -> tuple[Activity, dict[str, Any]]:
    """After typing: wait for the requests it started, then for the list to render; while the list still says it
    is searching, keep waiting (within ``wait``)."""
    activity = await net.settle(mark, grace_ms=grace, timeout_ms=wait)
    if activity.started:
        await _quiet(page)
    found = await _suggestions(locator, info)
    loop_left = wait
    while found.get("loading") and not found.get("min") and loop_left > 0:
        more = await net.settle(net.mark(), grace_ms=300, timeout_ms=loop_left)
        loop_left -= 600
        await _quiet(page)
        found = await _suggestions(locator, info)
        activity.started += more.started
        activity.urls += more.urls
    return activity, found


ACTIVE_OPTION = """(field) => {
  if (field.getAttribute('aria-activedescendant')) return true;
  const active = document.activeElement;
  if (active && active !== field && active.matches('[role=option], li, [role=menuitem]')) return true;
  const ids = (field.getAttribute('aria-controls') || field.getAttribute('aria-owns') || '').split(/\\s+/)
    .filter(Boolean);
  const lists = ids.map(id => document.getElementById(id)).filter(Boolean);
  if (!lists.length) lists.push(document);
  return lists.some(list => [...list.querySelectorAll('[role=option], li')].some(o => o.offsetParent !== null && (
    o.getAttribute('aria-selected') === 'true' || o.getAttribute('data-highlighted') !== null ||
    /(^|[\\s_-])(active|highlight\\w*|focus\\w*|selected|hover\\w*)($|[\\s_-])/i.test(o.className || ''))));
}"""


async def _pick(page: Page, locator: Locator, info: dict[str, Any], found: dict[str, Any], ctx: Any,
                net: NetWatch, wait: int, *, field_el: Locator | None = None) -> str:
    """Click the first real suggestion (the next one if that changed nothing). Returns its text, '' when none took."""
    target = field_el or locator
    before = await _state(target)
    for item in found.get("items", [])[:2]:
        mark = net.mark()
        try:
            await human.click(page, page.locator(item["selector"]).first, ctx, timeout=2500, no_wait_after=True)
        except Exception:
            continue
        await net.settle(mark, grace_ms=250, timeout_ms=wait)  # choosing often loads what depends on it
        await _quiet(page, 120, 700)
        if await _state(target) != before:
            return item["text"] or "an entry"
        found = await _suggestions(locator, info)  # the list may have been redrawn
    if found.get("items") and (info.get("widget") in ("combobox", "suggest") or found.get("expanded")):
        # The library handles the keyboard itself: the first entry and Enter, as a person would.
        # Enter only once an entry is really highlighted: in a field whose list ignores the keyboard, Enter
        # submits the form, which the scenario did not ask for.
        try:
            await locator.press("ArrowDown", timeout=1000)
            if not await locator.evaluate(ACTIVE_OPTION, timeout=1000):
                return ""
            await locator.press("Enter", timeout=1000)
        except Exception:
            return ""
        await net.settle(net.mark(), grace_ms=250, timeout_ms=wait)
        if await _state(target) != before:
            return found["items"][0]["text"] or "an entry"
    return ""


async def _dismiss(page: Page, locator: Locator, info: dict[str, Any]) -> None:
    """Close a suggestion list left open (it would cover the next field or the submit button), as a person does:
    leave the field, and if the list stays, click an empty spot of the form. Never Escape: it closes dialogs."""
    def shown(found: dict[str, Any]) -> bool:  # entries, or a list that only says "no results" / "searching"
        return bool(found.get("items") or found.get("empty") or found.get("loading"))

    if not shown(await _suggestions(locator, info)):
        return
    try:
        await locator.evaluate("(e) => e.blur()", timeout=1000)
    except Exception:
        pass
    await _quiet(page, 100, 500)
    if not shown(await _suggestions(locator, info)):
        return
    try:
        spot = await locator.evaluate(js.NEUTRAL_POINT, timeout=1000)
        if spot:
            await page.mouse.click(spot["x"], spot["y"])
            await _quiet(page, 100, 500)
    except Exception:
        pass


def _queries(value: str, info: dict[str, Any], known: dict[str, Any], project: str | None, minimum: int = 0) -> list[str]:
    lang = (info.get("lang") or "")[:2]
    seed = SEED.get(lang, SEED_DEFAULT)
    out = [known.get("query") or "", value, project or "", value[:3] if len(value) > 3 else "", seed[:3], seed[:1]]
    if minimum:
        base = value if len(value) >= minimum else seed
        out = [base[:max(minimum, 3)]] + out
    seen: list[str] = []
    for q in out:
        q = (q or "").strip()
        if q and q not in seen and (not minimum or len(q) >= minimum):
            seen.append(q)
    return seen[:MAX_QUERIES + 1]


# --- the entry points ---------------------------------------------------------------------------------------------
async def smart_fill(page: Page, locator: Locator, value: str, *, ctx: Any = None, hint: dict[str, Any] | None = None,
                     pick: bool = True, project_value: str | None = None, explore: bool = True,
                     leave_for: str = "", close: bool = True, timeout: int = 2000) -> Outcome:
    """Write ``value`` into a text field and deal with what the page does about it.

    ``pick``: choose a suggestion when the field offers some (off for values that are meant to be wrong, and for a
    scenario whose next step clicks the suggestion itself). ``hint``: the field's descriptor from ``js.FORMS``
    (name, label), used to remember the field. ``explore``: when the value finds nothing, search other texts (off
    for a scenario's own value). ``leave_for``: the text of what the next step clicks; when it is one of the
    suggestions, the choice is left to that step. ``close``: close a list left open when nothing is chosen (off when
    the next step works with it). Raises what ``fill`` raises when the field refuses the value."""
    net = NetWatch.of(page)
    wait = wait_ms(ctx)
    try:
        info = await locator.evaluate(js.FIELD_WIDGET, timeout=timeout) or {}
    except Exception:
        info = {}
    key = _key(ctx, page, _ident(info, hint))
    known = _recall(ctx, key)

    if info.get("widget") == "datalist" and info.get("options") and pick:
        choices = info["options"]
        choice = next((c for c in choices if value and value.lower() in c.lower()), choices[0])
        await locator.fill(choice, timeout=timeout)
        await net.settle(net.mark(), grace_ms=GRACE_PLAIN_MS, timeout_ms=wait)
        return Outcome("picked", picked=choice[:60])

    suggests = bool(info.get("widget")) or known.get("kind") == "suggest"
    if known.get("kind") == "plain" and not suggests:
        grace = GRACE_PLAIN_MS
    else:
        grace = GRACE_WIDGET_MS if suggests else GRACE_PROBE_MS
    try:
        await page.evaluate(js.SUGGEST_WATCH)
    except Exception:
        pass
    first = (known.get("query") if pick and known.get("kind") == "suggest" else "") or value
    mark = net.mark()
    await _type(locator, first, info, timeout)
    activity, found = await _look(page, locator, info, net, mark, grace, wait)
    requests = list(activity.urls)

    # Only text-like fields suggest (a password strength list next to a password field is not a list to pick from).
    textual = info.get("type") in TYPED
    offers = textual and (bool(found.get("items")) or found.get("empty") or found.get("loading"))
    if not (suggests or offers):
        await _suggestions(locator, info, stop=True)
        if activity.started:
            _remember(ctx, key, kind="reacts")
            return Outcome("waited", requests=requests)
        if known.get("kind") != "reacts":
            _remember(ctx, key, kind="plain")
        return Outcome("plain")

    wanted = leave_for.strip().lower()
    if wanted and any(wanted in (i.get("text") or "").lower() or (i.get("text") or "").lower() in wanted
                      for i in found.get("items", []) if i.get("text")):
        pick, close = False, False  # the scenario clicks the suggestion itself
    if not pick:
        if close:
            await _dismiss(page, locator, info)
        await _suggestions(locator, info, stop=True)
        return Outcome("waited", requests=requests)

    # Other texts are tried only for a field that is clearly a suggesting one, never for a list that merely
    # appeared next to it.
    sure = suggests or found.get("empty") or found.get("source") in ("aria", "library", "listbox")
    tried = [first]
    query = first
    while True:
        if found.get("items"):
            chosen = await _pick(page, locator, info, found, ctx, net, wait)
            if chosen:
                await _suggestions(locator, info, stop=True)
                _remember(ctx, key, kind="suggest", query=query)
                if query != value:
                    _log(ctx, f"“{(hint or {}).get('label') or (hint or {}).get('name') or 'a field'}” only suggests "
                              f"entries it knows: searched “{query}” and chose “{chosen}”")
                return Outcome("picked", picked=chosen, query=query if query != value else "", requests=requests)
        nxt = [q for q in _queries(value, info, known, project_value, int(found.get("min") or 0)) if q not in tried]
        if not explore or not sure or not nxt or len(tried) > MAX_QUERIES:
            break
        query = nxt[0]
        tried.append(query)
        try:
            await page.evaluate(js.SUGGEST_WATCH)
        except Exception:
            pass
        mark = net.mark()
        await _type(locator, query, dict(info, widget=info.get("widget") or "suggest"), timeout)
        activity, found = await _look(page, locator, info, net, mark, GRACE_WIDGET_MS, wait)
        requests += activity.urls

    if found.get("empty") or known.get("kind") == "suggest" or info.get("widget") in ("combobox", "suggest"):
        _remember(ctx, key, kind="suggest")
    # Nothing could be chosen: leave the original value, as a person who gave up would.
    if tried[-1] != value:
        try:
            await locator.fill(value, timeout=timeout)
        except Exception:
            pass
    if close:
        await _dismiss(page, locator, info)
    await _suggestions(locator, info, stop=True)
    note = "it answered “no results”" if found.get("empty") else ("it kept searching" if found.get("loading") else "")
    return Outcome("no_results", requests=requests, note=note)


async def choose_widget(page: Page, field_: dict[str, Any], *, ctx: Any = None, timeout: int = 2000) -> Outcome:
    """A ``<select>`` that a library hides and draws itself (select2/selectWoo, Choices, ...): open what it draws, wait
    for its options (an ajax select loads them, maybe after a search), click the first real one. Falls back to
    choosing on the hidden select with the events the library listens to."""
    net = NetWatch.of(page)
    wait = wait_ms(ctx)
    select = page.locator(field_["selector"]).first
    opener = page.locator(field_["opener"]).first if field_.get("opener") else None
    info = {"widget": field_.get("widget") or "select", "popup": "", "type": "select"}
    chosen = ""
    if opener is not None:
        try:
            await page.evaluate(js.SUGGEST_WATCH)
            mark = net.mark()
            await human.click(page, opener, ctx, timeout=timeout, no_wait_after=True)
            _activity, found = await _look(page, opener, info, net, mark, GRACE_WIDGET_MS, wait)
            search = page.locator("input:focus").first
            if not found.get("items") and await search.count():
                # An ajax select that searches first: type into its search box like any suggesting field.
                try:
                    lang = await page.evaluate("() => (document.documentElement.lang || '').toLowerCase()")
                except Exception:
                    lang = ""
                seed = SEED.get(lang[:2], SEED_DEFAULT)
                for query in [seed[:max(int(found.get("min") or 0), 3)], seed[:1]]:
                    await page.evaluate(js.SUGGEST_WATCH)
                    mark = net.mark()
                    await search.fill("", timeout=timeout)
                    await search.press_sequentially(query, delay=35, timeout=timeout)
                    _activity, found = await _look(page, search, info, net, mark, GRACE_WIDGET_MS, wait)
                    if found.get("items"):
                        break
            if found.get("items"):
                chosen = await _pick(page, opener, info, found, ctx, net, wait, field_el=select)
            await _suggestions(opener, info, stop=True)
        except Exception:
            chosen = ""
    if not chosen:
        try:
            chosen = await select.evaluate(js.SELECT_CHOICE, timeout=timeout)
        except Exception:
            chosen = ""
    if not chosen:
        mark = net.mark()
        try:
            chosen = await select.evaluate(js.SET_SELECT, timeout=timeout)
        except Exception:
            chosen = ""
        await net.settle(mark, grace_ms=150, timeout_ms=wait)
        if opener is not None:
            try:  # a list left open would cover the next field; Escape could close the dialog that holds the form
                await page.evaluate("() => document.activeElement && document.activeElement.blur && "
                                    "document.activeElement.blur()")
            except Exception:
                pass
    return Outcome("picked" if chosen else "no_results", picked=chosen)


async def after_change(page: Page, mark: int, ctx: Any = None, *, grace_ms: int = 150) -> Activity:
    """After choosing an option or ticking a box: wait only when it started requests (a country loading its states)."""
    activity = await NetWatch.of(page).settle(mark, grace_ms=grace_ms, timeout_ms=wait_ms(ctx))
    if activity.started:
        await _quiet(page, 120, 800)
    return activity


__all__ = ["smart_fill", "choose_widget", "after_change", "Outcome", "wait_ms", "FIELD_WAIT_MS"]
