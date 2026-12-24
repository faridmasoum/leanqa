"""Scenario steps that do more than act on the open page: ``request`` (an HTTP call with the scenario's session)
and ``stripe_test_pay`` (a Stripe test-mode payment), plus the ``${name}`` values a scenario saves."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from ..scenarios.model import has_template, statuses

if TYPE_CHECKING:
    from playwright.async_api import Frame, Locator, Page

    from .context import RunContext

REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


TOTP_REFERENCE = re.compile(r"\$\{totp:([A-Za-z_][A-Za-z0-9_]*)\}")


def _totp(ctx: RunContext, name: str) -> str:
    """``${totp:NAME}``: the current authenticator code for the TOTP secret in the secret NAME."""
    from ..secrets import MissingSecret, Secrets
    from . import totp

    if ctx.secret_store is None:
        ctx.secret_store = Secrets(on_use=ctx.add_secret)
    seed = ctx.secret_store.get(name)
    if not seed:
        raise MissingSecret(name)
    value = totp.code(seed)
    ctx.add_secret(value)
    ctx.log(f"${{totp:{name}}}: made the current authenticator code")
    return value


class StepError(Exception):
    """The step ran and its check did not hold (the runner turns it into a failed step)."""


class RequestNotSent(StepError):
    """The request never reached the app (DNS, refused connection, TLS, timeout): an environment problem."""


class RequestThrottled(StepError):
    """The app answered 429 where the scenario did not expect it: the limit hid the answer (environment)."""


# --- ${name} values ----------------------------------------------------------------------------------------------
def expand(ctx: RunContext, value: Any) -> Any:
    """``value`` with ``${name}`` filled in: first values the scenario saved (request ``save:``), then secrets.
    Works inside dicts and lists; ``"${id}"`` alone keeps the saved value's type (a number stays a number)."""
    if isinstance(value, dict):
        return {k: expand(ctx, v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand(ctx, v) for v in value]
    if not isinstance(value, str) or "${" not in value:
        return value
    if TOTP_REFERENCE.search(value):
        value = TOTP_REFERENCE.sub(lambda m: _totp(ctx, m.group(1)), value)
    whole = REFERENCE.fullmatch(value)
    if whole and whole.group(1) in ctx.variables:
        return ctx.variables[whole.group(1)]
    value = REFERENCE.sub(lambda m: str(ctx.variables[m.group(1)]) if m.group(1) in ctx.variables else m.group(0),
                          value)
    if REFERENCE.search(value):
        if ctx.secret_store is None:
            from ..secrets import Secrets

            ctx.secret_store = Secrets(on_use=ctx.add_secret)
        value = ctx.secret_store.expand(value)  # MissingSecret says where to put it; the value is redacted
    return value


# --- request -------------------------------------------------------------------------------------------------------
def json_path(data: Any, path: str) -> Any:
    """A small JSONPath: ``$``, ``$.a.b``, ``$.items[0].id``, ``$['a b']``. Raises KeyError when it is not there."""
    part = r"\.([A-Za-z_][\w-]*)|\['([^']+)'\]|\[(\d+)\]"
    # every part must be one this reads: a part skipped ($.items[-1], $foo) would hand back the wrong value
    if not path.startswith("$") or not re.fullmatch(f"(?:{part})*", path[1:]):
        raise KeyError(path)
    current = data
    for name, quoted, index in re.findall(part, path[1:]):
        key: Any = name or quoted
        if index:
            if not isinstance(current, list) or int(index) >= len(current):
                raise KeyError(path)
            current = current[int(index)]
        elif isinstance(current, dict) and key in current:
            current = current[key]
        else:
            raise KeyError(path)
    return current


def json_mismatch(expected: Any, actual: Any, where: str = "$") -> str:
    """Where ``actual`` does not contain ``expected`` ("" when it does). Objects match by the keys given; lists
    by each expected item being somewhere in the actual list; values by equality (2 equals "2")."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return f"{where} is {_show(actual)}, not an object"
        for key, value in expected.items():
            if key not in actual:
                return f"{where}.{key} is missing"
            problem = json_mismatch(value, actual[key], f"{where}.{key}")
            if problem:
                return problem
        return ""
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return f"{where} is {_show(actual)}, not a list"
        for index, item in enumerate(expected):
            if not any(not json_mismatch(item, candidate) for candidate in actual):
                return f"{where} has no item like {_show(item)} (expected item {index})"
        return ""
    if isinstance(expected, bool) != isinstance(actual, bool):
        return f"{where} is {_show(actual)}, expected {_show(expected)}"  # true is not 1: Python says it is
    if expected == actual or (not isinstance(expected, bool) and str(expected) == str(actual)):
        return ""
    return f"{where} is {_show(actual)}, expected {_show(expected)}"


def _show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else f"“{value}”"
    return text if len(text) <= 80 else text[:79] + "…"


async def wordpress_nonce(page: Page, ctx: RunContext) -> str:
    """The REST nonce of the signed-in WordPress user: from the page (wpApiSettings) or admin-ajax's rest-nonce."""
    known = ctx.nonces.get(ctx.role)
    if known:
        return known
    nonce = ""
    try:
        if ctx.same_origin(page.url):
            nonce = await page.evaluate("() => (window.wpApiSettings && window.wpApiSettings.nonce) || ''") or ""
    except Exception:
        nonce = ""
    if not nonce:
        try:
            response = await page.context.request.get(ctx.resolve("/wp-admin/admin-ajax.php?action=rest-nonce"),
                                                      timeout=15000)
            text = (await response.text()).strip()
            if response.ok and re.fullmatch(r"[0-9a-f]{6,16}", text):
                nonce = text
        except Exception:
            nonce = ""
    if nonce:
        ctx.nonces[ctx.role] = nonce
        ctx.add_secret(nonce)
    return nonce


async def request_step(page: Page, ctx: RunContext, spec: dict[str, Any]) -> str:
    """Send one HTTP request with the scenario's cookies (``as: session``, the default) or none (``anonymous``),
    check its answer and save values from it. Returns the step's note."""
    spec = expand(ctx, spec)
    body_json, form = spec.get("json"), spec.get("form")
    method = str(spec.get("method") or ("POST" if body_json is not None or form is not None else "GET")).upper()
    url = ctx.resolve(str(spec.get("path") or spec.get("url")))
    if has_template(url):
        raise StepError(f"the address {url} still holds a placeholder; it was not requested")
    if ctx.guard is not None and not ctx.same_origin(url):
        from .network import how_to_allow, why_blocked

        host = urlsplit(url).hostname or urlsplit(url).netloc
        raise StepError(f"{host} was not requested: "
                        f"{why_blocked(ctx.spec.source if ctx.spec is not None else '')}; {how_to_allow([host])}")
    headers = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
    if ctx.client_address:  # this conversation's address (network.client_address), to the app's origin only
        from .client_address import header_name, same_origin

        name = header_name(ctx)
        if same_origin(url, ctx.base_url) and not any(k.lower() == name.lower() for k in headers):
            headers[name] = ctx.client_address
    anonymous = str(spec.get("as") or "session") == "anonymous"
    nonce_used = ""
    if not anonymous and spec.get("nonce", True) is not False and ("/wp-json/" in url or "rest_route=" in url) \
            and not any(k.lower() == "x-wp-nonce" for k in headers):
        nonce_used = await wordpress_nonce(page, ctx)
        if nonce_used:
            headers["X-WP-Nonce"] = nonce_used
    timeout = max(ctx.settings.nav_timeout_ms, 15000)
    retry = spec.get("retry_until")
    if retry is not None:
        # What has to become true: retry_until's own status / json, else the request's expect_status / expect_json.
        spec = {**spec, **({"expect_status": retry["status"]} if retry.get("status") else {}),
                **({"expect_json": retry["json"]} if retry.get("json") is not None else {})}
        deadline, tries, began = time.monotonic() + retry["timeout_ms"] / 1000, 0, time.monotonic()
        while True:
            tries += 1
            try:
                note = await _send_and_check(page, ctx, spec, method, url, headers, anonymous, nonce_used, timeout)
            except StepError as exc:
                if time.monotonic() + retry["every_ms"] / 1000 > deadline:
                    raise StepError(f"{exc} (still so after {tries} tries in {time.monotonic() - began:.0f}s; "
                                    f"retry_until timeout_ms is {retry['timeout_ms']})") from None
                await ctx.checkpoint()
                await asyncio.sleep(retry["every_ms"] / 1000)
                continue
            return note + (f"; true after {tries} tries in {time.monotonic() - began:.0f}s" if tries > 1 else "")
    return await _send_and_check(page, ctx, spec, method, url, headers, anonymous, nonce_used, timeout)


async def _send_and_check(page: Page, ctx: RunContext, spec: dict[str, Any], method: str, url: str,
                          headers: dict[str, str], anonymous: bool, nonce_used: str, timeout: float) -> str:
    body_json, form = spec.get("json"), spec.get("form")
    try:
        if anonymous:
            async with httpx.AsyncClient(verify=False, timeout=timeout / 1000, follow_redirects=True) as client:
                response = await client.request(method, url, headers=headers, json=body_json,
                                                data=form if form is not None else None)
                status, text = response.status_code, response.text
        else:
            options: dict[str, Any] = {"method": method, "headers": headers, "timeout": timeout}
            if body_json is not None:
                options["data"] = json.dumps(body_json)
                if not any(str(name).lower() == "content-type" for name in headers):  # the scenario's own wins
                    options["headers"] = {"content-type": "application/json", **headers}
            elif form is not None:
                options["form"] = {str(k): str(v) for k, v in form.items()} if isinstance(form, dict) else form
            api_response = await page.context.request.fetch(url, **options)
            status, text = api_response.status, await api_response.text()
    except httpx.HTTPError as exc:
        raise RequestNotSent(f"{method} {url} could not be sent: {exc}") from None
    except Exception as exc:
        raise RequestNotSent(f"{method} {url} could not be sent: {str(exc).splitlines()[0][:200]}") from None
    ctx.last_status = status
    who = "signed out" if anonymous else (f"as {ctx.role}" if ctx.role else ("signed in" if ctx.signed_in
                                                                              else "with the page's cookies"))
    excerpt = " ".join(text.split())[:200]
    wanted = statuses(spec["expect_status"]) if "expect_status" in spec else None
    if status == 429 and (wanted is None or 429 not in wanted):
        raise RequestThrottled(f"{method} {url} ({who}) was rate-limited (HTTP 429), so the app's answer was not "
                               "checked" + (f": {excerpt}" if excerpt else "") + ". Run again later, or give each "
                               "conversation its own address (network.client_address)")
    if wanted is not None and status not in wanted:
        raise StepError(f"{method} {url} ({who}) answered HTTP {status}, expected "
                        f"{' or '.join(map(str, wanted))}" + (f": {excerpt}" if excerpt else ""))
    if wanted is None and status >= 400:
        raise StepError(f"{method} {url} ({who}) answered HTTP {status}" + (f": {excerpt}" if excerpt else "")
                        + ". If that is the expected answer, add expect_status")
    data: Any = None
    if "expect_json" in spec or "save" in spec:
        try:
            data = json.loads(text)
        except ValueError:
            raise StepError(f"{method} {url} did not answer JSON: {excerpt or '(empty)'}") from None
    if "expect_json" in spec:
        problem = json_mismatch(spec["expect_json"], data)
        if problem:
            raise StepError(f"{method} {url} ({who}): {problem}")
    saved = []
    for name, path in (spec.get("save") or {}).items():
        try:
            ctx.variables[str(name)] = json_path(data, str(path))
        except KeyError:
            raise StepError(f"{method} {url}: nothing at {path} to save as {name}; the answer was {excerpt}") from None
        saved.append(str(name))
    return (f"{method} {urlsplit(url).path} → HTTP {status} ({who})"
            + (", with the REST nonce" if nonce_used else "")
            + (f"; saved {', '.join('${' + n + '}' for n in saved)}" if saved else ""))


# --- shell commands --------------------------------------------------------------------------------------------------
COMMAND_OUTPUT = 4000  # characters of a command's output kept in the step's record


async def command_step(ctx: RunContext, raw: dict[str, Any], template: str) -> tuple[str, dict[str, Any]]:
    """Run one shell command on this machine (``commands.allow`` in leanqa.yml or approve_side_effects lets it).
    Returns the note and ``{run, exit, output}`` for the step's record. ``template`` is the command before ${name}
    was filled in: what permission is asked for, so one answer covers every row of an ``each:`` table."""
    spec = expand(ctx, raw)
    command = str(spec["run"])
    root = Path(ctx.project.get("path") or os.getcwd())
    cwd = (root / str(spec["cwd"])) if spec.get("cwd") else root
    if not cwd.is_dir():
        raise StepError(f"the command's folder {cwd} does not exist")
    allowed = ctx.command_answers.get(template)
    if allowed is None:
        allowed = await ctx.ask_permission("scenario_command", f"Run `{template}` in {cwd} (a scenario's command step)")
        ctx.command_answers[template] = allowed
    if not allowed:
        raise StepError(f"the command `{command}` was not run: it is not allowed. Allow scenario commands with "
                        "commands: {allow: true} in leanqa.yml (or settings={\"commands\": {\"allow\": true}}), "
                        "or approve_side_effects=true on the call")
    limit = int(spec.get("timeout_ms") or 60_000) / 1000
    began = time.monotonic()
    process = await asyncio.create_subprocess_shell(
        command, cwd=str(cwd), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL, start_new_session=True,
        env={**os.environ, "NO_COLOR": "1", "LEANQA_BASE_URL": ctx.base_url or ""})
    try:
        out, _ = await asyncio.wait_for(process.communicate(), limit)
        code = process.returncode or 0
    except (TimeoutError, asyncio.CancelledError) as exc:
        _kill(process)
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise StepError(f"the command `{command}` was stopped after {limit:g}s (command timeout_ms)") from None
    took = time.monotonic() - began
    text = re.sub(r"\x1b\[[0-9;]*m", "", out.decode("utf-8", "ignore")).strip()
    record = {"run": command[:500], "exit": code, "output": ctx.redact(text[-COMMAND_OUTPUT:])}
    wanted = spec.get("expect_exit") or [0]
    if code not in wanted:
        tail = "\n".join(text.splitlines()[-6:])[-600:]
        error = StepError(f"the command `{command}` exited with {code}, expected {' or '.join(map(str, wanted))}"
                          + (f". Its output ended with:\n{tail}" if tail else " (no output)"))
        error.record = record  # type: ignore[attr-defined]
        raise error
    if spec.get("save"):
        ctx.variables[str(spec["save"])] = text
    first = text.splitlines()[0][:120] if text else ""
    return (f"`{_clip(command, 80)}` → exit {code} in {took:.1f}s" + (f": {first}" if first else "")
            + (f"; saved ${{{spec['save']}}}" if spec.get("save") else "")), record


def _kill(process: asyncio.subprocess.Process) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --- frames --------------------------------------------------------------------------------------------------------
def frames_matching(page: Page, wanted: str) -> list[Frame]:
    """The page's frames whose address or name contains ``wanted`` (the main document too, if it matches)."""
    return [f for f in page.frames if wanted in (f.url or "") or (f.name and wanted == f.name)]


# --- stripe_test_pay -----------------------------------------------------------------------------------------------
STRIPE_FIELDS: dict[str, tuple[str, ...]] = {
    "card": ('input[name="cardnumber"]', 'input[name="number"]', "#cardNumber", 'input[autocomplete="cc-number"]'),
    "expiry": ('input[name="exp-date"]', 'input[name="expiry"]', "#cardExpiry", 'input[autocomplete="cc-exp"]'),
    "cvc": ('input[name="cvc"]', "#cardCvc", 'input[autocomplete="cc-csc"]'),
    "name": ("#billingName", 'input[name="name"]', 'input[autocomplete="cc-name"]'),
    "postal": ('input[name="postalCode"]', 'input[name="postal"]', "#billingPostalCode",
               'input[autocomplete="postal-code"]'),
    "email": ("#email", 'input[name="email"]', 'input[type="email"]'),
}
STRIPE_DEFAULTS = {"expiry": "12 / 34", "cvc": "123", "name": "Test Customer", "postal": "12345",
                   "email": "test@example.com"}
STRIPE_SUBMIT = ('button[type="submit"]', ".SubmitButton", 'button:has-text("Pay")', 'button:has-text("Subscribe")',
                 'button:has-text("Complete")')
TEST_MODE = re.compile(r"\b(sandbox|test mode|testmodus|mode test)\b", re.I)
DECLINED = re.compile(r"[^.\n]*(declined|insufficient funds|was not accepted|try (a different|another) card|"
                      r"card (number )?is (incorrect|invalid))[^.\n]*", re.I)
LIVE_CARD_PREFIXES = ("4242", "4000", "5555", "5200", "3782", "6011", "3056", "3566", "6200")


async def _visible(locator: Locator) -> bool:
    try:
        return await locator.count() > 0 and await locator.first.is_visible()
    except Exception:
        return False


async def _find(frames: list[Frame], selectors: tuple[str, ...]) -> tuple[Frame, Locator] | None:
    for frame in frames:
        for selector in selectors:
            locator = frame.locator(selector)
            if await _visible(locator):
                return frame, locator.first
    return None


async def _texts(page: Page) -> str:
    out = []
    for frame in page.frames:
        try:
            out.append(await frame.evaluate("() => document.body ? document.body.innerText : ''"))
        except Exception:
            continue
    return "\n".join(out)


async def stripe_test_pay(page: Page, ctx: RunContext, spec: dict[str, Any]) -> str:
    """Pay on a Stripe test-mode page (hosted Checkout or Elements in iframes). Refuses anything that is not
    clearly test mode. A decline is the step's result: it passes when ``expect: declined``."""
    spec = expand(ctx, spec or {})
    card = re.sub(r"\D", "", str(spec.get("card") or "4242424242424242"))
    expect = str(spec.get("expect") or "success")
    if not card.startswith(LIVE_CARD_PREFIXES):
        raise StepError(f"{card[:4]}… is not one of Stripe's test cards; stripe_test_pay only types test cards")
    # Card fields load in iframes after the page: give them a moment before deciding there are none.
    frames: list[Frame] = []
    found = None
    for _ in range(40):
        frames = frames_matching(page, str(spec["frame"])) if spec.get("frame") else list(page.frames)
        found = await _find(frames, STRIPE_FIELDS["card"])
        if found is not None:
            break
        await asyncio.sleep(0.25)
    texts = await _texts(page)
    if "cs_test_" not in page.url and not any("cs_test_" in (f.url or "") for f in page.frames) \
            and not TEST_MODE.search(texts):
        raise StepError("refused: this page does not show Stripe test mode (no cs_test_ in the address and no "
                        "“Sandbox” or “Test mode” badge), so no card was typed")
    if found is None:
        raise StepError("no card number field was found on the page or in its frames"
                        + (f" matching “{spec['frame']}”" if spec.get("frame") else ""))
    card_frame = found[0]
    filled = []
    for field, selectors in STRIPE_FIELDS.items():
        value = card if field == "card" else str(spec.get(field) or STRIPE_DEFAULTS[field])
        ordered = [card_frame, *[f for f in frames if f is not card_frame]]
        spot = await _find(ordered, selectors)
        if spot is None:
            continue
        locator = spot[1]
        try:
            if field != "card" and field not in spec and await locator.input_value():
                continue  # already filled by the page (an email it knows)
            await locator.click(timeout=3000)
            await locator.fill("")
            await locator.press_sequentially(value, delay=15)
            filled.append(field)
        except Exception as exc:
            raise StepError(f"could not type the {field}: {str(exc).splitlines()[0][:160]}") from None
    before = page.url
    submit = await _find([card_frame, page.main_frame, *page.frames], STRIPE_SUBMIT)
    if submit is None:
        raise StepError("the card was typed, but no pay or submit button was found")
    await submit[1].click(timeout=5000)
    deadline = asyncio.get_running_loop().time() + 40
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.5)
        if page.is_closed():
            break
        declined = DECLINED.search(await _texts(page))
        if declined:
            message = " ".join(declined.group(0).split())[:200]
            if expect == "declined":
                return f"the card {card[:4]}… was declined as expected: «{message}»"
            raise StepError(f"the payment was declined: «{message}»")
        if page.url != before and "cs_test_" not in page.url and "checkout.stripe.com" not in page.url:
            if expect == "declined":
                raise StepError(f"expected the card {card[:4]}… to be declined, but the payment went through "
                                f"(now at {page.url})")
            return f"paid with the test card {card[:4]}… ({', '.join(filled)}); now at {page.url}"
        if re.search(r"payment (successful|succeeded|complete)|thank you|thanks for your (order|payment)",
                     await _texts(page), re.I):
            if expect == "declined":
                raise StepError(f"expected the card {card[:4]}… to be declined, but the page says it was paid")
            return f"paid with the test card {card[:4]}… ({', '.join(filled)})"
    raise StepError("no result 40s after paying: neither a decline message nor another page appeared")
