"""Signing in without hand-written steps.

When a page turns out to be a sign-in screen, LeanQA recognises it (no AI needed), fills in the credentials it
knows, asks the user for the ones it does not, and follows multi-step flows such as "phone number, then the code
sent by SMS". The signed-in session is then reused by everything that follows in the run.

Only an ambiguous screen (a lone phone or email field with nothing else that says "sign in") is shown to the
cheapest configured text model; without one, the screen is treated as not a sign-in and the run says which model
to configure.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from playwright.async_api import Page

from . import human, js

if TYPE_CHECKING:
    from .browser import BrowserSession
    from .context import RunContext

SIGNIN_PATH = re.compile(
    r"(^|/)(wp-login|log[-_]?in|sign[-_]?in|signon|auth|authenticate|otp|verify|verification|two[-_]?factor|2fa|mfa)(/|$|\.|\?)",
    re.I,
)
SIGNIN_WORDS = re.compile(r"log ?in|sign ?in|welcome back|verify|verification|one[- ]time", re.I)
KINDS = ("identifier", "password", "otp", "extra")  # extra: e.g. an invitation code asked during sign-in
LABELS = {"identifier": "Username, email or phone number", "password": "Password", "otp": "Verification code",
          "extra": "Code"}
MAX_STEPS = 5
MAX_WRONG = 2  # wrong credentials twice: stop, so a real account is never locked out
MAX_GUESSES = 4  # values read from the code tried in one run, so an account is never locked by guessing
MAX_THROTTLED = 3  # sign-in attempts the app rate-limited, retried with the same details
THROTTLE_WAITS = (5.0, 20.0, 60.0)  # seconds before each of those retries
LONG_THROTTLE_S = 120  # the app asks to wait longer than this (a daily limit): do not retry at all
MAX_PROMPTS = 3  # e.g. phone, code, and one more code after the session ran out; then stop asking the person
SETTLE_S = 6.0  # a sign-in address with nothing on it yet (spinner) gets this long to show its next step
ENV = {"identifier": "LEANQA_SIGNIN_USER", "password": "LEANQA_SIGNIN_PASSWORD", "otp": "LEANQA_SIGNIN_OTP",
       "extra": "LEANQA_SIGNIN_EXTRA"}
TOTP_ENV = "LEANQA_SIGNIN_TOTP_SECRET"  # an authenticator secret: a fresh code at every sign-in that asks for one


@dataclass
class LoginScreen:
    """What a sign-in step asks for."""

    fields: list[dict[str, Any]]
    submit: dict[str, Any] | None
    error: str = ""
    heading: str = ""

    @property
    def kinds(self) -> list[str]:
        return [k for k in KINDS if any(f["kind"] == k for f in self.fields)]

    @property
    def signature(self) -> str:
        return ",".join(sorted(f["selector"] for f in self.fields))


@dataclass
class AuthState:
    """Per-run sign-in state; lives on the RunContext."""

    values: dict[str, str] = field(default_factory=dict)
    remembered_otp: bool = False  # a fixed code (development) can be reused; a real one-time code cannot
    skipped: bool = False  # the user chose to continue without signing in
    failed: str = ""  # why signing in gave up (shown in the coverage report)
    relogins: int = 0
    prompts: int = 0  # how many times the person was asked for details in this run
    signed_in_at: str = ""
    protected: str = ""  # an address that showed the sign-in screen before signing in and opened after it
    flow_pages: set[str] = field(default_factory=set)  # paths that lead to sign-in even with a live session
    # Values read from the project's code (seeded accounts, a fixed development code), tried before asking anyone.
    candidates: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    guessed: dict[str, str] = field(default_factory=dict)  # kind -> where the value being tried came from
    guesses: int = 0
    agent_asked: set[str] = field(default_factory=set)  # "account", "otp": asked the coding agent once per run
    agent_given: set[str] = field(default_factory=set)  # kinds answered through a SIGNIN request of an agent run
    refused: str = ""  # why the coding agent's account did not let LeanQA in, said with the next SIGNIN request
    role: str = ""  # a role declared in the project file: its values are fixed, nobody is asked for others
    totp_secret: str = ""  # an authenticator secret (engine.totp): codes are made, not asked for
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @classmethod
    def load(cls, project_settings: dict[str, Any]) -> AuthState:
        state = cls()
        stored = project_settings.get("signin") or {}
        for kind in KINDS:
            value = os.environ.get(ENV[kind]) or (stored.get(kind) if isinstance(stored, dict) else None)
            if value:
                state.values[kind] = str(value)
        state.remembered_otp = "otp" in state.values
        return state

    def use_code_values(self, ctx: RunContext, screen: LoginScreen, missing: list[str]) -> list[str]:
        """Fill what the screen asks for from the project's code, if it has it. Returns the kinds filled."""
        filled = []
        for kind in missing:
            options = self.candidates.get(kind) or []
            if kind == "identifier":
                wanted = _label(kind, screen)
                options = [o for o in options if _fits_identifier(o[0], wanted)]
            if not options or self.guesses >= MAX_GUESSES:
                continue
            value, source = options[0]
            self.candidates[kind] = [o for o in self.candidates.get(kind, []) if o[0] != value]
            self.values[kind] = value
            self.guessed[kind] = source
            if kind == "otp":
                self.remembered_otp = True  # a development code stays the same
            shown = value if kind == "identifier" else "••••"
            ctx.log(f"using {LABELS[kind].lower()} {shown} found in {source}")
            filled.append(kind)
        return filled


# --- recognising a sign-in screen ---------------------------------------------------------------------------
async def probe(page: Page) -> dict[str, Any] | None:
    try:
        return await page.evaluate(js.LOGIN_PROBE)
    except Exception:
        return None


