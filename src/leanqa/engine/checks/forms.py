"""Form robustness checks: empty, invalid, hostile, repeated and valid submissions, field by field.

These submit data to the application under test, so the runner asks for permission first and
forms that look destructive (delete, pay, send a code, ...) are skipped unless the project allows them.

A form can be a ``<form>`` element or a group of fields with a button (single-page apps often have no form element),
on the page or inside a dialog that a click opened; a dialog's form is reached again by repeating those clicks.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Page

from .. import fields, human, js, overlays, testdata
from ..context import RunContext, url_key
from ..netwatch import NetWatch
from ..testdata import TestData
from .monitor import PageMonitor

XSS_PAYLOAD = '"><img src="data:image/x-leanqa," onerror="window.__leanqa&&window.__leanqa.xss++">'
UNICODE_TEXT = "Zoë 测试 שלום 😀 ｆｕｌｌ"
LONG_TEXT = "A" * 5000
SETTLE_MS = 1200
SUBMIT_WAIT_MS = 5000  # the longest a submission waits for requests still in flight, before and after it
MAX_FIELD_CHECKS = 12  # submissions per form for the field-by-field validation checks (at most)
RESCANS = 2  # filling can add fields or options (a country loads its states): the form is read again this often
MAX_STEPS = 4  # a form that turns into the next step after a valid submission is followed this far
FORM_WAIT_BUDGET_S = 150  # the longest one form may wait for the app's rate limit before it is left half-tested
RATE_WINDOW_S = 60  # an exhausted limit (X-RateLimit-Remaining: 0) is assumed to reset after this (Laravel: a minute)


# --- values ------------------------------------------------------------------------------------------------------
# Kept for callers that have no run: English values within the field's own rules. Runs use engine.testdata with the
# app's language and the validation rules read from the project's code.
_DEFAULT = TestData("en_US")


def _valid_value(field: dict[str, Any]) -> str | None:
    return _DEFAULT.valid(field)


def _invalid_value(field: dict[str, Any]) -> str | None:
    return _DEFAULT.invalid(field)


def _hostile(gen: TestData):
    def choose(field: dict[str, Any]) -> str | None:
        if field["type"] in ("text", "search", "textarea"):
            return XSS_PAYLOAD + " " + UNICODE_TEXT
        return gen.valid(field)
    return choose


def violations(field: dict[str, Any]) -> list[tuple[str, str]]:
    """Values that break one rule the field states (or obviously implies): ``(what, value)``."""
    return _DEFAULT.violations(field)


async def _generator(page: Page, ctx: RunContext) -> TestData:
    return testdata.for_run(ctx, await testdata.page_locale(page, ctx))


def _project_value(ctx: RunContext, field: dict[str, Any]) -> str | None:
    """Test data from the project's settings: ``form_values`` maps a word of a field's name or label to a value."""
    values = ctx.project_settings.get("form_values") or {}
    if not isinstance(values, dict):
        return None
    hint = TestData.words(field).lower()
    for word, value in values.items():
        if word and str(word).lower() in hint:
            return str(value)
    return None


# --- filling and submitting ----------------------------------------------------------------------------------------
# The first real choice of a <select>: enabled, with a value, and not a "Select…" / "-- choose --" placeholder.
FIRST_CHOICE = r"""(s) => {
  const placeholder = /^\s*(--|—|-|\.\.\.|…|select|choose|pick|please|none|seleccion|wähle|choisir)/i;
  const options = [...s.options];
  let i = options.findIndex((o) => !o.disabled && o.value !== "" && !placeholder.test(o.text));
  if (i < 0) i = options.findIndex((o) => !o.disabled && o.value !== "");
  return i;
}"""


async def _choose(locator: Any, field: dict[str, Any]) -> bool:
    """Pick the first real option of a <select> (no model needed). ``True`` when one was selected."""
    try:
        index = await locator.evaluate(FIRST_CHOICE, timeout=2000)
    except Exception:
        index = 1 if field.get("options", 0) > 1 else -1
    if not isinstance(index, int) or index < 0:
        return False
    await locator.select_option(index=index, timeout=2000)
    return True


async def _fill(page: Page, form: dict[str, Any], chooser, override: dict[str, str] | None = None,
                ctx: RunContext | None = None, *, pick: bool = True, override_pick: bool = True) -> list[str]:
    """Fill every field like a person: type, wait for the requests the field starts, choose from the suggestions a
    field offers, and read the form again when filling added fields or options. ``pick`` is off for values meant to
    be wrong (they are typed and waited for, never replaced by a suggestion). Returns the names of fields that only
    accept a suggestion and offered none."""
    radio_groups: set[str] = set()
    unmatched: list[str] = []
    done: dict[str, int] = {}  # selector -> options it had when filled
    net = NetWatch.of(page)
    start = net.mark()
    todo = form["fields"]
    for round_ in range(RESCANS + 1):
        for field in todo:
            selector = field["selector"]
            if selector in done and (field["tag"] != "select" or done[selector] == field.get("options")):
                continue
            done[selector] = field.get("options", 0)
            locator = page.locator(selector).first
            mark = net.mark()
            try:
                if override is not None and selector in override:
                    if field["tag"] == "select":
                        await _choose(locator, field)
                        await fields.after_change(page, mark, ctx)
                    else:
                        await fields.smart_fill(page, locator, override[selector], ctx=ctx, hint=field,
                                                pick=override_pick)
                elif field.get("opener"):  # a <select> a library draws (select2, selectWoo, Choices, ...)
                    await fields.choose_widget(page, field, ctx=ctx)
                elif field["type"] == "radio":
                    group = field.get("name") or selector
                    if group not in radio_groups:  # the first choice of each group, not every radio in turn
                        radio_groups.add(group)
                        await locator.check(timeout=2000)
                        await fields.after_change(page, mark, ctx, grace_ms=100)
                elif field["type"] == "checkbox":
                    await locator.check(timeout=2000)
                    await fields.after_change(page, mark, ctx, grace_ms=100)
                elif field["tag"] == "select":
                    await _choose(locator, field)
                    await fields.after_change(page, mark, ctx)
                else:
                    value = chooser(field)
                    if value is not None:
                        project = _project_value(ctx, field) if ctx is not None else None
                        outcome = await fields.smart_fill(page, locator, value, ctx=ctx, hint=field, pick=pick,
                                                          project_value=project)
                        if outcome.kind == "no_results":
                            unmatched.append(field["label"] or field["placeholder"] or field["name"] or field["type"])
            except Exception:
                continue  # e.g. a number input refusing letters: the browser already validates it
        if round_ == RESCANS:
            break
        changed = net.since(start).started or any(f["tag"] == "select" or f.get("widget") for f in todo)
        if not changed:
            break
        fresh = await _fields_of(page, form)
        if not fresh:
            break
        todo = [f for f in fresh if f["selector"] not in done
                or (f["tag"] == "select" and done[f["selector"]] != f.get("options"))]
        form["fields"] = fresh  # what the form holds now (a state select that became a text field, ...)
        if not todo:
            break
    return unmatched


async def _fields_of(page: Page, form: dict[str, Any]) -> list[dict[str, Any]]:
    """The fields of an already found form as they are now, without renumbering the page's forms."""
    try:
        found = await page.evaluate(js.FORMS, {"fieldsOf": form["selector"]})
        return found[0]["fields"] if found else []
    except Exception:
        return []