def classify(data: dict[str, Any] | None, url: str, *, redirected: bool) -> tuple[LoginScreen | None, bool]:
    """Decide from the page alone. Returns ``(screen, ambiguous)``: an ambiguous screen may be asked about."""
    if not data or data.get("signup"):
        return None, False
    fields = data.get("fields") or []
    if not fields:
        return None, False
    screen = LoginScreen(fields=fields, submit=data.get("submit"), error=data.get("error") or "",
                         heading=data.get("heading") or "")
    kinds = screen.kinds
    other = int(data.get("other") or 0)
    if "password" in kinds:
        # One password field plus at most a couple of extras (e.g. "remember me" is a checkbox, not counted).
        return (screen, False) if other <= 2 else (None, False)
    if other > 2:
        return None, False  # a long form with a phone field is a contact or checkout form
    signals = 0
    if SIGNIN_PATH.search(urlsplit(url).path):
        signals += 1
    if redirected:
        signals += 1
    if SIGNIN_WORDS.search(f"{screen.heading} {data.get('title') or ''}"):
        signals += 1
    if screen.submit and SIGNIN_WORDS.search(screen.submit.get("text") or ""):
        signals += 1
    if "otp" in kinds and (signals or len([f for f in fields if f["kind"] == "otp"]) >= 4):
        return screen, False
    if signals >= 2:
        return screen, False
    if signals == 1:
        return None, True
    return None, False


async def detect(page: Page, ctx: RunContext, *, redirected: bool) -> LoginScreen | None:
    """Is the page a sign-in screen? Decided locally; only an unclear case reaches the cheapest model."""
    data = await probe(page)
    screen, ambiguous = classify(data, page.url, redirected=redirected)
    if screen or not ambiguous:
        return screen
    return await _ask_model(ctx, data or {}, page.url, redirected)


async def _ask_model(ctx: RunContext, data: dict[str, Any], url: str, redirected: bool) -> LoginScreen | None:
    ai = ctx.ai
    # No model: the coding agent that started the run (if any) decides instead of nobody.
    if ai is None or ctx.settings.ai_mode == "off" or not ai.can_ask_text(ctx.run_id):
        _note_model(ctx, "no text model is configured", url)
        return None
    fields = "\n".join(f"- {f['kind']} field ({f['type']}): {f['label']}" for f in data.get("fields") or [])
    prompt = (
        "Is this web page a sign-in (login) screen, where a user identifies themselves to get into the app?\n"
        f"Address: {urlsplit(url).path}{' (the app redirected here from another address)' if redirected else ''}\n"
        f"Title: {data.get('title', '')}\nHeadings: {data.get('heading', '')}\nInputs:\n{fields}\n"
        f"Main button: {(data.get('submit') or {}).get('text', '')}\nOther inputs: {data.get('other', 0)}\n"
        'Answer with JSON only: {"login": true | false}'
    )
    answer = await ai.ask_json("detect_signin", prompt, run_id=ctx.run_id, project_id=ctx.project["id"],
                               max_tokens=60,
                               accept=lambda v: isinstance(v, dict) and isinstance(v.get("login"), bool))
    if answer is None:
        _note_model(ctx, f"the text model gave no usable answer ({ai.explain_failure(ctx.run_id)})", url)
        return None
    if not answer["login"]:
        return None
    return LoginScreen(fields=data.get("fields") or [], submit=data.get("submit"), error=data.get("error") or "",
                       heading=data.get("heading") or "")


def _note_model(ctx: RunContext, reason: str, url: str = "") -> None:
    ctx.notice(
        "signin-unclear", "A page might be a sign-in screen, but LeanQA could not tell",
        f"The page has a lone phone or email field and little else that says “sign in”, and {reason}. It was treated "
        "as a normal page, so pages behind it may not have been tested. For better accuracy, add a cheap text model "
        "in Settings → AI (for example gemini-3.5-flash-lite, or a free local Ollama model), or add sign-in details "
        "in the project's settings.", needs_model="text", url=url,
    )


def secret(ctx: RunContext, name: str) -> str:
    """A named value from the run's secrets (given for the run, signin.env_file), else the environment."""
    if ctx.secret_store is not None:
        return ctx.secret_store.get(name) or ""
    return os.environ.get(name, "")


def auth_state(ctx: RunContext) -> AuthState:
    if ctx.auth is None:
        ctx.auth = AuthState.load(ctx.project_settings)
        for kind, name in ENV.items():
            if kind not in ctx.auth.values and ctx.secret_store is not None:
                value = ctx.secret_store.get(name)
                if value:
                    ctx.auth.values[kind] = value
        ctx.auth.totp_secret = secret(ctx, TOTP_ENV)
        if ctx.project_settings.get("signin_from_code") is not False and _local(ctx.base_url):
            from ..analyzer.data_hints import signin_candidates

            data = ((ctx.project or {}).get("analysis") or {}).get("data")
            ctx.auth.candidates = signin_candidates(data)
        for kind in ("password", "otp", "extra"):
            ctx.add_secret(ctx.auth.values.get(kind))
    return ctx.auth


ROLE_ENV = {"identifier": "identifier_env", "password": "password_env", "otp": "otp_env", "extra": "extra_env"}


def has_password_path(spec: Any) -> bool:
    """Does the role name any environment variable to sign in with (so the sign-in form is a way in)?"""
    return any(getattr(spec, attr, "") for attr in (*ROLE_ENV.values(), "totp_env"))


def role_state(ctx: RunContext, role: str, spec: Any) -> tuple[AuthState | None, str]:
    """The sign-in state of a declared role, its values read from the environment variables the project file
    names. Returns ``(state, problem)``; a problem (a variable that is not set) means the role cannot sign in."""
    state = AuthState(role=role)
    missing = []
    for kind, attr in ROLE_ENV.items():
        name = getattr(spec, attr, "") or ""
        if not name:
            continue
        value = secret(ctx, name)
        if not value:
            missing.append(name)
            continue
        state.values[kind] = value
        if kind != "identifier":
            ctx.add_secret(value)
    if missing:
        return None, (f"{', '.join(missing)} not set (pass it in `secrets`, put it in signin.env_file, or set it "
                      "in the LeanQA server's environment)")
    if getattr(spec, "totp_env", ""):
        state.totp_secret = secret(ctx, spec.totp_env)
        if not state.totp_secret:
            return None, (f"{spec.totp_env} not set (pass it in `secrets`, put it in signin.env_file, or set it in "
                          "the LeanQA server's environment)")
    if not state.values:
        return None, "no environment variables are named for it (identifier_env, password_env)"
    state.remembered_otp = "otp" in state.values
    state.agent_asked = {"otp", "account"}  # a declared role never hands its sign-in to anyone else
    return state, ""


def _local(url: str) -> bool:
    """Development codes and seeded accounts only exist on the developer's own machine."""
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal") or host.endswith(
        (".localhost", ".local", ".test"))


def _fits_identifier(value: str, wanted: str) -> bool:
    if wanted == "Phone number":
        return bool(re.fullmatch(r"\+?\d{9,14}", value))
    if wanted == "Email":
        return "@" in value
    return True


# --- signing in -----------------------------------------------------------------------------------------------
async def ensure_signed_in(page: Page, ctx: RunContext, session: BrowserSession | None, screen: LoginScreen, *,
                           wanted: str = "", verify: str = "") -> bool:
    """Sign in on the screen that is showing. Returns ``True`` when the app let us in.

    ``verify`` (or ``wanted``) is an address that showed the sign-in screen before: it is opened again afterwards,
    and if it still shows the sign-in screen the app did not really let us in, whatever the screen said.
    """
    state = auth_state(ctx)
    if state.skipped or state.failed:
        return False
    async with state.lock:
        if state.skipped or state.failed:
            return False
        if ctx.signed_in and state.relogins >= 1:
            return False
        was_signed_in = ctx.signed_in
        target = wanted or verify
        if was_signed_in and target and await _session_alive(page, ctx, state, target):
            path = urlsplit(target).path or "/"
            if path in state.flow_pages:
                return False
            state.flow_pages.add(path)
            ctx.log(f"{path} leads to the sign-in screen, but the session is still alive: it is a step of the "
                    "sign-in flow (it needs data from the previous step) or an area with its own sign-in, not a lost "
                    "session")
            return False
        if was_signed_in:
            ctx.notice(
                "session-lost", "The app asked to sign in again during the run",
                f"LeanQA signed in at {state.signed_in_at or 'the start'}, but {page.url} showed the sign-in screen "
                "again. The session may expire quickly, or some pages need another role. LeanQA signs in once more; "
                "if it happens again, the remaining pages are tested signed out.", url=page.url,
            )
        previous = ctx.signing_in, ctx.scenario
        ctx.signing_in = True
        ctx.log(f"{urlsplit(page.url).path or '/'} is a sign-in screen; signing in")
        try:
            ok = await _login(page, ctx, state, screen)
        finally:
            ctx.signing_in = previous[0]
        if not ok:
            return False
        if target and not await _verified(page, ctx, target):
            state.failed = ("the app accepted the details, but still showed the sign-in screen when "
                            f"{urlsplit(target).path or '/'} was opened again")
            ctx.log(f"signing in did not stick: {state.failed}", "warning")
            ctx.notice(
                "signin-not-kept", "Signing in looked successful, but the app still treats the browser as signed out",
                f"After the sign-in steps, {target} showed the sign-in screen again. LeanQA stopped trying, so it "
                "does not ask for details again and pages behind sign-in are reported as not tested. Common causes: "
                "the code or password was wrong without an error on screen, the app keeps the session somewhere the "
                "test browser does not (another domain, a blocked cookie), or an extra step (a dialog, terms to "
                "accept) was not completed. Adding sign-in steps in the project's settings makes this exact.",
                url=page.url,
            )
            return False
        if was_signed_in:
            state.relogins += 1
        if target and not state.protected:
            state.protected = target
        ctx.signed_in = True
        state.signed_in_at = page.url
        _remember_agent_account(ctx, state)
        if session is not None:
            await session.remember_state()
        ctx.log(f"signed in (now on {page.url})")
        return True


def session_ended(ctx: RunContext, where: str = "") -> str:
    """What to say when a signed-in run suddenly shows the sign-in screen: the session ended, not the app failing."""
    before = [r for r in list(ctx.recent_requests) if not SIGNIN_PATH.search(urlsplit(r.split(" ", 1)[-1]).path)]
    last = before[-1] if before else ""
    return ("the session ended during the run: the browser was signed in, but "
            + (f"{where} " if where else "the page ") + "now shows the sign-in screen"
            + (f" (last request before: {last})" if last else "")
            + ". Something signed the test out (a sign-out link, an expired or revoked session), so this is not "
              "a failure of the page itself.")


async def _session_alive(page: Page, ctx: RunContext, state: AuthState, target: str) -> bool:
    """With a session in hand, does another page that needs it still open? Then ``target`` is not a lost session."""
    path = urlsplit(target).path
    if path in state.flow_pages:
        return True
    other = next((u for u in (state.protected, state.signed_in_at)
                  if u and urlsplit(u).path != path and not SIGNIN_PATH.search(urlsplit(u).path)), "")
    if not other:
        return False
    return await _verified(page, ctx, other)