async def _submit(page: Page, form: dict[str, Any], *, double: bool = False) -> bool:
    """Submit; ``False`` when the form's own button is disabled (it refuses the input, a correct reaction)."""
    net = NetWatch.of(page)
    await net.idle(SUBMIT_WAIT_MS)  # an answer still on its way (a check that the name is free, a list loading)
    if form["submit"]:
        button = page.locator(form["submit"]).first
        try:
            if await button.is_disabled(timeout=1000):
                return False
        except Exception:
            pass
        if double:
            await human.dblclick(page, button, None, timeout=3000, no_wait_after=True)
        else:
            await human.click(page, button, None, timeout=3000, no_wait_after=True)
    else:
        await page.locator(form["fields"][0]["selector"]).first.press("Enter")
    await page.wait_for_timeout(SETTLE_MS)
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=5000)
    except Exception:
        pass
    if net.busy():  # a slow submission: judge it on its answer, not before it arrives
        await net.idle(SUBMIT_WAIT_MS)
    return True


async def _dialog_root(page: Page) -> str | None:
    """The selector of the open dialog that holds fields."""
    for overlay in await overlays.probe(page):
        if overlay.get("inputs"):
            return overlay.get("selector")
    return None


async def _forms(page: Page, root: str | None = None) -> list[dict[str, Any]]:
    try:
        return await page.evaluate(js.FORMS, {"root": root} if root else {})
    except Exception:
        return []