async def _verified(page: Page, ctx: RunContext, target: str) -> bool:
    """Open an address that asked to sign in before: it must not ask again."""
    from .crawler import settle

    if urlsplit(target).path != urlsplit(page.url).path:
        try:
            await page.goto(target, wait_until="domcontentloaded")
        except Exception:
            return True  # cannot tell: do not call a sign-in failed because of an unrelated error
    await settle(page, quiet_ms=2000)
    if not ctx.same_origin(page.url):
        return True
    redirected = urlsplit(page.url).path != urlsplit(target).path
    if not redirected and not SIGNIN_PATH.search(urlsplit(page.url).path):
        return True
    screen, _ = classify(await probe(page), page.url, redirected=redirected)
    if screen is None and SIGNIN_PATH.search(urlsplit(page.url).path):
        screen = await _next_step(page, ctx)  # the sign-in page may still be drawing its form
    return screen is None


CAPTCHA_JS = r"""() => {
  const shown = el => { if (!el) return false; const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const any = sel => [...document.querySelectorAll(sel)].some(shown);
  if (any('.g-recaptcha, iframe[src*="/recaptcha/api2/anchor"], iframe[src*="/recaptcha/enterprise/anchor"], '
          + 'iframe[title*="reCAPTCHA" i]')) return 'reCAPTCHA';
  if (any('.h-captcha, iframe[src*="hcaptcha.com"]')) return 'hCaptcha';
  if (any('.cf-turnstile, iframe[src*="challenges.cloudflare.com"]')) return 'Cloudflare Turnstile';
  if (any('input[name="jetpack_protect_num"], #jetpack_protect_answer')) return 'Jetpack Protect math question';
  if (any('input[name*="captcha" i], img[src*="captcha" i], img[alt*="captcha" i]')) return 'a captcha field';
  const text = (document.body && document.body.innerText || '').slice(0, 20000);
  const m = text.match(/prove (?:that )?you(?:'re| are) (?:a )?human|prove your humanity|i'?m not a robot|verify (?:that )?you(?:'re| are) (?:a )?human/i);
  return m ? `a human check (“${m[0]}”)` : '';
}"""


async def captcha_on(page: Page) -> str:
    """What kind of captcha the sign-in screen shows ("" for none). An invisible reCAPTCHA v3 badge is not one."""
    try:
        return str(await page.evaluate(CAPTCHA_JS) or "")
    except Exception:
        return ""


async def _blocked_by_captcha(page: Page, ctx: RunContext, state: AuthState) -> bool:
    kind = await captcha_on(page)
    if not kind:
        return False
    who = f"role “{state.role}”: " if state.role else ""
    state.failed = f"{who}sign-in blocked by a captcha ({kind} at {urlsplit(page.url).path or '/'})"
    ctx.log(state.failed, "warning")
    ctx.notice(
        f"signin-captcha|{state.role}", "Sign-in blocked by a captcha",
        f"{page.url} shows {kind} on the sign-in screen. LeanQA does not solve captchas, so it did not try to sign "
        f"in{' as ' + state.role if state.role else ''}; that role's scenarios are skipped and pages behind sign-in "
        "are reported as not tested. Turn the captcha off on the test site (or allow the test machine's address in "
        "the captcha or security plugin), then run again.", url=page.url,
    )
    return True


async def _login(page: Page, ctx: RunContext, state: AuthState, screen: LoginScreen) -> bool:
    from .crawler import settle

    wrong = 0
    throttled = 0
    start_url = ""
    if not state.role and signin_skipped(ctx, page.url):
        state.skipped = True  # also with details on file: the caller asked for a public run
        return False
    current: LoginScreen | None = screen
    for _ in range(MAX_STEPS):
        await ctx.checkpoint()
        if current is None:
            return True
        if "otp" in current.kinds and state.totp_secret and not state.values.get("otp"):
            await _totp_code(ctx, state)
        missing = [k for k in current.kinds if not state.values.get(k)]
        guessing = False
        if missing:
            guessing = bool(state.use_code_values(ctx, current, missing))
            missing = [k for k in current.kinds if not state.values.get(k)]
        if missing and not state.role and _public_goal(ctx, page.url):
            state.skipped = True
            return False
        if missing:
            guessing = await _from_agent(ctx, state, current, missing, page.url) or guessing
            missing = [k for k in current.kinds if not state.values.get(k)]
        if missing and not state.role and _not_asking(ctx, page.url):
            state.skipped = True
            return False
        if missing and state.role:
            state.failed = (f"role “{state.role}”: the sign-in screen asks for "
                            f"{', '.join(LABELS[k].lower() for k in missing)}, which the project file does not name")
            return False
        if missing:
            if state.prompts >= MAX_PROMPTS:
                state.failed = f"the app kept asking for sign-in details ({state.prompts} times)"
                ctx.notice(
                    "signin-too-many-prompts", "The app keeps asking for sign-in details",
                    f"LeanQA already asked you {state.prompts} times in this run and {page.url} asks again for: "
                    f"{', '.join(LABELS[k] for k in missing)}. It stopped asking so the run does not loop; pages "
                    "behind sign-in are reported as not tested. A fixed test code (Settings → Sign in) or sign-in "
                    "steps avoid this.", url=page.url,
                )
                return False
            state.prompts += 1
            # Ask once for everything this screen takes: a value that is only a guess (read from the code, or from
            # the agent) is asked too, so a wrong guess does not cost a second round of questions.
            missing = [k for k in current.kinds if k in missing or k in state.guessed]
            answer = await _ask(ctx, page.url, current, missing, page, why=state.refused)
            if answer is None:
                state.skipped = True
                ctx.declined.add("signin")
                ctx.log("continuing without signing in (no sign-in details were given)", "warning")
                if not any(code.startswith("signin") for code in ctx.notices):  # nobody was asked: already said
                    ctx.notice("signin-declined", "A page asked to sign in and no sign-in details were given, so LeanQA "
                               "did not sign in", f"{page.url} asks to sign in. It was asked once and declined; "
                               "the run does not ask again. Pages behind it are reported as not tested.",
                               url=page.url)
                return False
            state.values.update({k: v for k, v in answer.items() if v})
            for kind in answer:
                state.guessed.pop(kind, None)  # given by the person: no longer a guess
                if ctx.options.get("agent") and kind in ("identifier", "password") and answer.get(kind):
                    state.agent_given.add(kind)  # an agent's run: kept for the project once it lets LeanQA in
            for kind in ("password", "otp", "extra"):
                ctx.add_secret(answer.get(kind))
            if any(not state.values.get(k) for k in current.kinds):
                state.skipped = True
                return False
        before_url = page.url
        start_url = start_url or before_url
        from . import overlays

        await overlays.handle(page, ctx)  # an install prompt or cookie banner on top of the form
        if await _blocked_by_captcha(page, ctx, state):
            return False
        attempt_at = time.time()
        await _fill(page, current, state)
        await page.wait_for_timeout(800)
        moved = await _still_login(page, ctx)
        if page.url == before_url and moved is not None and moved.signature == current.signature:
            await _submit(page, current)  # many code screens submit by themselves once the last digit is typed
        await settle(page, quiet_ms=2000)
        await ctx.pause(0.5)
        after = await _still_login(page, ctx, start_url)
        if after is not None and after.signature == current.signature and page.url == before_url:
            await page.wait_for_timeout(1500)  # a slow request: look once more before calling it wrong
            after = await _still_login(page, ctx, start_url)
        if after is None:
            after = await _next_step(page, ctx)
        if (after is not None and after.signature == current.signature and ctx.throttled_until > attempt_at
                and throttled < MAX_THROTTLED):
            # The app answered "too many requests": the details were never judged. Wait, then send the same ones.
            await page.wait_for_timeout(300)  # the answer's body (how long to wait) is read in the background
            if ctx.throttle_wait_s > LONG_THROTTLE_S:
                hours = ctx.throttle_wait_s / 3600
                when = f"about {hours:.0f} hours" if hours >= 1.5 else f"about {ctx.throttle_wait_s / 60:.0f} minutes"
                state.failed = f"the app's sign-in limit was reached (it asks to wait {when})"
                ctx.log(f"signing in is rate-limited for {when}; not retrying", "warning")
                ctx.notice(
                    "signin-throttled", "The app's sign-in limit was reached",
                    f"{ctx.throttle_url or page.url} answered “too many requests” and asks to wait {when} (often a "
                    "daily limit of codes per phone number). The details were never checked, so no other account was "
                    "tried and pages behind sign-in are reported as not tested. Reset the limit in the test "
                    "environment (clear its cache or rate-limit store), raise it for local runs, or use another "
                    "account in the project's settings.", url=page.url,
                )
                return False
            throttled += 1
            # Limits are usually per minute: wait longer each time, or as long as the app asked.
            wait = min(max(ctx.throttled_until - time.time(), THROTTLE_WAITS[throttled - 1]), 60.0)
            ctx.log(f"the app rate-limited signing in (HTTP 429); waiting {wait:.0f}s and trying the same details again",
                    "warning")
            await page.wait_for_timeout(int(wait * 1000))
            try:
                await page.reload(wait_until="domcontentloaded")
                await settle(page, quiet_ms=2000)
                current = await _still_login(page, ctx) or current
            except Exception:
                pass
            continue
        if after is not None and after.signature == current.signature and ctx.throttled_until > attempt_at:
            state.failed = f"the app kept rate-limiting sign-in (HTTP 429, {throttled + 1} attempts)"
            ctx.notice(
                "signin-throttled", "The app kept rate-limiting sign-in",
                f"{page.url} answered “too many requests” to every sign-in attempt, even after waiting about "
                f"{int(sum(THROTTLE_WAITS))} seconds. The details were never checked, so no other account was "
                "tried. Raise the sign-in rate limit of the test environment, or start the run again later.",
                url=page.url,
            )
            return False
        if after is not None and after.signature == current.signature:
            reason = after.error or "the same sign-in screen came back"
            guessed = [k for k in current.kinds if k in state.guessed]
            if any(state.guessed.get(k) == AGENT_SOURCE for k in current.kinds):
                state.refused = (f"the test account {state.values.get('identifier', '')} from the coding agent was "
                                 f"refused: {reason[:160]}")
                ctx.log(state.refused, "warning")
            if guessing or guessed:
                state.guesses += 1
                ctx.log(f"the value from the code was not accepted ({reason}); trying the next one or asking",
                        "warning")
            else:
                wrong += 1
                ctx.log(f"signing in did not work: {reason}", "warning")
            for kind in current.kinds:  # ask again for what this step needed
                state.values.pop(kind, None)
                state.guessed.pop(kind, None)
            if "otp" in current.kinds:
                state.remembered_otp = False
            if wrong >= MAX_WRONG:
                state.failed = f"the app refused the sign-in details twice ({reason})"
                return False
        elif "otp" in current.kinds and not state.remembered_otp:
            state.values.pop("otp", None)  # a one-time code is used once
        current = after
    return current is None


async def _next_step(page: Page, ctx: RunContext) -> LoginScreen | None:
    """Still on a sign-in address but nothing to fill yet (a spinner, a code screen being drawn): wait a little for
    the next step instead of calling it done."""
    waited = 0.0
    while waited < SETTLE_S and ctx.same_origin(page.url) and SIGNIN_PATH.search(urlsplit(page.url).path):
        await page.wait_for_timeout(500)
        waited += 0.5
        screen = await _still_login(page, ctx)
        if screen is not None:
            return screen
    return None