async def _open(page: Page, url: str, index: int, ctx: RunContext,
                opener: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    await ctx.pause()  # each attempt submits to the app: one at a time, at the run's pace
    if opener:
        from .. import interact

        if not await interact.open_by(page, ctx, url, opener):
            return None
        root = await _dialog_root(page)
        if root is None:
            return None
        forms = await _forms(page, root)
    else:
        forms = await _load_forms(page, ctx, url)
    return next((form for form in forms if form["index"] == index), None)


# A goal that asks for any of these wants forms typed into; one that does not is read-only (round 14: "confirm the
# menu loads and the cart shows it" was asked for permission to submit test data into forms).
GOAL_WANTS_FORMS = re.compile(r"\bforms?\b|validation|xss|inject|sanitiz|input|submit|\bfill|\btype\b|\benter\b|"
                              r"contact|sign[ -]?up|register|message|chat|comment|review|subscribe|newsletter|book|"
                              r"search|edit|create|post\b|upload|check ?out|pay", re.I)


def read_only_goal(ctx: RunContext) -> bool:
    """The run has a goal, and nothing in it or in its checks asks for forms to be filled. A goal that says to
    submit nothing ("Do NOT submit any form", "read-only") is read-only whatever else it names."""
    from ...scenarios.intent import read_goal, without_negated

    goal = str(ctx.options.get("goal") or "")
    if ctx.options.get("no_forms") or read_goal(goal)["read_only"]:
        return True  # "contact" in "Public storefront: home, contact. Do NOT submit any form" is a page, not a form
    return (bool(goal) and not GOAL_WANTS_FORMS.search(without_negated(goal))
            and "forms" not in (ctx.scope.get("checks") or []))


async def forms_allowed(ctx: RunContext, *, asked_for: bool = False) -> bool:
    """May test data be typed into forms? Asked once per run. ``asked_for``: a fuzz_forms step the run was given;
    otherwise (a form met while clicking) a read-only goal answers no without asking anyone."""
    if ctx.forms_allowed is None and not asked_for and read_only_goal(ctx):
        ctx.forms_allowed = False
        ctx.log("forms are left alone: the goal does not ask for forms to be filled, so nobody is asked "
                "for permission to submit test data")
    if ctx.forms_allowed is None:
        ctx.forms_allowed = await ctx.ask_permission(
            "submit_forms", f"Submit test data (empty, invalid and unusual values) into forms on {ctx.base_url}"
        )
    return bool(ctx.forms_allowed)


def _signature(url: str, form: dict[str, Any]) -> str:
    return f"{form['action'] or url_key(url)}|{form['method']}|{','.join(f['name'] or f['type'] for f in form['fields'])}"


# Forms that edit what identifies the app or an account, or its settings: submitting test data there breaks the
# next runs (a shop whose address became "97556petersonburgssuite985" answers 404 from then on).
# A sign-up form's username or password is a new account, not an edit: those are protected by the page rule only.
PROTECTED_FIELDS = re.compile(r"\b(slug|sub-?domain|custom[ _-]?domain|domain[ _-]?name|handle|tenant|store[ _-]?url|"
                              r"shop[ _-]?url|permalink|api[ _-]?(key|token)|webhook|current[ _-]?password)\b|"
                              r"_slug\b|^slug", re.I)
PROTECTED_PAGES = re.compile(r"settings|profile|account|preferences|billing|company|tenant|organi[sz]ation|"
                             r"workspace|team|store[- ]setup|shop[- ]setup|integrations?|api[- ]keys?", re.I)
PROTECTED_HEADINGS = re.compile(r"\bsettings\b|\bpreferences\b|(edit|your|my) profile|account (details|settings)|"
                                r"\bbilling\b|shop (details|address)|store (details|address)", re.I)


def _protected(ctx: RunContext, form: dict[str, Any], url: str) -> str:
    """Why a form is not submitted under forms.protect ("" when it may be)."""
    spec = ctx.spec.forms if ctx.spec is not None else None
    if spec is not None and not spec.protect:
        return ""
    if form.get("method") == "get" or form.get("search"):
        return ""  # a search or filter changes nothing
    extra_fields = [re.compile(p, re.I) for p in (spec.protect_fields if spec else [])]
    extra_pages = [re.compile(p, re.I) for p in (spec.protect_paths if spec else [])]
    for field in form.get("fields") or []:
        words = " ".join(str(field.get(k) or "") for k in ("name", "label", "placeholder", "id"))
        if PROTECTED_FIELDS.search(words) or any(p.search(words) for p in extra_fields):
            return (f"it edits an identifier or a setting (“{field.get('label') or field.get('name')}”), and test "
                    "data there would break the next runs (forms.protect; list the form in forms.protect: false to "
                    "test it on a throwaway database)")
    where = " ".join([urlsplit(url).path if url else "", urlsplit(form.get("action") or "").path])
    heading = form.get("heading") or ""
    if (PROTECTED_PAGES.search(where) or PROTECTED_HEADINGS.search(heading)
            or any(p.search(where) or p.search(heading) for p in extra_pages)):
        return ("it is on a settings or account page, and test data there would change the account the next runs "
                "use (forms.protect)")
    return ""


def _skip_reason(ctx: RunContext, form: dict[str, Any], url: str = "") -> str:
    action = str(form.get("action") or "")
    if action.startswith(("http://", "https://")) and not ctx.same_origin(action):
        from urllib.parse import urlsplit

        from ...projectfile import host_allowed

        host = urlsplit(action).hostname or ""
        if not host_allowed(host, ctx.spec.forms.hosts if ctx.spec is not None else []):
            return f"it sends its data to another host ({host}), and test data stays on this machine"
    if form["danger"] and not ctx.project_settings.get("allow_destructive"):
        return "it looks destructive (or sends a code by SMS or email)"
    if _is_signin(form):
        return "it is a sign-in form, and repeated wrong passwords can lock the account"
    return _protected(ctx, form, url)


# --- entry points ------------------------------------------------------------------------------------------------
async def fuzz_forms(page: Page, ctx: RunContext, monitor: PageMonitor, urls: list[str], max_forms: int = 8) -> int:
    """Exercise the forms found on ``urls``. Returns how many forms were tested."""
    tested = 0
    for url in urls:
        if tested >= max_forms:
            ctx.cover(url, "forms", "skipped", f"the limit of {max_forms} forms per step was reached")
            continue
        try:
            forms = await _load_forms(page, ctx, url)
        except Exception as exc:
            if "RunCancelled" in type(exc).__name__:
                raise
            reason = str(exc).splitlines()[0][:160]
            ctx.log(f"forms on {url} could not be read: {reason}", "warning")
            ctx.cover(url, "forms", "skipped", f"the page could not be opened: {reason}")
            continue
        if not forms:
            ctx.log(f"no form appeared on {url} this time (it had one when the page was mapped)")
            ctx.cover(url, "forms", "skipped", "no form appeared on the page this time")
        for form in forms:
            if tested >= max_forms:
                label = form["submit_text"] or form["action"] or f"form {form['index'] + 1}"
                ctx.cover(url, f"form “{label[:50]}”", "skipped", f"the limit of {max_forms} forms per step was "
                          "reached")
                continue
            signature = _signature(url, form)
            if signature in ctx.forms_tested:  # the same form repeated in a shared header/footer
                continue
            ctx.forms_tested.add(signature)
            label = form["submit_text"] or form["action"] or f"form {form['index'] + 1}"
            reason = _skip_reason(ctx, form, url)
            if reason:
                ctx.log(f"skipped form “{label}” on {url}: {reason}")
                ctx.cover(url, f"form “{label[:50]}”", "skipped", reason)
                continue
            await ctx.checkpoint()
            ctx.log(f"testing form “{label}” on {url}")
            await ctx.bar(page, step=f"testing form “{label[:60]}”")
            tested += 1
            await _guarded(page, ctx, monitor, url, form, label, None)
            ctx.cover(url, f"form “{label[:50]}”")
            ctx.cover(url, "forms")
            await monitor.flush()
    return tested


async def back_to_start(page: Page, ctx: RunContext, start: str) -> None:
    """Put the run back on the page the fuzz_forms step started on when the step ended on another one (it opens
    every page with a form, and a submitted form leaves its own page), so the steps after it find the page they
    were on. Called from a ``finally``: a cancelled run is left alone."""
    thrown = sys.exc_info()[1]
    if thrown is not None and "RunCancelled" in type(thrown).__name__:
        return
    if not start.startswith("http") or not ctx.same_origin(start):
        return
    try:
        here = page.url
    except Exception:
        return
    if url_key(here) == url_key(start):
        return
    from .. import interact

    ctx.log(f"fuzz_forms: back on {start} (the step ended on {here})")
    await interact.back_to(page, ctx, start)


async def _load_forms(page: Page, ctx: RunContext, url: str) -> list[dict[str, Any]]:
    """Open ``url`` and read its forms, giving a single-page app time to draw them (it may load data first)."""
    from ..crawler import settle

    if url_key(page.url) != url_key(url):
        await human.open_page(page, ctx, url)
    else:
        await page.goto(url, wait_until="domcontentloaded")  # a fresh form, not one left half filled
    await settle(page)
    await overlays.handle(page, ctx)
    root = ctx.scope.get("selector") or None  # the agent asked for one component: only its forms
    forms = await _forms(page, root)
    for _ in range(6):  # still on a loading screen: wait up to ~3 seconds more for the fields
        if forms:
            break
        await page.wait_for_timeout(500)
        forms = await _forms(page, root)
    return forms


async def test_dialog_forms(page: Page, ctx: RunContext, monitor: PageMonitor, url: str,
                            opener: list[dict[str, Any]]) -> int:
    """Test the form in a dialog that ``opener`` (the clicks from ``url``) opens. Returns how many were tested."""
    from .. import interact

    if not ctx.wants("forms"):
        return 0
    if not await forms_allowed(ctx):
        by = " → ".join(interact.describe(c) for c in opener)
        ctx.say_once("forms-declined", f"the form in the dialog opened by {by} on {url} was left alone: submitting "
                     "was not allowed (said once; the coverage lists each page)")
        ctx.cover(url, "forms", "skipped", f"a form in the dialog opened by {by} was left alone: permission to "
                  "submit test data into forms was not given")
        return 0
    if not await interact.open_by(page, ctx, url, opener):
        return 0
    root = await _dialog_root(page)
    if root is None:
        return 0
    tested = 0
    where = " → ".join(interact.describe(c) for c in opener)
    for form in await _forms(page, root):
        signature = _signature(url, form) + "|" + where
        if signature in ctx.forms_tested or form["search"]:
            continue
        ctx.forms_tested.add(signature)
        label = form["submit_text"] or f"form in the dialog of {where}"
        reason = _skip_reason(ctx, form, url)
        if reason:
            ctx.log(f"skipped form “{label}” in the dialog of {where}: {reason}")
            continue
        ctx.log(f"testing form “{label}” in the dialog opened by {where} on {url}")
        tested += 1
        await _guarded(page, ctx, monitor, url, form, label, opener)
        ctx.cover(url, f"form “{label[:50]}”")
        ctx.cover(url, "forms")  # a form behind a click is the page's form too
        await monitor.flush()
    return tested


async def _guarded(page: Page, ctx: RunContext, monitor: PageMonitor, url: str, form: dict[str, Any], label: str,
                   opener: list[dict[str, Any]] | None) -> None:
    ctx.testing_form = True  # the app refusing LeanQA's bad values (400, 422) is validation working, not a failure
    try:
        await _test_form(page, ctx, monitor, url, form, label, opener)
    except Exception as exc:  # one awkward form must not stop the others
        if "RunCancelled" in type(exc).__name__:
            raise
        ctx.log(f"form “{label}” on {url} could not be tested: {str(exc).splitlines()[0][:200]}", "warning")
    finally:
        ctx.testing_form = False


class Limits:
    """A form's share of the app's rate limit: where it submits, how long it waited, what it had to leave out."""

    def __init__(self) -> None:
        self.endpoint = ""
        self.waited = 0.0
        self.skipped = 0
        self.stopped = False
        self.throttled = 0  # submissions the app answered 429

    def learn(self, seen: dict[str, Any]) -> None:
        for submission in seen.get("submissions") or []:
            self.endpoint = self.endpoint or submission["endpoint"]
        if seen.get("throttled"):
            self.throttled += 1

    def unanswered(self, seen: dict[str, Any]) -> int:
        """Submissions that left the browser and whose answer it never read: a double click's second request
        replaces the first, which the app may have counted all the same."""
        if not self.endpoint:
            return 0
        sent = sum(1 for method, url in seen.get("requests") or []
                   if f"{method} {str(url).split('?')[0]}" == self.endpoint)
        answered = sum(1 for s in seen.get("submissions") or [] if s["endpoint"] == self.endpoint)
        return max(0, sent - answered)


async def _make_room(ctx: RunContext, monitor: PageMonitor, limits: Limits, label: str, need: int = 1) -> bool:
    """Before a submission: wait until the app's rate limit lets it through, within the form's waiting budget.
    ``need`` is how many requests the check sends (a double click: 2). ``False`` when the form must be left (its
    remaining checks would only collect 429 answers)."""
    if limits.stopped:
        limits.skipped += 1
        return False
    now = time.time()
    wait = ctx.throttled_until - now if ctx.throttled_until > ctx.form_started else 0.0
    known = monitor.rate_limits.get(limits.endpoint) if limits.endpoint else None
    if known and known["remaining"] < min(need, known["limit"] or need):
        # the next one (or the second of a double click) would be refused: wait for the window
        wait = max(wait, known["at"] + RATE_WINDOW_S - now)
        if known["remaining"] > 0:
            ctx.log(f"form “{label}”: the next check sends {need} requests and the app's limit leaves room for "
                    f"{known['remaining']:.0f}")
    if wait <= 0:
        return True
    if limits.waited + wait > FORM_WAIT_BUDGET_S:
        limits.stopped = True
        limits.skipped += 1
        return False
    ctx.log(f"form “{label}”: the app limits how often it may be sent; waiting {wait:.0f}s before the next check")
    limits.waited += wait
    while wait > 0:
        await ctx.checkpoint()
        step = min(wait, 0.5)
        await asyncio.sleep(step)
        wait -= step
    if known:
        known["remaining"], known["at"] = known["limit"] or 1, time.time()
    ctx.form_started = max(ctx.throttled_until, time.time())
    return True


async def _seen(monitor: PageMonitor, mark: tuple[int, ...], limits: Limits | None = None) -> dict[str, Any]:
    await monitor.settle()
    seen = monitor.since(mark)
    if limits is not None:
        limits.learn(seen)
    return seen


def _not_accepted(seen: dict[str, Any], url_before: str, success: str = "") -> str:
    """Why a submission cannot count as accepted ('' when it was): the app refused it, rate-limited it, or sent the
    browser back to the form without saying it worked (how Laravel answers validation errors)."""
    if seen.get("throttled"):
        return "rate limited"
    if seen.get("refused") or seen.get("server_errors") or seen.get("client_errors"):
        return "refused"
    back = [s for s in seen.get("submissions") or [] if 300 <= s["status"] < 400 and s.get("location")
            and url_key(urljoin(s["url"], s["location"])) == url_key(url_before)]
    if back and not success:
        return "sent back to the form"
    return ""


async def _test_form(page: Page, ctx: RunContext, monitor: PageMonitor, url: str, form: dict[str, Any], label: str,
                     opener: list[dict[str, Any]] | None = None) -> None:
    index = form["index"]
    where = f"{url_key(url)}|{form['path']}" + ("|" + "/".join(c["sig"] for c in opener) if opener else "")
    ctx.form_started = max(ctx.throttled_until, time.time())
    needs_input = [f for f in form["fields"] if f["type"] not in ("checkbox", "radio", "select", "search")]
    gen = await _generator(page, ctx)
    limits = Limits()

    async def reopen(need: int = 1) -> dict[str, Any] | None:
        if not await _make_room(ctx, monitor, limits, label, need):
            return None
        return await _open(page, url, index, ctx, opener)

    try:
        await _run_checks(page, ctx, monitor, url, form, label, opener, where, needs_input, gen, reopen, limits)
    finally:
        _report_limits(ctx, label, where, limits, url)


def _report_limits(ctx: RunContext, label: str, where: str, limits: Limits, url: str) -> None:
    if limits.stopped:
        ctx.notice(
            f"form-throttled|{where}", f"Form “{label}” was only partly tested: the app rate-limits it",
            f"{limits.endpoint or url} kept answering HTTP 429 (too many requests). LeanQA waited "
            f"{limits.waited:.0f}s in all, then left {limits.skipped} check(s) of this form untested; their result is "
            "inconclusive, not a defect. Raise the limit in the test environment (for Laravel: the route's "
            "throttle middleware, or RateLimiter::for in a service provider) to test it fully.", url=url,
        )
    elif limits.throttled or limits.waited:
        ctx.log(f"form “{label}”: slowed down by the app's rate limit (waited {limits.waited:.0f}s, "
                f"{limits.throttled} answer(s) were HTTP 429 and judged inconclusive)")


async def _run_checks(page: Page, ctx: RunContext, monitor: PageMonitor, url: str, form: dict[str, Any], label: str,
                      opener: list[dict[str, Any]] | None, where: str, needs_input: list[dict[str, Any]],
                      gen: TestData, reopen, limits: Limits) -> None:

    # 1. Empty submission
    if needs_input and not form["search"]:
        current = await reopen()
        if current:
            url_before = page.url
            mark = monitor.mark()
            ctx.forget_shot(page)  # evidence must show the page after this submission
            await _submit(page, current)
            seen = await _seen(monitor, mark, limits)
            feedback = await _feedback(page)
            sent = [r for r in seen["requests"] if r[0] in ("POST", "PUT", "PATCH")]
            optional = [gen.code_rules(f) for f in needs_input]
            if sent and optional and all(r and not r.get("required") for r in optional):
                ctx.log(f"form “{label}” accepts an empty submission, as its validation rules in the code allow "
                        "(every field is optional)")
            elif sent and not feedback["invalid"] and not feedback["messages"] \
                    and not _not_accepted(seen, url_before, await _success_text(page)):
                await ctx.add_issue(
                    "form", "low", f"Form “{label}” accepts an empty submission",
                    "Submitting the form with every field empty sent a request and showed no validation message. "
                    "Mark required fields and validate them before sending.",
                    page=page, details={"form": form["path"], "requests": sent[:3]},
                    fingerprint=f"form|empty|{where}",
                )

    # 2. Invalid values
    if needs_input and not form["search"]:
        current = await reopen()
        if current:
            await _fill(page, current, gen.invalid, ctx=ctx, pick=False)
            url_before = page.url
            mark = monitor.mark()
            ctx.forget_shot(page)  # evidence must show the page after this submission
            await _submit(page, current)
            seen = await _seen(monitor, mark, limits)
            feedback = await _feedback(page)
            sent = [r for r in seen["requests"] if r[0] in ("POST", "PUT", "PATCH")]
            emailish = [f for f in current["fields"] if gen.semantic(f) == "email"]
            if sent and emailish and not feedback["invalid"] and not feedback["messages"] \
                    and not _not_accepted(seen, url_before, await _success_text(page)):
                await ctx.add_issue(
                    "form", "medium", f"Form “{label}” accepts an invalid email address",
                    "“not-an-email” was submitted and no error was shown. If the server also accepts it, bad "
                    "addresses end up in your data.",
                    page=page, details={"form": form["path"], "field": emailish[0]["selector"]},
                    fingerprint=f"form|email|{where}",
                )

    # 3. Field by field: valid values everywhere except one field that breaks its own rule
    if needs_input and not form["search"]:
        await _check_fields(page, ctx, monitor, form, label, where, reopen, gen, limits)

    # 4. Hostile and international input
    current = await reopen()
    if current:
        await _fill(page, current, _hostile(gen), ctx=ctx, pick=False)
        ctx.forget_shot(page)  # evidence must show the page after this submission
        await _submit(page, current)
        feedback = await _feedback(page)
        if feedback["xss"]:
            await ctx.add_issue(
                "security", "critical", f"Form “{label}” executes injected markup (XSS)",
                "Text typed into the form was inserted into the page as HTML and its script ran. Anyone can use "
                "this to run code in other users' browsers. Escape user input wherever it is displayed.\n\n"
                f"Payload: {XSS_PAYLOAD}",
                page=page, details={"form": form["path"], "payload": XSS_PAYLOAD},
                fingerprint=f"security|xss|{where}",
            )

    # 5. Double submission
    if needs_input and not form["search"]:
        current = await reopen(2)  # a double click may send two requests: both need room in the app's limit
        if current and current["submit"]:
            await _fill(page, current, lambda f: _project_value(ctx, f) or gen.valid(f), ctx=ctx)
            mark = monitor.mark()
            try:
                ctx.forget_shot(page)  # evidence must show the page after this submission
                await _submit(page, current, double=True)
            except Exception:
                current = None
            seen = await _seen(monitor, mark, limits) if current is not None else {}
            lost = limits.unanswered(seen)
            known = monitor.rate_limits.get(limits.endpoint) if lost else None
            if known:  # the app counted a request whose answer the browser dropped: it is counted here too
                known["remaining"] = max(0.0, known["remaining"] - lost)
                ctx.log(f"form “{label}”: the double click sent {lost} request(s) whose answer was never read; "
                        f"counted against the app's limit ({known['remaining']:.0f} left)")
            if current is not None and not seen.get("throttled"):
                sent = [r for r in seen["requests"] if r[0] in ("POST", "PUT", "PATCH")]
                repeated = {r for r in sent if sent.count(r) >= 2}
                if repeated:
                    method, target = next(iter(repeated))
                    await ctx.add_issue(
                        "form", "low", f"Form “{label}” can be submitted twice by double-clicking",
                        f"A double click sent {sent.count((method, target))} identical {method} requests to {target}. "
                        "Disable the button while the request is in flight to avoid duplicate records or charges.",
                        page=page, details={"form": form["path"], "request": f"{method} {target}"},
                        fingerprint=f"form|double|{where}",
                    )

    # 6. Valid values go through (and the next steps of a multi-step form)
    if needs_input and not form["search"]:
        await _check_valid(page, ctx, monitor, form, label, where, reopen, opener is not None, gen, limits)


async def _check_fields(page: Page, ctx: RunContext, monitor: PageMonitor, form: dict[str, Any], label: str,
                        where: str, reopen, gen: TestData, limits: Limits) -> None:
    checks = [(field, what, value) for field in form["fields"][:8] for what, value in gen.violations(field)]
    if not checks:
        return
    # First, valid values only: if even they are not sent, LeanQA has not found how this form is submitted (its
    # button is elsewhere, it saves on a step LeanQA did not take), and "refused without a message" would be wrong.
    current = await reopen()
    if not current:
        return
    url_before = page.url
    await _fill(page, current, lambda f: _project_value(ctx, f) or gen.valid(f), ctx=ctx)
    mark = monitor.mark()
    submitted = await _submit(page, current)
    seen = await _seen(monitor, mark, limits)
    if submitted and not [r for r in seen["requests"] if r[0] in ("POST", "PUT", "PATCH")] \
            and url_key(page.url) == url_key(url_before) and await _field_feedback(page, current["fields"][0]["selector"]):
        ctx.log(f"form “{label}”: valid values were not sent either, so its field rules were not tested (LeanQA did "
                "not find how this form is submitted)")
        return
    ctx.log(f"form “{label}”: {len(checks[:MAX_FIELD_CHECKS])} invalid values to try, one rule at a time")
    queue = list(checks[:MAX_FIELD_CHECKS])
    retried: set[tuple[str, str]] = set()
    while queue:
        field, what, value = queue.pop(0)
        current = await reopen()
        if not current:
            limits.skipped += len(queue)
            return
        target = next((f for f in current["fields"] if f["selector"] == field["selector"]), None)
        if target is None:
            continue
        name = target["label"] or target["placeholder"] or target["name"] or target["type"]
        await _fill(page, current, lambda f: _project_value(ctx, f) or gen.valid(f), {target["selector"]: value},
                    ctx=ctx, override_pick=False)
        before = await _field_feedback(page, target["selector"])
        url_before = page.url
        mark = monitor.mark()
        ctx.forget_shot(page)
        if not await _submit(page, current):
            continue  # the button stays disabled: the form refuses it, which is visible enough
        seen = await _seen(monitor, mark, limits)
        if seen["throttled"]:
            # Rate-limited: this answer says nothing about the value. Try the same check once more after the wait.
            if (field["selector"], what) not in retried:
                retried.add((field["selector"], what))
                queue.insert(0, (field, what, value))
            else:
                limits.skipped += 1
            continue
        after = await _field_feedback(page, target["selector"])
        if after is None:
            continue  # the form went away (it was sent and replaced): judged by the requests below
        sent = [r for r in seen["requests"] if r[0] in ("POST", "PUT", "PATCH")]
        new_message = after["message"] and after["message"] != (before or {}).get("message")
        browser_says = _browser_validates(current) and after["constraint"]
        shown = after["invalid"] or browser_says or new_message
        page_level = await _feedback(page)
        rule = re.sub(r"\W+", "-", what)[:40]
        refused = _not_accepted(seen, url_before, await _success_text(page) if sent and not shown else "")
        if refused and sent and not shown and not page_level["messages"]:
            ctx.log(f"form “{label}”: “{name}” {what} was not accepted ({refused}), though no message is shown")
        elif sent and not shown and not page_level["messages"]:
            await ctx.add_issue(
                "form", "medium", f"Form “{label}” accepts an invalid “{name}”",
                f"“{name}” was {what} (value: “{value[:40]}”), every other field was valid, and the form sent it "
                "without any error. Validate this field before sending, and on the server.",
                page=page, highlight=target["selector"],
                details={"form": form["path"], "field": target["selector"], "value": value, "rule": what,
                         "requests": sent[:3]},
                fingerprint=f"form|field|{where}|{target['selector']}|{rule}",
            )
        elif not sent and not shown and not page_level["messages"] and not page_level["invalid"]:
            await ctx.add_issue(
                "form", "low", f"Form “{label}” refuses an invalid “{name}” without saying why",
                f"“{name}” was {what}. Nothing was sent, but no message explains what is wrong, so people do not "
                "know how to fix it.", page=page, highlight=target["selector"],
                details={"form": form["path"], "field": target["selector"], "rule": what},
                fingerprint=f"form|silent|{where}|{target['selector']}|{rule}",
            )
        elif new_message and not after["linked"] and not browser_says:
            await ctx.add_issue(
                "a11y", "low", f"The error message of “{name}” is not tied to the field",
                f"Form “{label}” shows “{after['message'][:100]}” next to “{name}”, but the field does not point to "
                "it (aria-describedby or aria-errormessage) and it is not announced (role=alert), so screen-reader "
                "users do not hear it.", page=page, highlight=target["selector"],
                fingerprint=f"a11y|field-error|{where}",
            )


async def _check_valid(page: Page, ctx: RunContext, monitor: PageMonitor, form: dict[str, Any], label: str,
                       where: str, reopen, in_dialog: bool, gen: TestData, limits: Limits) -> None:
    current = await reopen()
    if not current:
        return
    override: dict[str, str] = {}
    asked = False
    fixed_choices = False
    for step in range(MAX_STEPS):
        unmatched = await _fill(page, current, lambda f: _project_value(ctx, f) or gen.valid(f), override, ctx=ctx)
        url_before = page.url
        mark = monitor.mark()
        ctx.forget_shot(page)
        if not await _submit(page, current):
            from .. import unlock

            gate = {"selector": current["submit"], "label": current["submit_text"] or label}
            if unlock.DANGER.search(gate["label"]) and not ctx.project_settings.get("allow_destructive"):
                ctx.log(f"form “{label}”: the button stays disabled (left alone: it looks destructive or sends a code)")
                return
            outcome = await unlock.satisfy(page, ctx, gate, current.get("selector"))
            if not outcome.ok or not await _submit(page, current):
                ctx.log(f"form “{label}”: the button stays disabled with valid-looking values")
                if not outcome.ok:
                    await unlock.report_stuck(page, ctx, outcome, f"form “{label}”", url_key(page.url))
                return
        seen = await _seen(monitor, mark, limits)
        if seen["throttled"]:
            current = await reopen()  # waits for the limit (within the form's budget), then tries again
            if current is None:
                return
            continue
        sent = [r for r in seen["requests"] if r[0] in ("POST", "PUT", "PATCH")]
        root = await _dialog_root(page) if in_dialog else None
        if in_dialog and root is None:
            ctx.log(f"form “{label}” accepted valid values (its dialog closed)")
            return
        remaining = await _forms(page, root)
        same = next((f for f in remaining if [x["selector"] for x in f["fields"]]
                     == [x["selector"] for x in current["fields"]]), None)
        if same is not None and sent:
            # Sent, and the page says it worked: the form shown again is a fresh, empty one (a Laravel flash
            # message above the same form), not the old one with errors.
            success = await _success_text(page)
            if success and not _not_accepted(seen, url_before, success):
                ctx.log(f"form “{label}” accepted valid values ({success})")
                return
        errors = []
        if same is not None:
            for field in same["fields"]:
                feedback = await _field_feedback(page, field["selector"])
                if feedback and (feedback["invalid"] or (_browser_validates(same) and feedback["constraint"])):
                    errors.append((field, feedback))
        if not errors:
            success = await _success_text(page)
            moved = url_key(page.url) != url_key(url_before)
            if sent or success or moved or same is None:
                ctx.log(f"form “{label}” accepted valid values" + (f" ({success})" if success else ""))
                nxt = next((f for f in remaining if f is not same and f["fields"]), None) if same is None else None
                if nxt is None or step + 1 >= MAX_STEPS:
                    return
                current, override = nxt, {}  # the next step of a multi-step form
                continue
            return
        choices = [(f, fb) for f, fb in errors if f["tag"] == "select" or f["type"] in ("checkbox", "radio")]
        if choices and not fixed_choices:
            # A required choice the filling missed: pick it directly, without a model.
            fixed_choices = True
            for field, _fb in choices:
                locator = page.locator(field["selector"]).first
                try:
                    if field.get("opener"):
                        await fields.choose_widget(page, field, ctx=ctx)
                    elif field["tag"] == "select":
                        mark = NetWatch.of(page).mark()
                        await _choose(locator, field)
                        await fields.after_change(page, mark, ctx)
                    else:
                        await locator.check(timeout=2000)
                except Exception:
                    continue
            if len(choices) == len(errors):
                current = same
                continue
        if not asked:
            asked = True
            override = await _ask_values(ctx, label, errors)
            if override:
                current = same
                continue
        listing = "; ".join(f"“{f['label'] or f['name'] or f['type']}”: {fb['message'] or fb['native'] or 'invalid'}"
                            for f, fb in errors[:4])
        if unmatched:
            listing += (". These fields only accept an entry chosen from their suggestions, and none appeared for "
                        "the test values: " + ", ".join(f"“{n}”" for n in unmatched[:4]))
        ctx.notice(
            f"form-no-valid-value|{where}", f"No valid test values were found for form “{label}”",
            f"LeanQA filled it with ordinary test data, but it still says: {listing}. Its success path was not "
            "tested. Add values in the project's settings (form_values: a word of the field's name or label → the "
            "value to type), or add a text model so LeanQA can work them out.",
            needs_model="text", url=page.url,
        )
        return


async def _ask_values(ctx: RunContext, label: str, errors: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, str]:
    ai = ctx.ai
    if ai is None or ctx.settings.ai_mode == "off" or not ai.can_ask_text(ctx.run_id):
        return {}
    lines = "\n".join(
        f"- id {i}: type {f['type']}, label “{f['label'] or f['placeholder'] or f['name']}”, pattern "
        f"{f.get('pattern') or '-'}, message “{fb['message'] or fb['native']}”, typed “{fb['value'][:40]}”"
        for i, (f, fb) in enumerate(errors[:6])
    )
    prompt = (f"A web form “{label}” rejected these test values:\n{lines}\n"
              "Give one realistic valid value for each field id. Answer with JSON only: {\"0\": \"value\", ...}")
    answer = await ai.ask_json("form_values", prompt, run_id=ctx.run_id, project_id=ctx.project["id"],
                               max_tokens=200, accept=lambda v: isinstance(v, dict))
    if not isinstance(answer, dict):
        return {}
    out = {}
    for i, (field, _fb) in enumerate(errors[:6]):
        value = answer.get(str(i))
        if isinstance(value, (str, int, float)):
            out[field["selector"]] = str(value)
    return out


def _browser_validates(form: dict[str, Any]) -> bool:
    """Only a real ``<form>`` without ``novalidate`` gets the browser's own checks and messages on submit."""
    return bool(form.get("real", True)) and not form.get("novalidate")


def _is_signin(form: dict[str, Any]) -> bool:
    passwords = [f for f in form["fields"] if f["type"] == "password"]
    return len(passwords) == 1 and len(form["fields"]) <= 3


async def _feedback(page: Page) -> dict[str, int]:
    try:
        return await page.evaluate(js.FORM_FEEDBACK)
    except Exception:
        return {"invalid": 0, "messages": 0, "xss": 0}


async def _field_feedback(page: Page, selector: str) -> dict[str, Any] | None:
    try:
        return await page.evaluate(js.FIELD_FEEDBACK, selector)
    except Exception:
        return None


async def _success_text(page: Page) -> str:
    try:
        return await page.evaluate(js.SUCCESS_TEXT) or ""
    except Exception:
        return ""