async def _still_login(page: Page, ctx: RunContext, start_url: str = "") -> LoginScreen | None:
    """The next step of a sign-in in progress, if any. Being in the middle of signing in counts as one sign.

    Once the app has moved to an address that is not a sign-in address, it most likely let us in: that page (the
    app's home, a dashboard) can have a field that looks like a code, so it only counts as another sign-in step
    with clear evidence (a password, a row of code boxes, a one-time-code field, or sign-in words).
    """
    data = await probe(page)
    path = urlsplit(page.url).path
    left = bool(start_url) and path != urlsplit(start_url).path and not SIGNIN_PATH.search(path)
    if not left:
        screen, _ = classify(data, page.url, redirected=True)
        return screen
    screen, _ = classify(data, page.url, redirected=False)
    if screen is None or "password" in screen.kinds:
        return screen
    return screen if _clearly_a_step(data or {}, screen) else None


def _clearly_a_step(data: dict[str, Any], screen: LoginScreen) -> bool:
    otp = [f for f in screen.fields if f["kind"] == "otp"]
    if len(otp) >= 4 or any("one-time-code" in (f.get("label") or "") for f in otp):
        return True
    words = f"{screen.heading} {data.get('title') or ''} {(screen.submit or {}).get('text') or ''}"
    return bool(SIGNIN_WORDS.search(words))


async def _fill(page: Page, screen: LoginScreen, state: AuthState) -> None:
    otp_boxes = sorted([f for f in screen.fields if f["kind"] == "otp"], key=lambda f: f.get("top", 0))
    for item in screen.fields:
        if item["kind"] == "otp" and len(otp_boxes) > 1:
            continue
        value = state.values.get(item["kind"], "")
        locator = page.locator(item["selector"]).first
        try:
            await locator.fill(value, timeout=5000)
        except Exception:
            try:  # masked inputs (phone formats) can refuse fill(): type it like a person
                await human.click(page, locator, None, timeout=3000)
                await page.keyboard.type(value, delay=30)
            except Exception:
                continue
    if len(otp_boxes) > 1:  # one box per digit: most components move to the next box by themselves
        code = state.values.get("otp", "")
        try:
            await human.click(page, page.locator(otp_boxes[0]["selector"]).first, None, timeout=3000)
            await page.keyboard.type(code, delay=60)
        except Exception:
            for box, digit in zip(otp_boxes, code, strict=False):
                try:
                    await page.locator(box["selector"]).first.fill(digit, timeout=2000)
                except Exception:
                    break


async def _submit(page: Page, screen: LoginScreen) -> None:
    submit = screen.submit
    if submit:
        button = page.locator(submit["selector"]).first
        for _ in range(10):  # buttons are often enabled only after the input is validated
            try:
                if not await button.is_disabled(timeout=500):
                    break
            except Exception:
                break
            await page.wait_for_timeout(200)
        try:
            await human.click(page, button, None, timeout=5000)
            return
        except Exception:
            pass
    last = screen.fields[-1]["selector"] if screen.fields else None
    if last:
        try:
            await page.locator(last).first.press("Enter", timeout=3000)
        except Exception:
            pass


AGENT_SOURCE = "the coding agent"


async def _from_agent(ctx: RunContext, state: AuthState, screen: LoginScreen, missing: list[str], url: str) -> bool:
    """Before asking a person: the coding agent behind the run may know a test account (seeders, the database) or
    read the one-time code that was just sent (database, log, mail catcher). Asked once each per run, and only for
    an app on this machine. Returns whether a value was filled in."""
    if ctx.ask_agent is None or not _local(ctx.base_url) or (ctx.options.get("given_only") and not state.role):
        return False
    from ..ai.router import parse_json

    filled = False
    if "otp" in missing and "otp" not in state.agent_asked:
        state.agent_asked.add("otp")
        who = state.values.get("identifier", "")
        code = await ctx.ask_agent(
            "db_query",
            f"The sign-in screen at {url} asks for the verification code that was just sent"
            + (f" to {who}" if who else "") + ". Read the newest code from the app's development database (or its "
            "log or mail catcher) and answer with the code only.",
            payload={"url": url, "identifier": who}, expects="text",
            validate=lambda a: "" if re.fullmatch(r"[A-Za-z0-9-]{3,12}", a.strip()) else "send the code alone",
        )
        if code:
            state.values["otp"] = code.strip()
            ctx.add_secret(state.values["otp"])
            state.guessed["otp"] = AGENT_SOURCE
            ctx.log("using the verification code the coding agent read")
            filled = True
    # The account is one pair: when the screen lacks either value, the agent's answer gives both and replaces the
    # other one (a seeded email from the code next to the agent's password is nobody's account).
    pair = [k for k in ("identifier", "password") if k in screen.kinds]
    need = [k for k in pair if k in missing]
    if need and "account" not in state.agent_asked:
        state.agent_asked.add("account")
        label = _label("identifier", screen).lower()

        def usable(answer: str) -> str:
            parsed = parse_json(answer)
            if not isinstance(parsed, dict):
                return 'answer with JSON like {"identifier": "...", "password": "..."}'
            absent = [k for k in need if not str(parsed.get(k) or "").strip()]
            return f"{' and '.join(absent)} missing" if absent else ""

        answer = await ctx.ask_agent(
            "test_account",
            f"The app at {url} asks to sign in with: {', '.join(LABELS[k].lower() for k in screen.kinds)}. Give a "
            "test account that exists in the development database (from the seeders, or one you create).",
            payload={"url": url, "identifier_kind": label, "fields": screen.kinds}, expects="json", validate=usable,
        )
        parsed = parse_json(answer) if answer else None
        if isinstance(parsed, dict):
            replaced = []
            for kind in pair:
                value = str(parsed.get(kind) or "").strip()
                if not value:
                    continue
                if kind not in missing and state.values.get(kind) != value:
                    replaced.append(f"{LABELS[kind].lower()} {state.values[kind] if kind == 'identifier' else '••••'}"
                                    f" from {state.guessed.get(kind) or 'the settings'}")
                state.values[kind] = value
                if kind == "password":
                    ctx.add_secret(value)
                state.guessed[kind] = AGENT_SOURCE
            ctx.log(f"using the test account {state.values.get('identifier', '')} the coding agent gave"
                    + (f" (instead of the {' and '.join(replaced)})" if replaced else ""))
            filled = True
    return filled


async def _totp_code(ctx: RunContext, state: AuthState) -> None:
    """The screen asks for a verification code and an authenticator secret is known: make the current code."""
    from . import totp

    try:
        left = totp.seconds_left(state.totp_secret)
        if left < 3:
            await asyncio.sleep(left + 0.2)  # the code is about to change: send the next one, not a stale one
        state.values["otp"] = totp.code(state.totp_secret)
    except totp.BadSecret as exc:
        ctx.log(f"cannot make a verification code: {exc} ({TOTP_ENV} or the role's totp_env)", "warning")
        return
    ctx.add_secret(state.values["otp"])
    ctx.log("using a verification code made from the authenticator secret (TOTP)")


GOAL_NEEDS_SIGNIN = re.compile(r"sign[ -]?(in|up)|log[ -]?in|account|admin|dashboard|profile|password|member|role", re.I)


def signin_skipped(ctx: RunContext, url: str = "") -> bool:
    """The caller asked not to sign in (signin="skip", or a goal that says so): nobody is asked, not the person and
    not the coding agent, and LeanQA goes on without an account."""
    if ctx.options.get("signin") != "skip":
        return False
    ctx.log(f"not signing in{' at ' + url if url else ''}: the caller asked to skip sign-in", "info")
    ctx.notice("signin-skip-asked", "Sign-in was skipped because the caller asked",
               f"{url or 'A page'} asks to sign in. The run was started with sign-in skipped (signin=\"skip\", or "
               "a goal that says so), so nobody was asked for an account and pages behind sign-in are reported as "
               "not tested. Pass signin=\"ask\" to be asked instead.", url=url, level="info")
    return True


def _public_goal(ctx: RunContext, url: str) -> bool:
    """A goal-driven run on a public start page, with no account or role declared and a goal that says nothing of
    signing in: a sign-in page met on the way is left alone, nobody is asked (round 14: a public storefront asked
    for an account)."""
    from ..scenarios.intent import without_negated

    goal = str(ctx.options.get("goal") or "")
    roles = ctx.spec is not None and bool(ctx.spec.signin.roles)
    # "Skip sign-in" does not need an account: only what the goal asks to test counts.
    if not goal or not ctx.start_public or roles or GOAL_NEEDS_SIGNIN.search(without_negated(goal)):
        return False
    if ctx.options.get("given_only"):
        return False  # only the agent's scenarios run: _not_asking says so with its own notice (R8)
    ctx.log(f"not signing in at {url}: the start page is public and the goal does not need an account", "info")
    ctx.notice("signin-not-needed", "A page asked to sign in; the goal is about public pages, so LeanQA did not "
               "sign in", f"{url} asks to sign in. The start page opened without an account and the goal does not "
               "mention one, so pages behind sign-in are reported as not tested. Declare a role in leanqa.yml "
               "(signin.roles) or mention signing in in the goal to test them.", url=url, level="info")
    return True


def _not_asking(ctx: RunContext, url: str) -> bool:
    """Sign-in details are missing and nobody should be asked for them: the agent declined to give a test account
    (one decline ends sign-in for the run, it is not followed by a SIGNIN request for the same login), or the run
    is only the scenarios the agent gave, none of them for a role (they sign in themselves if they need to)."""
    if "test_account" in ctx.declined:
        ctx.log("continuing without signing in: the coding agent declined to give a test account", "warning")
        ctx.notice("signin-declined", "A page asked to sign in and the coding agent had no test account, so LeanQA "
                   "did not sign in", f"{url} asks to sign in. Pages behind it are reported as not tested. Give an "
                   "account in leanqa.yml (signin.roles) or a scenario that signs in, to test them.", url=url)
        return True
    if ctx.options.get("given_only") and not (ctx.spec is not None and ctx.spec.unattended):
        # (an unattended run asks nobody anyway: core.ask_credentials says so with its own notice)
        ctx.log("continuing without signing in: only the given scenarios run, and none names a role", "warning")
        ctx.notice("signin-skipped", "A page asked to sign in; only your scenarios run, so LeanQA did not sign in",
                   f"{url} asks to sign in. A scenario that needs it can sign in itself (fill the form, with the "
                   "password as ${NAME} and secrets={NAME: ...}) or name a role declared in leanqa.yml.", url=url,
                   level="info")
        return True
    return False


def _remember_agent_account(ctx: RunContext, state: AuthState) -> None:
    """An account from the agent (a test_account answer, or a SIGNIN answer in a run the agent started) let LeanQA
    in: keep it in the project's settings, so the next run is not asked again."""
    if state.role:
        return  # a role's account comes from the project file
    kinds = [k for k in ("identifier", "password") if state.values.get(k)
             and (state.guessed.get(k) == AGENT_SOURCE or k in state.agent_given)]
    project = ctx.db.get("projects", ctx.project["id"]) if kinds else None
    if not project:
        return
    settings = dict(project.get("settings") or {})
    settings["signin"] = {**(settings.get("signin") or {}), **{k: state.values[k] for k in kinds}}
    ctx.db.update("projects", project["id"], {"settings": settings})
    ctx.log(f"kept the account {state.values.get('identifier', '')} for this project: the next run signs in "
            "without asking")


async def _ask(ctx: RunContext, url: str, screen: LoginScreen, missing: list[str],
               page: Page | None = None, why: str = "") -> dict[str, str] | None:
    if ctx.ask_credentials is None:
        return None
    fields = [{"kind": k, "label": _label(k, screen), "secret": k != "identifier"} for k in missing]
    note = why or screen.heading or ""
    waiting = " and ".join(f["label"].lower() for f in fields)
    marked = [f["selector"] for f in screen.fields if f["kind"] in missing][:1]
    if page is not None:  # show, in the test browser and its live view, what the run is waiting for
        for selector in marked:
            try:
                await page.evaluate(js.HIGHLIGHT_ON, selector)
            except Exception:
                pass
        by_agent = bool(ctx.options.get("agent"))
        await ctx.bar(page, **{"scenario": "Waiting for the coding agent" if by_agent else "Waiting for you",
                               "status": "waiting", "index": 0, "total": 0,
                               "step": f"Waiting for the coding agent to give the {waiting}." if by_agent
                               else f"Type the {waiting} in the LeanQA panel (or the terminal)."})
    try:
        return await ctx.ask_credentials(url, fields, note)
    finally:
        if page is not None:
            for selector in marked:
                try:
                    await page.evaluate(js.HIGHLIGHT_OFF, selector)
                except Exception:
                    pass
            await ctx.bar(page, **{"scenario": "Sign in", "status": "running", "step": "signing in", "index": 0,
                                   "total": 0})



def _label(kind: str, screen: LoginScreen) -> str:
    field_ = next((f for f in screen.fields if f["kind"] == kind), None)
    if kind == "extra" and field_ and field_["label"]:
        return field_["label"][:60]
    if kind == "identifier" and field_:
        if field_["type"] == "tel" or re.search(r"phone|mobile|tel", field_["label"], re.I):
            return "Phone number"
        if field_["type"] == "email" or "mail" in field_["label"]:
            return "Email"
    return LABELS[kind]


# --- who is signed in ----------------------------------------------------------------------------------------------
# Addresses many apps answer with the signed-in user (Laravel Sanctum's /api/user, Rails, Django, Next.js...).
WHOAMI_PATHS = ("/api/user", "/api/me", "/api/auth/me", "/api/auth/user", "/api/v1/me", "/api/profile", "/me",
                "/user", "/api/auth/session")
WHOAMI_JS = r"""async (urls) => {
  const out = [];
  for (const url of urls) {
    try {
      const r = await fetch(url, {credentials: 'include', headers: {'Accept': 'application/json',
                                  'X-Requested-With': 'XMLHttpRequest'}});
      const type = r.headers.get('content-type') || '';
      if (r.ok && /json|text\/plain/.test(type)) out.push((await r.text()).slice(0, 20000));
    } catch (e) {}
  }
  return out;
}"""


def _names(text: str, value: str) -> bool:
    """Does the text name this identifier as a whole word (not "admin" inside "Admin panel"... unless it is it)?"""
    return bool(re.search(r"(?<![\w.@+-])" + re.escape(value) + r"(?![\w@-]|\.\w)", text or "", re.I))


def _distinctive(value: str) -> bool:
    """An identifier that names one account wherever it appears: an email, a phone number, a long user name."""
    return "@" in value or sum(ch.isdigit() for ch in value) >= 6 or len(value) >= 10


def mask(value: str) -> str:
    """An identifier shown without giving it away: a***@example.com, 0912***43."""
    if "@" in value:
        name, _, domain = value.partition("@")
        return f"{name[:1]}***@{domain}"
    return value[:3] + "***" + value[-2:] if len(value) > 6 else "***"


async def verify_identity(page: Page, ctx: RunContext, role: str, spec: Any) -> dict[str, Any]:
    """Check that the account signed in is the role's own. Looks for the role's identifier (or ``identity``) in the
    answer of ``identity_url``, else in common "current user" endpoints and the page's text.

    Returns ``{"status": "confirmed" | "unconfirmed" | "mismatch", "shown": masked identifier, "where": source,
    "problem": text}``. With ``identity_url`` or ``identity`` declared the check is strict: not found is a failure.
    Without, only finding another declared role's identifier (and not this one's) is a failure."""
    state = ctx.auth
    expect = (spec.identity or (state.values.get("identifier") if state else "") or "").strip()
    others: dict[str, str] = {}
    for name, other in (ctx.spec.signin.roles.items() if ctx.spec is not None else []):
        if name != role and other.identifier_env:
            value = secret(ctx, other.identifier_env)
            if value and value.strip().lower() != expect.lower():
                others[name] = value.strip()
    strict = bool(spec.identity_url or spec.identity)
    sources: list[tuple[str, str]] = []
    urls = [ctx.resolve(spec.identity_url)] if spec.identity_url else [ctx.resolve(p) for p in WHOAMI_PATHS]
    try:
        bodies = await page.evaluate(WHOAMI_JS, urls)
    except Exception:
        bodies = []
    sources += [("identity_url" if spec.identity_url else "current-user endpoint", b) for b in bodies or []]
    if not spec.identity_url:
        try:
            sources.append(("page", await page.evaluate("() => document.body ? document.body.innerText : ''")))
        except Exception:
            pass
    result: dict[str, Any] = {"status": "unconfirmed", "shown": mask(expect) if expect else "", "where": "",
                              "problem": ""}
    if not expect:
        result["problem"] = "no identifier to look for (set signin.roles.<role>.identity)"
        if strict:
            result["status"] = "mismatch"
        return result
    trusted = strict or _distinctive(expect)
    for where, text in sources:
        if _names(text, expect) and (trusted or where != "page"):
            result.update(status="confirmed", where=where)
            return result
    for where, text in sources:
        for name, value in others.items():
            if _distinctive(value) and _names(text, value):
                result.update(status="mismatch", where=where,
                              problem=f"signed in as “{name}” ({mask(value)}), not “{role}” ({mask(expect)})")
                return result
    if strict:
        result.update(status="mismatch", where="identity_url" if spec.identity_url else "page",
                      problem=f"{mask(expect)} was not found in "
                              + (f"the answer of {spec.identity_url}" if spec.identity_url else "the page"))
    return result
