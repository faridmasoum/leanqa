"""Executes scenarios in a real browser and turns what happens into results and issues."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from playwright.async_api import Page

from ..ai.router import parse_json
from ..db import new_id
from ..scenarios import scope as scoping
from ..scenarios.model import SCOPED_TEXT, SECRET_FIELD, VIEWPORTS, Scenario, Step, Target, statuses
from . import auth, fields, hostload, human, js, overlays, sidefx, steps
from .auth import session_ended
from .browser import BrowserManager, BrowserSession
from .checks import flows, weight
from .checks.forms import back_to_start, forms_allowed, fuzz_forms
from .checks.monitor import PageMonitor
from .checks.page import audit_page
from .context import (
    GATEWAY_STATUSES,
    ISSUE_HTML_KEY,
    RunCancelled,
    RunContext,
    audit_blocking,
    issue_origin,
    route_key,
    url_key,
)
from .crawler import BrowserGone, _body_excerpt, crawl, is_closed_error, settle
from .locator import KINDS, StepNotShown, TargetNotFound, build_locators, resolve, testid_attribute
from .netlog import NetLog
from .network import NetworkGuard

NAVIGATING = {"goto", "click", "dblclick", "press", "select", "back", "forward", "reload", "check", "uncheck"}
NEEDS_PAGE = {"crawl", "audit", "fuzz_forms", "keyboard_nav", "slow_network", "nav_resilience", "ask_vision",
              "offline", "unused_code", "memory", "inspect", "expect_storage", "expect_no_console_errors",
              "expect_image_text"}


class StepFailed(Exception):
    pass


class ToolMissed(StepFailed):
    """A check failed although the browser shows what it looked for: LeanQA's own lookup is wrong (cause "tool")."""


class EnvironmentProblem(StepFailed):
    """The address did not answer fully twice (a gateway or tunnel error, a load that never finished): neither the
    app's code nor the scenario (cause "environment")."""



class UnverifiedExpectation(StepFailed):
    """A check a model wrote failed and the same check has never been seen to hold (in this run or an earlier one):
    the guess is unverified, so it says nothing about the app (cause "scenario")."""


class RedirectedExpectation(StepFailed):
    """An expect_url names an address the app moves away from by design (a redirect): the scenario expects what the
    app replaces, whoever wrote it (cause "scenario")."""


class StepSkipped(Exception):
    pass


class SignInBlocked(StepSkipped):
    """The page needs a sign-in that cannot happen in this run (a captcha, a refused account): the scenario is not
    tested, rather than failed on the sign-in page."""


async def execute_run(ctx: RunContext, scenarios: list[tuple[str, str, Scenario]], browser: BrowserManager,
                      earlier: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run ``(scenario_id, source, scenario)`` items one after another in a single browser session. ``earlier``:
    results of the same run from before it was interrupted (a resumed run counts them too)."""
    started = time.time()
    human.current.set(ctx)
    first = hostload.note(ctx)
    if first is not None and first["busy"]:
        ctx.log(f"this machine is busy (load {first['load1']:g} on {first['cpus']} CPUs): timings measured in this "
                "run are unreliable", "warning")
    project_settings = ctx.project_settings
    session = await _open_browser(ctx, browser, project_settings)
    ctx.log(
        "browser ready"
        + (" with the companion extension" if session.with_extension else "")
        + (" (headless)" if ctx.settings.headless else "")
    )
    results: list[dict[str, Any]] = []
    cancelled = False
    ctx.session = session
    roles = declared_roles(ctx)
    await _install_guards(ctx, session)
    _attach_netlog(ctx, session)
    _load_held(ctx)
    try:
        await preflight(ctx, session)
        ctx.progress.set_phase("signing in")
        ctx.progressed(force=True)
        if roles:
            from .auth import AuthState

            ctx.auth = AuthState(skipped=True)  # the public part of the run stays signed out
            ctx.log(f"roles declared: {', '.join(roles)}; public pages are tested signed out first")
        else:
            await signin(ctx, session)
        ctx.progress.set_phase("scenarios")
        if ctx.base_url:  # what the start page and signing in stored is not the first scenario's starting state
            parts = urlsplit(ctx.base_url)
            await session.reset_state(f"{parts.scheme}://{parts.netloc}")
            ctx.log(f"storage of {parts.netloc} cleared before the first scenario (the sign-in, if any, is kept)")
        current_role = ""
        failed_roles = ctx.failed_roles
        for index, (scenario_id, source, scenario) in enumerate(scenarios, 1):
            result: dict[str, Any] | None = None
            for attempt in range(2):  # a scenario cut short by closing the window runs again once
                try:
                    await ctx.checkpoint()
                except RunCancelled:
                    cancelled = True
                    break
                if not await session.alive():
                    try:
                        session = await _reopen(ctx, browser, session, project_settings)
                    except RunCancelled:
                        cancelled = True
                        break
                    if roles and current_role in roles and current_role not in failed_roles:
                        problem = await sign_in_as(ctx, session, current_role)  # the new window is signed out
                        if problem:
                            failed_roles[current_role] = problem
                if roles and scenario.role != current_role:
                    await _finish_group(ctx, current_role)
                    current_role = scenario.role
                    if current_role not in roles:
                        failed_roles[current_role] = "it is not declared in the project file (signin.roles)"
                    elif current_role not in failed_roles:
                        problem = await sign_in_as(ctx, session, current_role)
                        if problem:
                            failed_roles[current_role] = problem
                if scenario.role and scenario.role in failed_roles:
                    result = _skipped(ctx, scenario_id, source, scenario, index, len(scenarios),
                                      f"role “{scenario.role}” could not sign in: {failed_roles[scenario.role]}")
                    break
                if scenario.fresh and scenario.signed_in:
                    origin = f"{urlsplit(ctx.base_url).scheme}://{urlsplit(ctx.base_url).netloc}" if ctx.base_url \
                        else ""
                    await session.fresh_start(origin)
                    ctx.log(f"“{scenario.name}” starts fresh: a new tab, no storage of earlier scenarios")
                run_one = _run_signed_out if not scenario.signed_in else _run_scenario
                result = await run_one(ctx, session, scenario_id, source, scenario, index, len(scenarios))
                if result["status"] == "cancelled" or attempt or await session.alive():
                    break
                ctx.db.delete("results", result["id"])  # the cut-short attempt is replaced by the next one
                result = None  # the row is gone: if the next attempt never produces one (a cancel), none is counted
                ctx.log(f"the window was closed during “{scenario.name}”; it runs again once the window is back "
                        "(the cut-short result is dropped from the run)")
            if result is not None:
                results.append(result)
            if cancelled or (result is not None and result["status"] == "cancelled"):
                cancelled = True
                break
        if roles and not cancelled:
            await _finish_group(ctx, current_role)
        if not cancelled and ctx.spec is not None and ctx.spec.also_hosts:
            from .checks import hosts

            ctx.progress.set_phase("other hosts")
            try:
                await hosts.compare(ctx, session)
            except Exception as exc:
                ctx.log(f"comparing the other hosts stopped: {str(exc).splitlines()[0][:160]}", "warning")
    finally:
        await ctx.bar(session.page, status="finished", step="cancelled" if cancelled else "done")
        ctx.session = None
        if session.popups:
            ctx.log(f"the app opened {len(session.popups)} new tabs; LeanQA closed them and kept testing in its own "
                    "tab: " + ", ".join(session.popups[:5]))
        for guard in (ctx.guard, ctx.write_guard):
            if guard is not None:
                await guard.remove()
        await _close_netlog(ctx)  # every ending: passed, failed, cancelled or stopped by an error
        if not roles and ctx.signed_in and not cancelled:
            ctx.session = session
            await _keep_cookies(ctx, "signed in")
            ctx.session = None
        if roles:
            await session.forget_state(_origin_of(ctx.base_url))
        await session.close()

    for issue in ctx.issues.values():  # persist occurrence counts gathered after the first sighting
        if issue["details"].get("occurrences") or issue["details"].get("roles"):
            ctx.db.update("issues", issue["id"], {"details": issue["details"]})
    if ctx.sitemap:
        _save_sitemap(ctx)
    _save_held(ctx)
    if not cancelled and not roles:
        await _report_pages_behind_signin(ctx)
    _deep_links(ctx)
    await _storage_hint(ctx)
    if ctx.api_checks is not None and not cancelled:
        try:
            await ctx.api_checks.finish()
        except Exception as exc:
            ctx.log(f"the API description could not be compared: {str(exc).splitlines()[0][:160]}", "warning")
    if not cancelled:
        from .checks import api_access

        if api_access.wanted(ctx):
            ctx.progress.set_phase("REST access")
            try:
                ctx.api_access = await api_access.run(ctx)
            except Exception as exc:
                ctx.log(f"the REST access check stopped: {str(exc).splitlines()[0][:160]}", "warning")
    _final_coverage(ctx)
    hostload.note(ctx)  # the load at the end completes the picture the summary carries
    return summarize(ctx, [*(earlier or []), *results], started, cancelled)


async def _install_guards(ctx: RunContext, session: BrowserSession) -> None:
    """The route that stops what must not leave the machine (outside hosts, when the project blocks them) and,
    on every run, the writes LeanQA's own exploring clicks start while side effects are not approved (round 18).
    A run without the host filter gets the same guard with ``hosts=False`` so the write filter is always there."""
    if ctx.guard is None and ctx.write_guard is None:
        ctx.write_guard = NetworkGuard(ctx.base_url, hosts=False)
    for guard in (ctx.guard, ctx.write_guard):
        if guard is not None:
            guard.watch(ctx)
            await guard.install(session.context)
    ctx.log("write filter installed: LeanQA's own clicks send no write while side effects are not approved")


def _attach_netlog(ctx: RunContext, session: BrowserSession) -> None:
    """Start (or, in a window opened again, go on with) the run's request log, unless ``capture_network`` is off.
    It only listens: it makes no request and reads no body."""
    from ..projectfile import LOCAL_HOSTS, host_allowed

    mode = str(ctx.option("capture_network", "summary"))
    if mode not in ("off", "summary", "full"):
        ctx.log(f"capture_network {mode!r} is not off, summary or full; using summary", "warning")
        mode = "summary"
    log = getattr(ctx, "netlog", None)
    if mode == "off":
        if log is None:
            ctx.netlog = None
            ctx.log("request log off (capture_network: off)")
        return
    if log is None:
        own = [h for h in (urlsplit(ctx.base_url).hostname, *LOCAL_HOSTS) if h]

        def blocked(request: Any, failure: str) -> bool:
            if f"{request.method} {request.url}" in ctx.held_requests:
                return True
            return any(g is not None and g.is_blocked_failure(request.url, failure) for g in (ctx.guard, ctx.write_guard))

        log = ctx.netlog = NetLog(is_own=lambda host: host_allowed(host, own), redact=ctx.redact, is_blocked=blocked)
        ctx.netlog_mode = mode
        ctx.log(f"request log on (capture_network: {mode}): sizes and timings only, no body is read")
    log.detach()  # a window opened again is a new context; the old one is gone
    log.attach(session.context)


async def _close_netlog(ctx: RunContext) -> None:
    """Stop listening and write the run's request log (network.jsonl; network.har too when capture_network is full)."""
    log = getattr(ctx, "netlog", None)
    if log is None:
        return
    try:
        log.detach()
        await log.settle()
        unfinished = log.finish()
        folder = ctx.run_dir
        size = log.write_jsonl(folder / "network.jsonl")
        files = ["network.jsonl"]
        if getattr(ctx, "netlog_mode", "summary") == "full":
            size += log.write_har(folder / "network.har")
            files.append("network.har")
        ctx.log(f"request log written: {len(log.entries)} requests, {size} bytes in {', '.join(files)} ({folder})"
                + (f"; {unfinished} had not finished when the run ended" if unfinished else ""))
        if log.dropped:
            ctx.log(f"request log is full ({log.max_entries} entries): {sum(log.dropped.values())} later requests "
                    "were counted but not kept: " + ", ".join(f"{k} {v}" for k, v in log.dropped.most_common(5)),
                    "warning")
        if log.handler_errors:
            ctx.log(f"request log: {log.handler_errors} request event(s) could not be read and were skipped",
                    "warning")
    except Exception as exc:
        ctx.log(f"the request log could not be written: {str(exc).splitlines()[0][:160]}", "warning")


async def _open_browser(ctx: RunContext, browser: BrowserManager, project_settings: dict[str, Any]) -> BrowserSession:
    """Open the run's browser; a launch that fails (a window that closed while it opened, a profile still in use) is
    tried once more before the run is interrupted."""
    for attempt in range(2):
        try:
            return await browser.open(
                settings=ctx.settings,
                locale=project_settings.get("locale") or None,
                timezone=project_settings.get("timezone") or None,
                video_dir=ctx.run_dir / "video" if ctx.settings.record_video else None,
                on_wait=ctx.log, project_id=ctx.project.get("id", ""), project_name=ctx.project.get("name", ""),
            )
        except RunCancelled:
            raise
        except Exception as exc:
            if attempt:
                raise RuntimeError(f"the browser could not be started: {str(exc).splitlines()[0][:300]}") from exc
            ctx.log(f"the browser did not start ({str(exc).splitlines()[0][:200]}); trying once more", "warning")
            await asyncio.sleep(2)
    raise AssertionError("unreachable")


def declared_roles(ctx: RunContext) -> list[str]:
    return list(ctx.spec.signin.roles) if ctx.spec is not None else []


def expand_for_roles(items: list[tuple[str, str, Scenario]], spec: Any) -> list[tuple[str, str, Scenario]]:
    """Order a run by role: the signed-out scenarios first, then each declared role with its own scenarios and
    (``signin.repeat``) the crawls, or every scenario without a role, once more signed in as that role."""
    roles = list(spec.signin.roles) if spec is not None else []
    if not roles:
        return items
    public = [i for i in items if not i[2].role]
    out = list(public)
    for role in roles:
        out += [i for i in items if i[2].role == role]
        for scenario_id, source, scenario in public:
            if spec.signin.repeat == "all" or any(s.action in ("crawl", "fuzz_forms") for s in scenario.steps):
                copy = scenario.model_copy(update={"role": role, "name": f"{scenario.name} [{role}]"})
                out.append((scenario_id, source, copy))
    out += [i for i in items if i[2].role and i[2].role not in roles]  # reported as skipped
    return out


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme else ""


async def sign_in_as(ctx: RunContext, session: BrowserSession, role: str) -> str:
    """Sign out completely, then sign in as a declared role. Returns why it failed ("" when signed in)."""
    spec = ctx.spec.signin.roles[role]
    if ctx.signed_in and ctx.spec.signin.logout_url:
        await _log_out(ctx, session)
    await session.forget_state(_origin_of(ctx.base_url))
    ctx.signed_in, ctx.role = False, role
    ctx.audited.clear()  # the same address shows other content to this role: audit it again
    ctx.forms_tested.clear()
    ctx.acted.clear()
    ctx.redirects.clear()
    if spec.storage_state and await _signed_in_from_state(ctx, session, role, spec):
        return ""
    if spec.cookie_command or spec.via:
        signed_in, why = await _signed_in_from_command(ctx, session, role, spec)
        if signed_in:
            return ""
        if not auth.has_password_path(spec):
            # No variables are named for the form, so "no environment variables are named" would hide the real cause.
            ctx.auth = auth.AuthState(skipped=True, role=role)
            problem = f"the cookie command failed: {why}"
            ctx.log(f"role {role} has no password to fall back on (no identifier_env or password_env): reporting the "
                    f"cookie failure: {why}", "warning")
            _role_failed(ctx, role, problem)
            return problem
    state, problem = auth.role_state(ctx, role, spec)
    if state is None:
        ctx.auth = auth.AuthState(skipped=True, role=role)
        _role_failed(ctx, role, problem)
        return problem
    ctx.auth = state
    page = await session.acquire_page()
    monitor = PageMonitor(page, ctx)
    monitor.muted = True
    ctx.scenario = f"Sign in as {role}"
    start = ctx.resolve(spec.login_url or "/")
    try:
        try:
            await page.goto(start, wait_until="domcontentloaded")
        except Exception as exc:
            problem = f"{start} did not open ({_explain(exc)})"
            _role_failed(ctx, role, problem)
            return problem
        await settle(page, quiet_ms=2000)
        redirected = url_key(page.url) != url_key(start)
        screen = await auth.detect(page, ctx, redirected=redirected)
        if screen is None:
            problem = f"no sign-in screen at {page.url} (set signin.roles.{role}.login_url)"
            _role_failed(ctx, role, problem)
            return problem
        ctx.page = page
        verify = ctx.resolve(spec.check_url) if spec.check_url else (start if redirected else "")
        ok = await auth.ensure_signed_in(page, ctx, session, screen, verify=verify)
        if ok:
            from . import overlays

            await overlays.wait_loading(page, ctx)  # a "Loading dashboard" screen after signing in
            identity = await auth.verify_identity(page, ctx, role, spec)
            ctx.identities[role] = identity
            if identity["status"] == "mismatch":
                ok = False
                state.failed = f"the wrong account is signed in: {identity['problem']}"
            elif identity["status"] == "confirmed":
                ctx.log(f"signed in as {role}: {identity['shown']} confirmed by the {identity['where']}")
            else:
                ctx.log(f"signed in as {role}; who is signed in could not be confirmed (no current-user answer named "
                        f"{identity['shown'] or 'the account'}; set signin.roles.{role}.identity_url)", "warning")
        if ok:
            try:
                await _read_admin_menu(ctx, page, role)
            except Exception as exc:
                ctx.log(f"the admin menu could not be read: {str(exc).splitlines()[0][:160]}", "warning")
    finally:
        ctx.page, ctx.scenario = None, ""
        monitor.detach()
        await session.release_page(page)
    if not ok:
        problem = state.failed or "the app did not accept the sign-in details"
        _role_failed(ctx, role, problem)
        return problem
    ctx.log(f"signed in as {role}; its scenarios and crawls follow")
    return ""


async def _signed_in_from_state(ctx: RunContext, session: BrowserSession, role: str, spec: Any) -> bool:
    """Sign in as a role from its storage-state file (signin.roles.<role>.storage_state): its cookies go into the
    browser, and check_url must then open without a sign-in screen. False (the form is used) when it does not."""
    import json as _json
    from pathlib import Path as _Path

    path = _Path(spec.storage_state).expanduser()
    if not path.is_absolute() and ctx.project.get("path"):
        path = _Path(ctx.project["path"]) / path
    if not spec.check_url:
        ctx.log(f"signin.roles.{role}.storage_state needs check_url (a page only this role can open) to prove it "
                "works; using the sign-in form", "warning")
        return False
    try:
        cookies = _json.loads(path.read_text(encoding="utf-8")).get("cookies") or []
        await session.context.add_cookies(cookies)
    except Exception as exc:
        ctx.log(f"the storage state {path} for {role} could not be used ({str(exc).splitlines()[0][:160]}); using "
                "the sign-in form", "warning")
        return False
    if not await _check_url_opens(ctx, session, role, spec, f"the storage state {path.name}"):
        return False
    ctx.log(f"signed in as {role} from the storage state {path.name} (no sign-in form, no captcha)")
    return True


async def _check_url_opens(ctx: RunContext, session: BrowserSession, role: str, spec: Any, source: str) -> bool:
    """After cookies were added: check_url must open without a sign-in screen. On success the role is signed in."""
    page = await session.acquire_page()
    try:
        url = ctx.resolve(spec.check_url)
        await page.goto(url, wait_until="domcontentloaded")
        await settle(page, quiet_ms=1500)
        screen = await auth.detect(page, ctx, redirected=url_key(page.url) != url_key(url))
        if screen is not None or auth.SIGNIN_PATH.search(urlsplit(page.url).path):
            ctx.log(f"{source} for {role} is no longer signed in ({page.url}); using the sign-in form", "warning")
            return False
        ctx.auth = auth.AuthState(role=role, signed_in_at=page.url)
        ctx.signed_in = True
        ctx.identities[role] = await auth.verify_identity(page, ctx, role, spec)
    finally:
        await session.release_page(page)
    return True


async def _signed_in_from_command(ctx: RunContext, session: BrowserSession, role: str,
                                  spec: Any) -> tuple[bool, str]:
    """Sign in as a role with the cookies its command prints (signin.roles.<role>.cookie_command, or via: wp-cli):
    no password. ``(False, why)`` (the sign-in form is used, if the role has one) when the command fails or check_url
    does not open with them; ``why`` is the reason."""
    from . import cookie_signin

    if not spec.check_url:
        why = f"signin.roles.{role}.cookie_command needs check_url (a page only this role can open) to prove it works"
        ctx.log(f"{why}; using the sign-in form", "warning")
        return False, why
    try:
        cookies = await cookie_signin.mint(ctx, role, spec)
        await session.context.add_cookies(cookies)
    except Exception as exc:
        why = ctx.redact(str(exc).splitlines()[0][:200]) if str(exc) else exc.__class__.__name__
        ctx.log(f"no cookies for {role} from its command ({why}); using the sign-in form", "warning")
        return False, why
    source = "wp-cli" if spec.via == "wp-cli" and not spec.cookie_command else "its cookie command"
    if not await _check_url_opens(ctx, session, role, spec, f"the cookies from {source}"):
        await session.forget_state(_origin_of(ctx.base_url))
        return False, f"{spec.check_url} did not open with the cookies from {source} (it showed a sign-in screen)"
    ctx.log(f"signed in as {role} by {source} ({len(cookies)} cookies: "
            f"{', '.join(sorted({c['name'] for c in cookies}))}; no password, no sign-in form)")
    return True, ""


async def _log_out(ctx: RunContext, session: BrowserSession) -> None:
    """End the previous role's session in the app itself (signin.logout_url), not only in the browser."""
    url = ctx.resolve(ctx.spec.signin.logout_url)
    page = await session.acquire_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=10000)
        await page.evaluate("""async (url) => { try { await fetch(url, {method: 'POST', credentials: 'include',
          headers: {'X-Requested-With': 'XMLHttpRequest', 'X-XSRF-TOKEN': decodeURIComponent(
          (document.cookie.match(/XSRF-TOKEN=([^;]+)/) || [])[1] || '')}}); } catch (e) {} }""", url)
        ctx.log(f"signed out at {url}")
    except Exception as exc:
        ctx.log(f"signing out at {url} did not work ({str(exc).splitlines()[0][:120]}); the browser state is "
                "cleared anyway", "warning")
    finally:
        await session.release_page(page)


async def _label_text(locator: Any) -> str:
    """What a person reads on the element a step is about to click (text, value, aria-label, title); "" when it
    cannot be read quickly: that counts as "does not say it changes data"."""
    try:
        return str(await locator.evaluate(
            "el => [el.innerText, el.value, el.getAttribute('aria-label'), el.getAttribute('title')]"
            ".filter((t) => typeof t === 'string' && t.trim()).join(' ')", timeout=800) or "").strip()
    except Exception:
        return ""


def _role_failed(ctx: RunContext, role: str, problem: str) -> None:
    ctx.notice(f"role-failed|{role}", f"Could not sign in as “{role}”",
               f"{problem}. Pages only this role can open were not tested.")


def _writes_summary(ctx: RunContext) -> dict[str, Any]:
    """Every request that may have changed the app's data: the total, grouped by method and path, and the first
    200 one by one (with the scenario, role and action that sent them)."""
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for write in ctx.writes:
        key = (write["method"], write["path"])
        group = grouped.setdefault(key, {"method": write["method"], "path": write["path"], "count": 0,
                                         "statuses": [], "signin": True})
        group["count"] += 1
        group["signin"] = group["signin"] and bool(write.get("signin"))  # only signing in sent it
        group["beacon"] = bool(write.get("beacon"))
        if write.get("status") is not None and write["status"] not in group["statuses"]:
            group["statuses"].append(write["status"])
    for write in ctx.writes:
        group = grouped[(write["method"], write["path"])]
        group["public"] = group.get("public", True) and bool(write.get("public"))
    beacons = sum(1 for w in ctx.writes if w.get("beacon") and not w.get("signin"))
    if beacons:
        ctx.log(f"{beacons} of the writes were analytics beacons: counted apart from data changes")
    if ctx.blocked_writes or ctx.left_alone_writes:
        ctx.log(f"side effects were not approved: {ctx.left_alone_writes} control(s) not clicked, "
                f"{len(ctx.blocked_writes)} write request(s) held back")
    return {"total": len(ctx.writes), "signin": sum(1 for w in ctx.writes if w.get("signin")), "beacons": beacons,
            "public": sum(1 for w in ctx.writes if w.get("public")), "grouped": sorted(grouped.values(), key=lambda g: -g["count"])[:100],
            "items": [{k: v for k, v in w.items() if k != "url"} for w in ctx.writes[:200]],
            # What an unapproved run held back (round 18): buttons not clicked, and writes stopped in the browser.
            "blocked": list(ctx.blocked_writes[:100]), "left_alone": ctx.left_alone_writes}


# Steps that make the app do something: a scenario must check what the last of them led to.
INTERACTIONS = {"click", "dblclick", "hover", "fill", "select", "check", "uncheck", "upload", "press"}


def _request_checks(step: Step) -> bool:
    """A request that states what its answer must be (expect_status / expect_json) fails the step when it is not;
    one with neither only sends something, so it confirms nothing."""
    return step.action == "request" and isinstance(step.value, dict) \
        and ("expect_status" in step.value or "expect_json" in step.value)


def _checks_of(sequence: list[Step], steps: list[dict[str, Any]]) -> tuple[list[str], dict[str, Any] | None]:
    """The checks that ran and passed (their labels), and the last interaction no check followed (None when every
    interaction was followed by a check, or the scenario had none)."""
    # steps that check something: explicit checks, waits for a named state, multi-page audits
    checking = ASSERTIONS | {"wait_until"} | WIDE_STEPS
    checks: list[str] = []
    unchecked: dict[str, Any] | None = None
    for record in steps:
        number = record.get("index") or 0
        if not 0 < number <= len(sequence) or record.get("status") not in ("passed", "healed"):
            continue
        step = sequence[number - 1]
        action = step.action
        if action in checking or _request_checks(step):
            checks.append(record["label"])
            unchecked = None
        elif action in INTERACTIONS:
            unchecked = record
    return checks, unchecked


def _not_reached(scenario: Scenario, done: int, why: str) -> list[dict[str, Any]]:
    """The steps after the last one that ran: recorded, so a report shows what was never tested."""
    return [{"index": number, "label": scenario.step_label(number), "status": "not_reached", "duration_ms": 0,
             "error": "", "note": why} for number in range(1, len(scenario.run_steps) + 1) if number > done]


def _skipped(ctx: RunContext, scenario_id: str, source: str, scenario: Scenario, index: int, total: int,
             why: str) -> dict[str, Any]:
    result = {"id": new_id(), "run_id": ctx.run_id, "scenario_id": scenario_id, "name": scenario.name,
              "source": source, "status": "skipped", "duration_ms": 0, "steps": _not_reached(scenario, 0, why),
              "error": why}
    ctx.db.insert("results", result)
    ctx.progress.scenario_started(index)
    ctx.progress.scenario_ended(index)
    ctx.event({"type": "scenario.end", "name": scenario.name, "status": "skipped", "index": index, "total": total,
               "duration_ms": 0, "error": why, "trace": ""})
    return result


async def _finish_group(ctx: RunContext, role: str) -> None:
    """End of the part of a run signed in as ``role`` ("" = signed out): note what it could not reach."""
    if role:
        await _report_pages_behind_signin(ctx)
        await _keep_cookies(ctx, role)
    for landing, sources in ctx.redirects.items():
        entry = ctx.sitemap.get(landing) or {}
        if SIGNIN_PATH.search(urlsplit(entry.get("url") or landing).path):
            for source in sources:
                ctx.mark_untested(source, "needs_signin" if not role else f"needs another role (not {role})")
    ctx.redirects.clear()


async def _keep_cookies(ctx: RunContext, role: str) -> None:
    """The role's session cookies, for the HTTP-only access check at the end of the run."""
    from .checks import api_access

    if ctx.session is None or not api_access.wanted(ctx):
        return
    try:
        cookies = await ctx.session.context.cookies(ctx.base_url)
    except Exception:
        return
    if cookies:
        ctx.role_cookies[role] = cookies
        for cookie in cookies:
            value = str(cookie.get("value") or "")
            if len(value) >= 8:  # a short value ("1", "en", "dark") is a preference, not a session
                ctx.add_secret(value)


async def _read_admin_menu(ctx: RunContext, page: Any, role: str) -> None:
    """WordPress: the plugin's screens in the signed-in admin menu that the code did not show are tested too."""
    from ..analyzer import wordpress_live

    analysis = ctx.project.get("analysis") or {}
    if not analysis.get("wordpress"):
        return
    slugs = wordpress_live.plugin_slugs(analysis)
    if not slugs:
        return
    found = await wordpress_live.read_admin_menu(page, slugs, ctx.base_url)
    if found is None:
        ctx.log(f"the admin menu was not on the page after signing in as {role}; the plugin's screens come from "
                "its code only (pages registered in loops may be missing)")
        return
    known = {r.get("path") for r in analysis.get("routes") or [] if isinstance(r, dict)}
    new = [p for p in found if p not in known and p not in ctx.discovered_routes]
    ctx.discovered_routes += new
    ctx.log(f"the admin menu as {role} lists {len(found)} screens of the plugin"
            + (f"; {len(new)} were not in its code and are tested too: {', '.join(new[:8])}" if new else
               ", all known from its code"))


def _final_coverage(ctx: RunContext) -> None:
    """Every page route from the code that no part of the run opened gets a reason."""
    from ..projectfile import path_matches

    visited = {urlsplit(e.get("url") or "").path.rstrip("/") or "/" for e in ctx.sitemap.values()}
    visited |= {route_key(e.get("url") or "") for e in ctx.sitemap.values()}
    for path in list(ctx.untested):
        if (path.rstrip("/") or "/") in visited:
            del ctx.untested[path]
    for route in (ctx.project.get("analysis") or {}).get("routes") or []:
        path = route.get("path") if isinstance(route, dict) else None
        if not isinstance(path, str) or route.get("method", "GET") not in ("GET", "PAGE", "ANY"):
            continue
        if path in ctx.untested or any(path_matches(path, v) for v in visited if ":" in path or "*" in path):
            continue
        if ctx.scope.get("paths") and not ctx.in_scope(ctx.resolve(path.split(":")[0])):
            continue  # the agent asked for another part of the project
        if (path.rstrip("/") or "/") in visited:
            continue
        if route.get("auth") and not declared_roles(ctx) and not ctx.signed_in:
            reason = "needs_signin"
        elif re.search(r"[:*]", path):
            reason = "needs_params"
        else:
            reason = "not_reached (nothing links to it within the page limit)"
        ctx.untested[path] = {"path": path, "reason": reason, "role": ""}


def _deep_links(ctx: RunContext) -> None:
    """A link the server answers 404 for, while clicking it inside the app works (a client-side route): the page
    exists, but reloading it or opening a shared link fails. Say exactly that instead of "broken link"."""
    for issue in ctx.issues.values():
        details = issue.get("details") or {}
        link = details.get("link")
        if issue["kind"] != "link" or not link or details.get("redirect_to"):
            continue
        if ctx.nav_kind.get(url_key(link)) != "click (client-side)" or not 400 <= int(details.get("status") or 0) < 500:
            continue
        path = urlsplit(link).path or "/"
        issue["title"] = f"Page only works inside the app: opening {path} directly answers HTTP {details['status']}"
        issue["description"] = (
            f"Clicking the link to {path} works (the app's router shows the page), but the server answers HTTP "
            f"{details['status']} when the address itself is opened: a reload, a bookmark or a shared link to it "
            "fails. Let the server answer every app route with the app's page (a history-API fallback: e.g. "
            "`try_files $uri /index.html` in nginx, a catch-all route in the backend).\n\nLink found on: "
            f"{issue['url']}")
        details["client_route"] = True
        ctx.db.update("issues", issue["id"], {"title": issue["title"], "description": issue["description"],
                                              "details": details})


def _coverage_summary(ctx: RunContext) -> dict[str, Any]:
    """Per page: which checks ran, which did not and why, and how the page was opened. Every page the run opened
    is here once (also those that answered an error), so its count is the run's page count."""
    pages: dict[str, dict[str, Any]] = {}
    for key, checks in ctx.coverage.items():
        entry = ctx.sitemap.get(key) or {}
        url = entry.get("url") or key
        page = pages.setdefault(url_key(url), {"url": url, "opened": entry.get("opened") or ctx.nav_kind.get(key, ""),
                                               "done": [], "skipped": {}})
        page["done"] = sorted({*page["done"], *(c for c, r in checks.items() if r["status"] == "done")})
        # Only a check the run asked for can be missing: one it was not asked for did not "fail to run".
        # "deferred": a rule left for the deployed site (a local address is not indexed). It is listed apart and is
        # not a gap: the audit it belongs to did run on the page.
        page["skipped"].update({c: r["reason"] for c, r in checks.items()
                                if r["status"] not in ("done", "deferred") and ctx.wants(c)})
        deferred = {c: r["reason"] for c, r in checks.items() if r["status"] == "deferred"}
        if deferred:
            page.setdefault("deferred", {}).update(deferred)
    requested = not scoping.scenarios_only((ctx.scope or {}).get("checks"))
    for key, entry in ctx.sitemap.items():  # opened, but no check recorded anything on it
        url = entry.get("url") or key
        if url_key(url) in pages:
            continue
        status = int(entry.get("status") or 0)
        if status >= 400:  # an error answer is reported as an issue; there was no page to check
            pages[url_key(url)] = {"url": url, "opened": entry.get("opened", ""), "done": [], "skipped": {},
                                   "answered": status}
            continue
        pages[url_key(url)] = {"url": url, "opened": entry.get("opened", ""), "done": [],
                               "skipped": {"*": "the page was opened but no check ran on it (only visited)"}
                               if requested else {}}
    listed = list(pages.values())
    console_asked = "console" in ((ctx.scope or {}).get("checks") or [])
    for page in listed:
        if console_asked and not page.get("answered"):  # watched on every page opened (PageMonitor)
            page["done"] = sorted({*page["done"], "console"})
            page["skipped"].pop("*", None)
        page["skipped"] = {c: r for c, r in page["skipped"].items() if c not in page["done"]}
    never = _never_ran(ctx) if requested else {}
    gaps = sum(len(p["skipped"]) for p in listed) + len(never)
    return {"count": len(listed), "pages": listed[:300], "gaps": gaps, "inert_links": ctx.inert_links[:50],
            **({"never_ran": never} if never else {})}


# Steps that run a check of the same name (scope.STEP_CHECKS): a step never reached explains a check that never ran.
STEP_CHECK_ACTIONS = {"keyboard_nav": "keyboard", "slow_network": "slow_network", "nav_resilience": "nav_resilience",
                      "not_found": "not_found", "fuzz_forms": "forms", "offline": "offline",
                      "unused_code": "unused_code", "memory": "memory"}
# Checks that record on every page they run on (ctx.cover), so "no record anywhere" means they never ran.
RECORDED_CHECKS = (*scoping.PAGE_AUDITS, "clicks", "forms", "keyboard", "flicker", "offline", "unused_code", "memory")


def _never_ran(ctx: RunContext) -> dict[str, str]:
    """Each check the run was asked for by name that ran on no page at all, and the likeliest reason: its own
    skips, a step that was never reached, or nothing that would run it."""
    asked = [c for c in (ctx.scope or {}).get("checks") or [] if c in RECORDED_CHECKS]
    out: dict[str, str] = {}
    for check in asked:
        def base(label: str) -> str:
            return label.split("@")[0].split(" (")[0]
        done = any(base(label) == check and entry["status"] == "done"
                   for checks in ctx.coverage.values() for label, entry in checks.items())
        if done:
            continue
        skips = [entry["reason"] for checks in ctx.coverage.values() for label, entry in checks.items()
                 if base(label) == check and entry["status"] != "done"]
        if skips:
            out[check] = skips[0]
        elif ctx.not_reached_checks.get(check):
            out[check] = f"its step was never reached ({ctx.not_reached_checks[check]})"
        elif check in scoping.PAGE_AUDITS and not ctx.project_settings.get("auto_audit", True):
            out[check] = ("page audits after each scenario step are off for this project (setting auto_audit: "
                          "false), and no crawl ran them")
        else:
            out[check] = "no page or step of this run ran it"
        ctx.log(f"coverage: {check} was asked for and ran on no page: {out[check]}", "warning")
    return out


class AppDidNotRender(RuntimeError):
    pass


class SignInFailed(RuntimeError):
    pass


SIGNIN_PATH = auth.SIGNIN_PATH


async def signin(ctx: RunContext, session: BrowserSession) -> None:
    """Sign in once; every scenario then starts with that session.

    With sign-in steps in the project's settings, those run. Otherwise the start page is checked: when it is (or
    sends to) a sign-in screen, LeanQA signs in by itself and asks for the details it does not have. Signing in
    before each scenario would be slow and, with one-time codes, hits the app's rate limits.
    """
    raw = ctx.project_settings.get("signin_steps")
    if not raw or not str(raw).strip():
        await _auto_signin(ctx, session)
        return
    data = yaml.safe_load(raw) if isinstance(raw, str) else raw
    steps = [Step.parse(item) for item in data or []]
    if not steps:
        await _auto_signin(ctx, session)
        return
    ctx.scenario, ctx.signing_in = "Sign in", True
    page = await session.acquire_page()
    monitor = PageMonitor(page, ctx)
    monitor.muted = True  # the sign-in itself is not under test
    ctx.page = page
    ctx.event({"type": "screen", "action": "attach"})
    ctx.log(f"signing in ({len(steps)} steps)")
    try:
        for number, step in enumerate(steps, 1):
            await ctx.checkpoint()
            try:
                await _execute(page, step, ctx, monitor)
            except RunCancelled:
                raise
            except Exception as exc:
                raise SignInFailed(f"signing in failed at step {number} ({_secret_label(step)}): {_explain(exc)}. "
                                   "Fix the sign-in steps in the project's settings.") from None
        await settle(page, quiet_ms=2000)
        await session.remember_state()
        ctx.signed_in = True
        ctx.log(f"signed in; every scenario starts with this session (now on {page.url})")
    finally:
        ctx.signing_in, ctx.page, ctx.scenario = False, None, ""
        monitor.detach()
        await session.release_page(page)


def _secret_label(step: Step) -> str:
    """A step's label without the value typed into a field: that value may be a password."""
    if step.action == "fill" and step.target is not None:
        return f"fill {step.target.describe()}"
    return step.label()


def _start_page(ctx: RunContext) -> str:
    """The page the caller pointed at, as a path with its query: the url's own path, else the first page of the
    scope that can be opened as it is ("" for a run that starts at the site's front page)."""
    start = str(ctx.options.get("start") or "")
    if start:
        return start
    return next((p for p in ctx.scope.get("paths") or [] if ":" not in p and "*" not in p), "")


def _start_url(ctx: RunContext) -> str:
    """Where the run starts: the requested page, else the app's address."""
    start = _start_page(ctx)
    return ctx.resolve(start) if start else ctx.base_url


async def _auto_signin(ctx: RunContext, session: BrowserSession) -> None:
    """Without sign-in steps: when the start page is a sign-in screen, sign in now, before any scenario. When only
    the agent's own scenarios run, this uses known details only and never asks (see auth._not_asking)."""
    if not ctx.base_url.startswith("http") or ctx.project_settings.get("auto_signin") is False:
        return
    if ctx.options.get("signin") == "skip":
        # The caller asked for no sign-in: the page is not even looked at for a sign-in screen (the notice is for
        # a page that really asks, see auth.signin_skipped).
        ctx.log("not looking for a sign-in screen: the caller asked to skip sign-in")
        return
    target = _start_url(ctx)
    page = await session.acquire_page()
    monitor = PageMonitor(page, ctx)
    monitor.muted = True
    ctx.scenario = "Sign in"
    try:
        if url_key(page.url) != url_key(target) or not ctx.same_origin(page.url):
            # The pre-flight normally left the start page open: it is checked as it is, without loading it again.
            try:
                await page.goto(target, wait_until="domcontentloaded")
            except Exception:
                return
            await settle(page, quiet_ms=2000)
        if not ctx.same_origin(page.url):
            return
        redirected = url_key(page.url) != url_key(target)
        screen = await auth.detect(page, ctx, redirected=redirected)
        if screen is None:
            return
        ctx.page = page
        ctx.event({"type": "screen", "action": "attach"})
        await auth.ensure_signed_in(page, ctx, session, screen, verify=target if redirected else "")
        state = ctx.auth
        if (state is not None and (state.skipped or state.failed) and _start_page(ctx)
                and auth.SIGNIN_PATH.search(urlsplit(page.url).path) and url_key(page.url) != url_key(target)):
            # Signing in was skipped or declined: the browser is still on the sign-in page. Back to the page the
            # caller asked for, so nothing else is taken for it (round 18).
            ctx.log(f"signing in was not done; going back to the requested page {_start_page(ctx)}")
            try:
                await page.goto(target, wait_until="domcontentloaded")
                await settle(page, quiet_ms=2000)
            except Exception as exc:
                ctx.log(f"could not go back to {_start_page(ctx)}: {str(exc).splitlines()[0][:160]}", "warning")
    finally:
        ctx.page, ctx.scenario = None, ""
        monitor.detach()
        await session.release_page(page, blank=False)  # the first scenario opens a page next: no white flash


async def _report_pages_behind_signin(ctx: RunContext) -> None:
    """Addresses that all ended on a sign-in page were not tested: say so instead of passing quietly."""
    for key, sources in ctx.redirects.items():
        entry = ctx.sitemap.get(key) or {}
        landing = entry.get("url") or key
        if len(sources) < 3 or not (SIGNIN_PATH.search(urlsplit(landing).path) or entry.get("forms")):
            continue
        listing = "\n".join(f"- {url}" for url in sorted(sources)[:40])
        state = ctx.auth
        from .crawler import _owner_role

        owner = _owner_role(ctx)
        if ctx.signed_in and ctx.role and owner and ctx.role != owner:
            # A role sent to sign in from pages it may not open: the app refuses it as it should. A note, not an
            # issue (the role that owns these pages is tested on them separately).
            ctx.notice(f"behind-signin|{key}|{ctx.role}",
                       f"{len(sources)} pages sent the role “{ctx.role}” to {urlsplit(landing).path}",
                       f"These pages are not open to “{ctx.role}”, as expected for a role that is not "
                       f"“{owner}”; their content was not tested as “{ctx.role}”.\n\n{listing}",
                       url=landing, level="info")
            ctx.behind_signin += len(sources)
            continue
        if ctx.signed_in:
            title = f"{len(sources)} pages still send to {urlsplit(landing).path} after signing in"
            advice = ("LeanQA signed in, but these pages still asked to sign in, so they were not tested. "
                      "They may need another role or account, or the session ends early.")
        else:
            title = f"{len(sources)} pages are behind sign-in and were not tested"
            if state is not None and state.failed:
                why = f"Signing in failed: {state.failed}. Check the sign-in details in the project's settings."
            elif state is not None and state.skipped and ctx.options.get("signin") == "skip":
                why = ("Sign-in was skipped because the run was started that way (signin=\"skip\", or a goal that "
                       "says so). Start it with signin=\"ask\" or declare an account to test these pages.")
            elif state is not None and state.skipped:
                why = ("No sign-in details were given when LeanQA asked. Add them in the project's settings "
                       "(Settings → Sign in) or answer the sign-in request during the next run.")
            else:
                why = ("Add sign-in details in the project's settings (Settings → Sign in), or answer the sign-in "
                       "request during the next run.")
            advice = ("These addresses all sent the browser to the sign-in page, so their content was never "
                      f"tested. {why}")
        await ctx.add_issue(
            "coverage", "high", title, f"{advice}\n\nSent to {landing}:\n{listing}",
            url=landing, details={"pages": sorted(sources), "landing": landing},
            fingerprint=f"coverage|signin|{key}",
        )
        ctx.behind_signin += len(sources)


AFTER_SUBMIT = {"expect_text", "expect_visible"}
RESPONSE_CHECKS = ("expect_request", "expect_response")  # one step, two names
# Steps that check the page: they pass only on what they name, never on a similar element.
ASSERTIONS = {"wait_for", "reload_keeps", "expect_no_failures", "expect_text", "expect_no_text", "expect_url", "expect_title", "expect_visible",
              "expect_hidden", "expect_value", "expect_count", "expect_status", "expect_request", "expect_response",
              "expect_cookie", "expect_storage", "expect_no_console_errors", "expect_download",
              "mailbox", "expect_image_text"}  # checks that can show a refused form was the expected answer
APP_MOUNT_S = 10.0  # how long a blank start page may take to fill in (a client-side app mounting late)
BLANK_JS = ("() => !document.body || ((document.body.innerText || '').trim().length === 0 "
            "&& document.querySelectorAll('img,svg,canvas,video,iframe,input,button').length === 0 "
            # a page drawn by web components: their open shadow roots hold the content
            "&& !(window.__leanqa && window.__leanqa.roots().some((r) => (r.textContent || '').trim() "
            "|| r.querySelector('img,svg,canvas,video,iframe,input,button'))))")


async def preflight(ctx: RunContext, session: BrowserSession) -> None:
    """Open the start page once. If it stays blank because its scripts cannot be fetched, every scenario would
    test an empty page and report noise, so the run stops here with the reason instead. Blank is decided from the
    page itself, after giving a client-side app time to mount: a blocked font or stylesheet never stops a run."""
    from .network import how_to_allow, why_blocked

    if not ctx.base_url.startswith("http"):
        return
    page = await session.acquire_page()
    failed: dict[str, str] = {}  # origin -> reason, for scripts and stylesheets only
    scripts: set[str] = set()  # origins whose failed request was a script

    def on_failed(request: Any) -> None:
        reason = request.failure or ""
        if ctx.guard is not None and ctx.guard.is_blocked_failure(request.url, reason):
            reason = "ERR_BLOCKED_BY_CLIENT (the network guard)"
        if request.resource_type in ("script", "stylesheet") and "ERR_ABORTED" not in reason:
            parts = urlsplit(request.url)
            origin = f"{parts.scheme}://{parts.netloc}"
            failed.setdefault(origin, f"{reason} ({request.url})")
            if request.resource_type == "script":
                scripts.add(origin)

    page.on("requestfailed", on_failed)
    try:
        # The page the caller pointed at, not the front page: an app whose "/" sends to its sign-in page is not
        # "private" for a run that asked for a public page (round 18).
        opening = _start_url(ctx)
        try:
            answer = await page.goto(opening, wait_until="domcontentloaded")
            if opening != ctx.base_url and answer is not None and answer.status >= 400:
                ctx.log(f"pre-flight: the requested page {_start_page(ctx)} answered HTTP {answer.status}; looking "
                        "at the app's front page instead", "warning")
                answer = await page.goto(ctx.base_url, wait_until="domcontentloaded")
        except Exception as exc:
            ctx.log(f"pre-flight: {opening} did not open ({str(exc).splitlines()[0][:200]})", "warning")
            return
        from .auth import SIGNIN_PATH

        ctx.start_public = (answer is None or answer.status < 400) and not SIGNIN_PATH.search(
            urlsplit(page.url).path) and not await page.locator("input[type=password]").count()
        ctx.log(f"pre-flight: the start page {'opens without' if ctx.start_public else 'needs'} signing in")
        await ctx.bar(page, status="running", step="opening the app")  # the bar is there from the first page
        await settle(page, quiet_ms=2000)
        deadline = time.monotonic() + APP_MOUNT_S
        blank = await page.evaluate(BLANK_JS)
        while blank and time.monotonic() < deadline:
            await page.wait_for_timeout(250)
            blank = await page.evaluate(BLANK_JS)
        await _record_build(ctx, page)
    finally:
        page.remove_listener("requestfailed", on_failed)
        await session.release_page(page, blank=False)  # signing in checks this same page: no reload, no flash
    blocked = {o: why for o, why in failed.items() if "BLOCKED_BY_CLIENT" in why.upper()}
    if blocked:
        hosts = [urlsplit(o).hostname or o for o in blocked]
        source = ctx.spec.source if ctx.spec is not None else ""
        ctx.log(f"pre-flight: requests to {', '.join(hosts)} were blocked ({why_blocked(source)})", "warning")
    if blank and blocked and set(blocked) & scripts and len(blocked) == len(failed):
        hosts = [urlsplit(o).hostname or o for o in blocked if o in scripts]
        raise AppDidNotRender(
            f"the app does not render: {ctx.base_url} is still empty after {APP_MOUNT_S:.0f}s and its scripts come "
            f"from {', '.join(hosts)}, which were blocked: {why_blocked(source)}. To run them, "
            f"{how_to_allow(hosts)} (or serve the files locally), and run again."
        )
    failed = {o: why for o, why in failed.items() if o not in blocked}
    if blank and failed:
        listing = "; ".join(f"{origin}: {why}" for origin, why in failed.items())
        raise AppDidNotRender(
            f"the app does not render: {ctx.base_url} stays blank because its scripts/styles could not be loaded "
            f"({listing}). Start the server that serves them (for a Laravel or Symfony project with Vite: "
            "`npm run dev`, or build them with `npm run build`) and run again."
        )
    if blank:
        ctx.log(f"pre-flight: {ctx.base_url} shows no content; findings on blank pages are skipped", "warning")
    elif failed:
        ctx.log("pre-flight: some scripts or styles failed to load: " + ", ".join(failed), "warning")


async def _record_build(ctx: RunContext, page: Page) -> None:
    """Note which build of the app this run tests, and whether the previous run tested the same one."""
    from . import build as builds

    try:
        found = await builds.detect(ctx, page)
    except Exception as exc:
        ctx.log(f"the build under test could not be read: {str(exc).splitlines()[0][:160]}", "warning")
        return
    previous = ctx.db.one(
        "SELECT build FROM runs WHERE project_id = ? AND id != ? AND build NOT IN ('', '{}') "
        "ORDER BY created_at DESC LIMIT 1", [ctx.project["id"], ctx.run_id])
    found["same_as_previous"] = builds.same_build(found, (previous or {}).get("build") or {})
    ctx.build = found
    ctx.db.update("runs", ctx.run_id, {"build": found})
    ctx.log(f"build under test: {found['label']}")


def _maybe_load(ctx: RunContext) -> dict[str, Any]:
    """Server errors that may come from load rather than from the app: the same request also succeeded in this
    run, or another run was testing the same app at the same time."""
    errors = [i for i in ctx.issues.values() if i["kind"] == "network"
              and int((i.get("details") or {}).get("status") or 0) >= 500]
    if not errors:
        return {}
    succeeded = []
    for issue in errors:
        details = issue.get("details") or {}
        path = urlsplit(str(details.get("resource") or issue.get("url") or "")).path or "/"
        if (str(details.get("method") or "GET"), path) in ctx.answered_ok:
            succeeded.append(issue["title"][:120])
    if not succeeded and not ctx.concurrent:
        return {}
    return {"count": len(succeeded) if succeeded and not ctx.concurrent else len(errors),
            "succeeded_elsewhere": succeeded[:10], "concurrent_runs": ctx.concurrent}


def _requested_not_opened(ctx: RunContext) -> dict[str, str] | None:
    """The page the caller's url named, when no scenario opened it (and not as a page the app moved it to): ``None``
    when it was opened, or when the url named no page. ``why`` says what stood in the way."""
    start = str(ctx.options.get("start") or "")
    if not start or ctx.options.get("given_only"):
        return None  # only the caller's scenarios run: they are the selection, and may open other pages by design

    def path_of(url: str) -> str:
        return urlsplit(url).path.rstrip("/") or "/"

    path = path_of(start)
    entries = [e for e in ctx.sitemap.values() if e.get("url")]
    # (a sign-in page counts only when the url named that very page)
    usable = {path_of(e["url"]) for e in entries if int(e.get("status") or 200) < 400
              and (path_of(e["url"]) == path or not auth.SIGNIN_PATH.search(urlsplit(e["url"]).path))}
    if path in ctx.opened or path in usable:
        return None
    # The app moved the address (a redirect, or a client-side router): what it landed on counts when it was opened.
    for landed, asked in ctx.moved.items():
        if asked == path and (landed in ctx.opened or landed in usable) and not auth.SIGNIN_PATH.search(landed):
            return None
    for landing, sources in ctx.redirects.items():
        entry = ctx.sitemap.get(landing) or {}
        if any(path_of(source) == path for source in sources) and path_of(entry.get("url") or landing) in usable:
            return None
    failed = [int(e.get("status") or 0) for e in entries if path_of(e["url"]) == path]
    if failed:
        why = f"it answered {failed[0]}"
    elif str((ctx.untested.get(route_key(start)) or {}).get("reason") or "").startswith("needs_signin") or any(
            path_of(source) == path and auth.SIGNIN_PATH.search(urlsplit((ctx.sitemap.get(landing) or {}).get("url")
                                                                         or landing).path)
            for landing, sources in ctx.redirects.items() for source in sources):
        why = "it redirects to sign-in"
    else:
        why = "no scenario opened it"
    return {"path": path, "why": why}


def _requested_not_tested(ctx: RunContext) -> list[dict[str, str]]:
    """The pages the caller listed (``paths``) that only ever showed the sign-in page: the browser was sent there, the
    sign-in page was looked at in their place, and nothing of the page itself was. A page a signed-in role opened
    later in the run is not among them."""
    reached = {route_key(e["url"]) for e in ctx.sitemap.values()
               if e.get("url") and int(e.get("status") or 200) < 400}
    missing: list[dict[str, str]] = []
    for path in ctx.scope.get("paths") or []:
        if ":" in path or "*" in path:
            continue  # a pattern, not one page
        key = route_key(ctx.resolve(path))
        if key in reached or any(item["path"] == key for item in missing):
            continue
        if str((ctx.untested.get(key) or {}).get("reason") or "").startswith("needs_signin"):
            missing.append({"path": key, "why": "it redirects to sign-in"})
    return missing


def summarize(ctx: RunContext, results: list[dict[str, Any]], started: float, cancelled: bool) -> dict[str, Any]:
    by_severity: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    third_party: dict[str, int] = {}
    site: dict[str, int] = {}
    for issue in ctx.issues.values():
        origin = issue_origin(issue)
        if origin == "third_party":
            # Another plugin's, a tracker's or a CDN's problem: counted apart, never a reason for the run to fail.
            root = issue["details"].get("source_root") or "other"
            third_party[root] = third_party.get(root, 0) + 1
            continue
        if origin == "site":  # the server's, the headers', the site's speed: not the project under test
            site[issue["kind"]] = site.get(issue["kind"], 0) + 1
            continue
        by_severity[issue["severity"]] = by_severity.get(issue["severity"], 0) + 1
        by_kind[issue["kind"]] = by_kind.get(issue["kind"], 0) + 1
    usage = ctx.db.one(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(cached), 0) AS hits, COALESCE(SUM(cost_usd), 0) AS cost, "
        "COALESCE(SUM(tier = 'agent'), 0) AS agent, "
        "COALESCE(SUM(tokens_in), 0) AS tokens_in, COALESCE(SUM(tokens_out), 0) AS tokens_out "
        "FROM ai_usage WHERE run_id = ?", [ctx.run_id],
    ) or {}
    # Journeys written by a model may hold a wrong guess; they are reported but do not fail the run.
    failed_for_sure = sum(r["status"] == "failed" and r["source"] != "ai" for r in results)
    # A failure the harness caused (the scenario as written, LeanQA's lookup, the network or a rate limit) says
    # nothing about the app: alone, such failures make the run incomplete, not failed.
    harness = [r["name"] for r in results if r["status"] == "failed" and r["source"] != "ai"
               and result_cause(r) in HARNESS_CAUSES]
    failed_for_sure -= len(harness)
    # The audit verdict counts what audits and the monitor found; a scenario's own failure is the scenarios verdict.
    blocking = audit_blocking(ctx.issues.values())
    own_failures = by_severity.get("critical", 0) + by_severity.get("high", 0) - blocking  # high assertion issues
    # A role that could not sign in (or signed in as someone else) left its pages untested: the run cannot pass on
    # the strength of what it skipped. Nor can a run in which no scenario ran at all.
    roles_failed = dict(ctx.failed_roles)
    nothing_ran = bool(results) and all(r["status"] == "skipped" for r in results)
    # Nothing failed, but a scenario of the caller's ended on an action nothing checked: not a pass either.
    added = set(ctx.options.get("added") or [])
    unchecked = [r["name"] for r in results if r["status"] == "incomplete" and r["source"] != "ai"
                 and r["name"] not in added]
    status = "cancelled" if cancelled else (
        "failed" if failed_for_sure or blocking or own_failures or roles_failed or nothing_ran else
        "incomplete" if unchecked or harness else "passed")
    if own_failures and not blocking:
        ctx.log(f"verdicts: {own_failures} high issue(s) are the scenarios' own failures: the audit verdict stays "
                "passed, the scenarios verdict says failed")
    # The page the url named was never opened: whatever passed says nothing about it (round 18).
    requested = None if cancelled else _requested_not_opened(ctx)
    if requested is not None:
        ctx.log(f"the requested page {requested['path']} was never opened ({requested['why']}); the run says nothing "
                "about it", "warning")
        if status == "passed":
            status = "incomplete"
            ctx.log(f"run is incomplete, not passed: {requested['path']} was never opened")
    # Pages the caller listed that only showed the sign-in page: the sign-in page passing says nothing about them.
    not_tested = [] if cancelled else _requested_not_tested(ctx)
    if not_tested:
        ctx.log(f"{len(not_tested)} requested page(s) only showed the sign-in page and were not tested: "
                + ", ".join(item["path"] for item in not_tested[:10]), "warning")
        if status == "passed":
            status = "incomplete"
            ctx.log("run is incomplete, not passed: requested pages need a signed-in role (signin.roles) to be tested")
    if status == "incomplete" and unchecked:
        ctx.log(f"run is incomplete, not passed: {len(unchecked)} scenario(s) end on an unchecked action: "
                + ", ".join(unchecked[:5]))
    if status == "incomplete" and harness:
        ctx.log(f"run is incomplete, not failed: its {len(harness)} failure(s) are harness problems (the scenario, "
                "LeanQA or the environment), not app defects: " + ", ".join(harness[:5]))
    not_reached = {r["name"]: [s["label"] for s in r.get("steps") or [] if s.get("status") == "not_reached"]
                   for r in results}
    unverified = sum(1 for issue in ctx.issues.values() if (issue.get("details") or {}).get("unverified"))
    if unverified:
        ctx.log(f"{unverified} expectation(s) written by a model failed without ever having held: listed as unverified, "
                "not as app defects")
    return {
        "status": status,
        **({"unverified_expectations": unverified} if unverified else {}),
        # The verdicts behind the one status: the scenarios' own checks, what the audits found (critical/high), and
        # whether every declared role signed in as itself.
        "verdicts": {"scenarios": "failed" if failed_for_sure or nothing_ran or own_failures else
                     "incomplete" if unchecked or harness else "passed",
                     "audit": "failed" if blocking else "passed", "blocking": blocking,
                     **({"roles": "failed" if roles_failed else "passed"} if declared_roles(ctx) else {})},
        **({"roles_failed": roles_failed} if roles_failed else {}),
        **({"harness_only": harness} if harness and not failed_for_sure else {}),
        **({"requested_not_opened": requested} if requested is not None else {}),
        **({"requested_not_tested": not_tested} if not_tested else {}),
        # A role whose sign-in was blocked (a captcha, a missing secret): none of its scenarios tested anything.
        **({"roles_not_tested": untested_roles} if (untested_roles := {
            role: {"why": why, "scenarios": [r["name"] for r in results
                                             if r["status"] == "skipped" and f"role “{role}”" in (r.get("error") or "")]}
            for role, why in roles_failed.items()
            if (ctx.identities.get(role) or {}).get("status") != "mismatch"}) else {}),
        "writes": _writes_summary(ctx),
        # Which leanqa.yml this run read (or none): a run bound to a project without the file shows it here.
        "project_file": ctx.spec.source if ctx.spec is not None else "",
        "project_folder": bool(ctx.project.get("path")),
        **({"build": ctx.build} if ctx.build else {}),
        **({"host": ctx.host_load} if ctx.host_load else {}),
        **({"identities": ctx.identities} if ctx.identities else {}),
        **({"not_reached": {k: v[:20] for k, v in not_reached.items() if v}}
           if any(not_reached.values()) else {}),
        **({"stopped": ctx.stop_info} if cancelled and ctx.stop_info else {}),
        "scenarios": _scenario_counts(ctx, results),
        "issues": {"total": len(ctx.issues) - sum(third_party.values()) - sum(site.values()),
                   "by_severity": by_severity, "by_kind": by_kind,
                   **({"third_party": {"total": sum(third_party.values()), "by_source": third_party}}
                      if third_party else {}),
                   **({"site": {"total": sum(site.values()), "by_kind": site}} if site else {})},
        "timing": _timing(ctx),
        "pages": (coverage := _coverage_summary(ctx))["count"],  # one count, used by every line that says pages
        "pages_behind_signin": ctx.behind_signin,
        "actions": dict(ctx.actions),
        # A page that asked to sign in is no gap when a scenario then signed in by itself.
        "notices": [{k: v for k, v in n.items() if k != "ts"} for n in list(ctx.notices.values())[:20]
                    if not (ctx.scenario_signed_in and n["code"] == "signin-skipped")],
        "signed_in_by_scenario": ctx.scenario_signed_in,
        "needs_model": sorted({n["needs_model"] for n in ctx.notices.values() if n["needs_model"]}),
        "signed_in": ctx.signed_in,
        "roles": declared_roles(ctx),
        "visited": sorted({urlsplit(e.get("url") or "").path.rstrip("/") or "/" for e in ctx.sitemap.values()}
                          | ctx.opened)[:300],
        "untested": _untested_summary(ctx),
        "coverage": coverage,
        "user_actions": [{k: v for k, v in a.items()} for a in ctx.user_actions],
        **({"scope": ctx.scope} if ctx.scope else {}),
        **({"maybe_load": load} if (load := _maybe_load(ctx)) else {}),
        **({"audits": list(ctx.project_settings["audits"])} if ctx.project_settings.get("audits") is not None
           else {}),
        **({"api": ctx.api_checks.summary()} if ctx.api_checks is not None else {}),
        **({"code_weight": ctx.code_weight} if ctx.code_weight else {}),  # unused_code: own JS and CSS per page
        **({"memory": ctx.memory_readings} if ctx.memory_readings else {}),  # memory: heap readings per page
        **({"api_access": ctx.api_access} if ctx.api_access else {}),
        "blocked": ctx.guard.summary() if ctx.guard is not None else [],
        **({"network": ctx.netlog.summary()} if getattr(ctx, "netlog", None) is not None else {}),
        "duration_ms": int((time.time() - started) * 1000),  # wall time, waiting included
        # The same time told apart: what the run spent testing and what it spent waiting for a person or the agent.
        "active_ms": max(int((time.time() - started - ctx.progress.waited()) * 1000), 0),
        "waited_ms": int(ctx.progress.waited() * 1000),
        "ai": {
            # calls: every answer used; of those, cached came from earlier runs and agent from the coding agent, so
            # only calls - cached - agent reached a model and spent tokens.
            "calls": int(usage.get("calls") or 0), "cached": int(usage.get("hits") or 0),
            "agent": int(usage.get("agent") or 0),
            "cost_usd": round(float(usage.get("cost") or 0), 6),
            "tokens_in": int(usage.get("tokens_in") or 0), "tokens_out": int(usage.get("tokens_out") or 0),
        },
    }


def _scenario_counts(ctx: RunContext, results: list[dict[str, Any]]) -> dict[str, Any]:
    """Passed / failed / skipped of the caller's own scenarios; those LeanQA added (a goal's packs, a scope's crawl,
    changed pages) under ``added``, so "x/y" counts what was asked for."""
    def counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
        skipped = sum(r["status"] == "skipped" for r in rows)
        failed = sum(r["status"] == "failed" for r in rows)
        incomplete = [r["name"] for r in rows if r["status"] == "incomplete"]
        return {"total": len(rows), "passed": sum(r["status"] == "passed" for r in rows), "failed": failed,
                **({"skipped": skipped} if skipped else {}),
                **({"incomplete": len(incomplete), "incomplete_names": incomplete[:10]} if incomplete else {})}

    added = set(ctx.options.get("added") or [])
    own = [r for r in results if r["name"] not in added]
    extra = [r for r in results if r["name"] in added]
    if not added or not own:
        return counts(results)
    return {**counts(own), "added": {**counts(extra), "names": [r["name"] for r in extra][:10]}}


def _timing(ctx: RunContext) -> dict[str, Any]:
    """Where the time went: average seconds per kind of step, and the clicking phases (so slow parts show)."""
    steps = {action: {"count": len(times), "avg_s": round(sum(times) / len(times), 1),
                      "total_s": round(sum(times), 1)}
             for action, times in ctx.step_times.items() if times}
    phases = {k: round(v, 1) for k, v in ctx.phase_times.items()}
    return {"steps": steps, "phases": phases, **ctx.progress.timing()}  # before_s / after_s: see core._overhead


def _untested_summary(ctx: RunContext) -> dict[str, Any]:
    by_reason: dict[str, int] = {}
    for item in ctx.untested.values():
        key = item["reason"].split(" (")[0].split(":")[0]
        by_reason[key] = by_reason.get(key, 0) + 1
    return {"total": len(ctx.untested), "by_reason": by_reason, "items": list(ctx.untested.values())[:200]}


def _save_sitemap(ctx: RunContext) -> None:
    project = ctx.db.get("projects", ctx.project["id"])
    if not project:
        return
    analysis = project.get("analysis") or {}
    analysis["sitemap"] = [
        {k: v for k, v in entry.items() if k in ("url", "title", "status", "forms", "depth")}
        for entry in list(ctx.sitemap.values())[:200]
    ]
    ctx.db.update("projects", project["id"], {"analysis": analysis})


async def _run_signed_out(ctx: RunContext, session: BrowserSession, scenario_id: str, source: str,
                          scenario: Scenario, index: int, total: int) -> dict[str, Any]:
    """A scenario with ``signed_in: false``: it starts without the run's session (it signs in itself, or tests what
    a visitor sees), and the session comes back after it for the scenarios that follow."""
    origin = _origin_of(ctx.base_url)
    kept = session.saved_state
    if kept is None:
        try:
            kept = await session.context.storage_state()  # type: ignore[assignment]
        except Exception:
            kept = None
    was = ctx.signed_in
    await session.forget_state(origin)
    ctx.signed_in, ctx.signed_out_scenario = False, True
    ctx.log(f"“{scenario.name}” starts signed out (signed_in: false); the run's session comes back after it")
    try:
        return await _run_scenario(ctx, session, scenario_id, source, scenario, index, total)
    finally:
        ctx.signed_out_scenario = False
        await session.forget_state(origin)  # whatever the scenario signed in as
        if kept and (kept.get("cookies") or kept.get("origins") or kept.get("session_storage")):
            await session.restore_state(kept)
        ctx.signed_in = was


async def _run_scenario(ctx: RunContext, session: BrowserSession, scenario_id: str, source: str,
                        scenario: Scenario, index: int, total: int) -> dict[str, Any]:
    ctx.scenario = scenario.name
    ctx.viewport = scenario.viewport
    ctx.page_actions, ctx.variables, ctx.last_status = [], dict(scenario.variables), None
    ctx.idle_click, ctx.scenario_moved, ctx.signin_redirect = "", False, ""
    ctx.typed, ctx.goto_landed = [], ""
    from . import client_address

    address = client_address.choose(ctx, scenario)
    client_address.switch(ctx, address)
    if address:
        ctx.variables.setdefault("client_address", address)
        await client_address.install(ctx, session.context)
        ctx.log(f"“{scenario.name}” sends client address {address} ({client_address.header_name(ctx)})")
    sequence = scenario.run_steps  # setup, then steps; the teardown runs after them, whatever happened
    if "ai" in scenario.tags:
        source = "ai"
    ctx.scenario_source = source
    ctx.event({"type": "scenario.start", "name": scenario.name, "index": index, "total": total, "source": source,
               "steps": [scenario.step_label(n) for n in range(1, len(sequence) + 1)]})
    ctx.progress.scenario_started(index)
    ctx.progressed(force=True)
    started = time.time()
    page = await session.acquire_page(scenario.viewport)
    ctx.start_keys = await _left_keys(ctx, session) if index > 1 else []
    # Answers the scenario declares (expect_request) are expected from its first step on, not only from that step.
    ctx.expected_requests = [s.value for s in sequence if s.action in RESPONSE_CHECKS]
    ctx.responses.clear()
    ctx.response_bodies.clear()
    ctx.scenario_began = ctx.step_began = time.time()
    monitor = PageMonitor(page, ctx)
    console_watch(page, monitor)  # expect_no_console_errors reads what the page logged since it opened
    if session.carried:
        # The start page is still open from the pre-flight. A scenario that checks the open page first loads it
        # again now, with the monitor listening, so errors raised while it loads are not missed.
        session.carried = False
        first = sequence[0].action if sequence else ""
        if first in NEEDS_PAGE - {"crawl"} and page.url.startswith("http"):
            try:
                await page.goto(page.url, wait_until="domcontentloaded")
                await settle(page)
            except Exception:
                pass
    ctx.page = page  # lets the server stream this page to the panel
    ctx.event({"type": "screen", "action": "attach"})
    steps: list[dict[str, Any]] = []
    teardown: list[dict[str, Any]] = []
    status, error = "passed", ""
    tracing = False
    if ctx.settings.trace:
        try:
            await session.context.tracing.start(screenshots=True, snapshots=True)
            tracing = True
        except Exception:
            pass
    checked = False  # has a check of this scenario passed yet? (a first failed check may be the old state's)
    try:
        setup = _setup_steps(ctx)
        for step in setup:
            await _execute(page, step, ctx, monitor)
        for number, step in enumerate(sequence, 1):
            await ctx.checkpoint()
            label = scenario.step_label(number)
            record = {"index": number, "label": label, "status": "running", "duration_ms": 0, "error": "", "note": ""}
            ctx.event({"type": "step", "scenario": scenario.name, **record, "total": len(sequence)})
            await ctx.bar(page, **{"scenario": scenario.name, "step": label, "index": number,
                              "total": len(sequence), "status": "running"})
            began = time.time()
            working_since = ctx.progress.active()  # time spent waiting for a person or the agent is left out
            crashes = len(monitor.app_errors)
            if step.action in NAVIGATING or number == 1:
                page_errors_from = crashes  # errors of the page this step works on: since it was opened
            ctx.next_step = sequence[number] if number < len(sequence) else None
            ctx.current_step = f"step {number} ({label})"
            ctx.scenario_moved = bool(setup) or number > 1
            ctx.failure_element = None
            judged = ""  # "unverified" or "regression": how a failed check a model wrote was classed
            try:
                note = await _execute(page, step, ctx, monitor, record)
                ctx.step_began = began
                record["status"] = "healed" if note.startswith("healed") else "passed"
                record["note"] = note
                crashed = await _crashed(page, ctx, step, monitor, crashes)
                if crashed:
                    raise StepFailed(crashed)
                if step.action in ASSERTIONS:  # it held: a later failure of the same check is the app's change
                    _remember_held(ctx, step, page.url, note)
            except StepSkipped as exc:
                record["status"], record["note"] = "skipped", str(exc)
                if isinstance(exc, SignInBlocked):
                    status, error = "skipped", str(exc)
            except RunCancelled:
                raise
            except Exception as exc:
                if page.is_closed() or is_closed_error(exc):  # not a defect of the app: the window went away
                    raise BrowserGone("the browser was closed during this scenario, so it could not finish") from exc
                record["status"] = "failed"
                record["error"] = _explain(exc)
                # Every failure says where it happened and what the page shows (its address, title, error and
                # status messages), whichever step it was.
                if (not BEFORE_MARK.search(record["error"]) and not page.is_closed() and page.url.startswith("http")
                        and step.action not in WIDE_STEPS | {"command", "request"}):
                    record["error"] += await _before(ctx, page)
                if ctx.idle_click and step.action not in ("click", "dblclick"):
                    record["error"] += (f"\nNote: {ctx.idle_click} changed nothing (no request, no navigation, no "
                                        "change on the page), so this step ran on the same page as before it. "
                                        "It may have clicked a text or a button that does nothing")
                log = getattr(exc, "call_log", "") or call_log(exc)
                if log:
                    record["call_log"] = log
                cause = await _crash_cause(monitor, page_errors_from)
                if cause and "the page crashed" not in record["error"]:
                    record["error"] += f"\nProbably because the page crashed: {cause}"
                if not checked and ctx.start_keys and step.action in ASSERTIONS | {"wait_until"}:
                    record["error"] += _left_keys_note(ctx)
                if (ctx.signed_in and not isinstance(exc, StepFailed) and step.action != "goto"
                        and auth.SIGNIN_PATH.search(urlsplit(page.url).path)):
                    record["error"] = session_ended(ctx) + f"\n\n(The step itself said: {record['error'][:300]})"
                elif ctx.signin_redirect and step.action != "goto":
                    record["error"] = (
                        f"The browser was already signed in when this step ran, so {ctx.signin_redirect} and the "
                        "sign-in form is not there (LeanQA signs in once before the scenarios). Drop the scenario's "
                        "sign-in steps, or set signed_in: false on the scenario so it starts signed out."
                        f"\n\n(The step itself said: {record['error'][:300]})")
                    record["cause"] = "scenario"
                    ctx.log(f"step {number} failed after {ctx.signin_redirect}: said as a scenario problem")
                culprit = exc
                if "cause" not in record:  # a model's check that never held is a guess, not a defect
                    culprit, record["error"], judged = _judge_model_check(
                        ctx, step, exc, record["error"], page.url, number)
                record.setdefault("cause", failure_cause(culprit, step, record["error"]))
                if judged == "unverified":
                    record["unverified"] = True
                element = ctx.failure_element or await _element_box(page, step, ctx)
                if element:
                    record["element"] = element
                status, error = "failed", f"step {number} ({label}): {record['error']}"
            record["duration_ms"] = int((time.time() - began) * 1000)
            worked = ctx.progress.active() - working_since
            ctx.step_times.setdefault(step.action, []).append(round(worked, 2))
            if record["status"] != "skipped":
                ctx.progress.step_measured(step.action, worked)
            # A refused change (4xx to a request that is not GET) waits: a later text check may show it was the
            # expected answer, or the same request may be sent again and succeed (confirm, then retry).
            if ctx.password_filled and step.action != "fill" and record["status"] != "failed":
                await _signed_in_by_scenario(page, ctx)
            failed = record["status"] == "failed"
            if not failed and step.action in ASSERTIONS | {"wait_until"}:
                checked = True
            await monitor.flush(hold_validation=not failed)
            if monitor.held:
                checked = step.action in AFTER_SUBMIT and not failed
                dropped = await monitor.judge_held(checked, final=failed)
                if dropped:
                    record["note"] = "; ".join(filter(None, [record["note"], "expected refusal: " + ", ".join(dropped)]))
            if record["status"] == "failed":
                ctx.forget_shot(page)
                shot = await ctx.screenshot(page, "failure")
                record["screenshot"] = shot
                markup = await ctx.failure_html(page)  # the page's markup as it is now, beside the picture
                if markup:
                    record["html"] = markup
                seen_only = await _screen_only_text(page, ctx, shot)  # text drawn in pixels, not in the markup
                if seen_only:
                    record["screen_text"] = seen_only
                    said = " Text on screen that is not in the page's markup: " + "; ".join(
                        f"“{line[:120]}”" for line in seen_only[:SCREEN_TEXT_SAID]) \
                        + (f" and {len(seen_only) - SCREEN_TEXT_SAID} more" if len(seen_only) > SCREEN_TEXT_SAID
                           else "") + "."
                    record["error"] += "\n" + said.strip()
                    error += "\n" + said.strip()
                # An inspect step the scenario never reached still looks at the page: a broken page is the one
                # somebody most wants to see inside.
                later = next((s for s in sequence[number:] if s.action == "inspect"), None)
                if later is not None:
                    from .inspector import inspect_page

                    ctx.log(f"step {number} failed before the inspect step: inspecting the page as it is now")
                    record["inspect"] = (await inspect_page(page, ctx, later.value))["file"]
                # A journey written by a model can contain a wrong guess, so it never fails a run by itself; nor
                # does a scenario that cannot run as written (its target is not on the page, it signs in twice).
                by_model = source == "ai"
                cause = record.get("cause") or "unclear"
                if cause == "tool":
                    ctx.log(f"step {number} failed on LeanQA's own lookup: medium, listed as a LeanQA problem")
                if cause == "scenario" and judged != "unverified":
                    ctx.log(f"step {number} failed because of how the scenario is written ({record['error'][:120]}"
                            "): medium, listed under scenario problems")
                unverified = judged == "unverified"
                await ctx.add_issue(
                    "assertion",
                    "medium" if by_model or cause in ("scenario", "tool", "environment") else "high",
                    (f"Unverified expectation in scenario “{scenario.name}” (step {number})" if unverified
                     else f"Scenario “{scenario.name}” failed at step {number}"),
                    (UNVERIFIED_ISSUE + f"\n\nStep: {label}\n\n{record['error']}" if unverified else
                     f"Step: {label}\n\n{record['error']}"
                     + ("\n\nThis scenario was written by a model. Check that the expectation itself is right "
                        "before treating this as a defect; edit or delete the scenario if it is not."
                        if by_model else "")),
                    page=page, screenshot=shot,
                    details={"step": number, "steps": [scenario.step_label(n) for n in range(1, len(sequence) + 1)],
                             **({ISSUE_HTML_KEY: markup} if markup else {}),
                             "source": source, "cause": cause, **({"unverified": True} if unverified else {}),
                             **({"element": record["element"]} if record.get("element") else {}),
                             **({"call_log": record["call_log"]} if record.get("call_log") else {})},
                    fingerprint=f"assertion|{scenario.name}|{number}|{ctx.viewport}",
                )
            steps.append(record)
            ctx.progress.step_done()
            ctx.progressed()
            ctx.event({"type": "step", "scenario": scenario.name, **record, "total": len(sequence)})
            await ctx.bar(page, **{"scenario": scenario.name, "step": label, "index": number,
                              "total": len(sequence), "status": record["status"]})
            if record["status"] == "failed" or status == "skipped":
                break
        teardown, teardown_error = await _teardown(page, ctx, monitor, scenario)
        if teardown_error and status == "passed":
            status, error = "failed", teardown_error
    except RunCancelled:
        status, error = "cancelled", "cancelled by the user"
    except BrowserGone as exc:
        status, error = "failed", str(exc)
        ctx.log(f"scenario “{scenario.name}” stopped: {exc}", "error")
    except Exception as exc:  # setup steps or an unexpected browser failure
        if page.is_closed() or is_closed_error(exc):
            status, error = "failed", "the browser was closed during this scenario, so it could not finish"
            ctx.log(f"scenario “{scenario.name}” stopped: {error}", "error")
        else:
            status, error = "failed", _explain(exc)
            await ctx.add_issue(
                "assertion", "high", f"Scenario “{scenario.name}” could not run", error, page=page,
                fingerprint=f"assertion|{scenario.name}|setup",
            )
    finally:
        await flows.reset_conditions(ctx)  # a throttle step lasts to the end of its scenario, also a failed one
        trace = ""
        if tracing:
            try:
                if status == "failed":
                    path = ctx.run_dir / f"trace-{new_id()}.zip"
                    await session.context.tracing.stop(path=str(path))
                    trace = f"{ctx.run_id}/{path.name}"
                else:
                    await session.context.tracing.stop()
            except Exception:
                pass
        ctx.page = None
        try:
            await monitor.judge_held(False)
            await monitor.flush()
        except Exception:
            pass
        ctx.expected_requests = []
        ctx.current_step = ""
        watch = getattr(monitor, "console_watch", None)
        if watch is not None:
            watch.detach()
        monitor.detach()
        ended_on = "" if page.is_closed() else page.url
        await _refresh_session(ctx, session, page)
        await session.release_page(page)
        if ctx.base_url:
            parts = urlsplit(ctx.base_url)
            await session.reset_state(f"{parts.scheme}://{parts.netloc}")

    stopped_at = len(steps)
    steps += _not_reached(scenario, len(steps), "an earlier step failed" if status == "failed" else
                          "the scenario was cancelled" if status == "cancelled" else "the scenario stopped")
    for number, step in enumerate(scenario.run_steps, start=1):
        check = STEP_CHECK_ACTIONS.get(step.action)
        if check and number > stopped_at:
            ctx.not_reached_checks.setdefault(check, f"“{scenario.name}” stopped at step {stopped_at}")
    checks, unchecked = _checks_of(sequence, steps)
    counted = [c for c in checks if c.startswith("request")]
    if counted and status == "passed":
        ctx.log(f"“{scenario.name}”: {len(counted)} passed request step(s) with expect_status / expect_json counted "
                f"as checks: {', '.join(counted)[:200]}")
    if status == "passed" and unchecked:
        # It did what it said, but nothing confirmed the result of its last action: not a pass.
        status = "incomplete"
        error = (f"no check after step {unchecked['index']} ({unchecked['label']}): the scenario ran, but nothing "
                 "confirmed what that step should lead to. Add an expect_* step (or wait_until) after it")
        ctx.log(f"“{scenario.name}”: incomplete, {error}")
    steps += teardown
    result = ctx.redact({
        "id": new_id(), "run_id": ctx.run_id, "scenario_id": scenario_id, "name": scenario.name, "source": source,
        "status": status, "duration_ms": int((time.time() - started) * 1000), "steps": steps, "error": error,
        "checks": checks,
        "host": urlsplit(ended_on).netloc if ended_on.startswith("http") else "",
    })
    ctx.db.insert("results", result)
    ctx.progress.scenario_ended(index)
    ctx.event({"type": "scenario.end", "name": scenario.name, "status": status, "index": index, "total": total,
               "duration_ms": result["duration_ms"], "error": error, "trace": trace})
    ctx.progressed(force=True)
    return result


async def _teardown(page: Page, ctx: RunContext, monitor: PageMonitor, scenario: Scenario
                    ) -> tuple[list[dict[str, Any]], str]:
    """The scenario's teardown steps, all of them, also after a failed step: put back what setup changed. Returns
    their records and the first failure ("" when none)."""
    records, first = [], ""
    base = len(scenario.run_steps)
    for offset, step in enumerate(scenario.teardown, 1):
        record = {"index": base + offset, "label": f"teardown: {step.label()}", "status": "passed",
                  "duration_ms": 0, "error": "", "note": ""}
        began = time.time()
        try:
            record["note"] = await _execute(page, step, ctx, monitor, record)
        except RunCancelled:
            raise
        except Exception as exc:
            record["status"], record["error"] = "failed", _explain(exc)
            first = first or f"teardown step {offset} ({step.label()}): {record['error']}"
        record["duration_ms"] = int((time.time() - began) * 1000)
        records.append(record)
        ctx.event({"type": "step", "scenario": scenario.name, **record, "total": base + len(scenario.teardown)})
    return records, first


async def _refresh_session(ctx: RunContext, session: BrowserSession, page: Page) -> None:
    """Apps rotate their tokens: keep the newest signed-in state, not the one from signing in."""
    if not ctx.signed_in or page.is_closed() or not ctx.same_origin(page.url):
        return
    if SIGNIN_PATH.search(urlsplit(page.url).path):
        return
    try:
        await session.remember_state(known_only=True)
    except Exception:
        pass


def _setup_steps(ctx: RunContext) -> list[Step]:
    raw = ctx.project_settings.get("setup_steps")
    if not raw:
        return []
    data = yaml.safe_load(raw) if isinstance(raw, str) else raw
    return [Step.parse(item) for item in data or []]


# Where _before's account of the page starts inside a failure message.
BEFORE_MARK = re.compile(r"\. (Before this check LeanQA|The page is now) ")


def _explain(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    # The failure itself is cut to a readable size; what the page shows (added by _before) is kept after it, so a
    # long failure never loses its address and error messages.
    mark = BEFORE_MARK.search(text)
    head, tail = (text[:mark.start()], text[mark.start():]) if mark else (text, "")
    lines = [line for line in head.splitlines() if line.strip() and "Call log" not in line and not line.startswith("  - ")]
    return "\n".join(lines[:6])[:900] + " ".join(tail.split("\n"))[:1500]



ROUTE_SETTLE_MS = 2000  # how long goto waits for an app's router to stop changing the address
ROUTE_QUIET_MS = 400  # ... the address must stay the same this long


async def route_settled(page: Page, timeout_ms: int) -> bool:
    """Wait until the address stops changing (a client-side router that redirects after loading) and the page's own
    requests and DOM are quiet. True when it settled in time."""
    deadline = time.monotonic() + timeout_ms / 1000
    url, since = page.url, time.monotonic()
    while time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        if page.url != url:
            url, since = page.url, time.monotonic()
        elif (time.monotonic() - since) * 1000 >= ROUTE_QUIET_MS:
            break
    else:
        return False
    try:
        left = max(100, int((deadline - time.monotonic()) * 1000))
        await page.evaluate(js.DOM_QUIET, {"quiet": 250, "max": min(left, 1500)})
    except Exception:
        pass
    return True


async def _wait_until(check, timeout_ms: int, stable_ms: int = 0) -> bool:
    """Poll ``check`` until it is true (and, with ``stable_ms``, has stayed true that long without a break)."""
    deadline = time.monotonic() + timeout_ms / 1000
    held_since: float | None = None
    while True:
        try:
            ok = bool(await check())
        except Exception:
            ok = False
        now = time.monotonic()
        if ok:
            held_since = now if held_since is None else held_since
            if (now - held_since) * 1000 >= stable_ms:
                return True
        else:
            held_since = None  # a break: the hold starts again
        if now >= deadline:
            return False
        await asyncio.sleep(0.05 if held_since is not None else 0.15)


async def _passed_while_busy(page: Page, ctx: RunContext, what: str, stable_ms: int) -> str:
    """A negative check (a text gone, an element hidden) that passed while the page still had requests in
    flight may have caught a moment of loading, not the next state: said in the step note and as a notice."""
    if stable_ms:
        return ""
    from .netwatch import NetWatch

    busy = NetWatch.of(page).busy()
    if not busy:
        return ""
    warning = (f"passed while {busy} request{'s' if busy != 1 else ''} from the page {'were' if busy != 1 else 'was'} "
               "in flight, so the app may have cleared it only while loading; add stable_ms (e.g. 500) to require "
               "the state to hold")
    ctx.log(f"{what}: {warning}", "warning")
    ctx.notice("negative-while-busy", "A “gone” check passed while the page was still loading",
               f"{what} {warning}. A screen that blanks its content during a request passes such a check before "
               "the next screen is there.", url=page.url)
    return f"; {warning}"


async def _wait_until_step(page: Page, ctx: RunContext, value: dict[str, Any], default_ms: int) -> str:
    """Poll until the text shows (or is gone), the address matches or the target is visible: for what becomes
    true later (a reply after a timeout, a cron job). Checks every second for a pause or cancel."""
    limit = int(value.get("timeout_ms") or default_ms)
    stable = int(value.get("stable_ms") or 0)
    began = time.monotonic()

    # Text is looked for where a person reads it: in the page and in its open shadow roots (a chat widget), and
    # only where it is drawn (not hidden, not for screen readers only), like expect_text.
    if value.get("text"):
        wanted = str(value["text"])
        subject = f"the text “{wanted}”"
        what = f"{subject} to show"

        echoed = {"seen": False}

        async def check() -> bool:
            if await _text_state(page, wanted) != "shown":
                return False
            if not _typed_holding(ctx, wanted):
                return True
            where = await _beyond_typed(page, ctx, wanted)  # the scenario typed it: its echo does not count
            echoed["seen"] = where == "echo"
            return where == "app"
    elif value.get("no_text"):
        wanted = str(value["no_text"])
        subject = f"the text “{wanted}”"
        what = f"{subject} to go away"

        async def check() -> bool:
            return await _text_state(page, wanted) != "shown"
    elif value.get("settled"):
        subject = "the app's route"
        what = f"{subject} to settle (the address unchanged and the page quiet)"

        async def check() -> bool:
            return await route_settled(page, 1000)
    elif value.get("url"):
        wanted = str(value["url"])
        subject = "the address"
        what = f"{subject} to contain “{wanted}”"

        async def check() -> bool:
            return _matches(page.url, wanted)
    else:
        from ..scenarios.model import Target

        target = Target.parse(value["target"])
        subject = target.describe()
        what = f"{subject} to be visible"

        async def check() -> bool:
            try:
                await resolve(page, target, ctx, timeout_ms=0, heal=False)
                return True
            except TargetNotFound:
                return False
    deadline = began + limit / 1000
    held = f" and stay so for {stable / 1000:g}s" if stable else ""
    while True:
        # A hold must not be cut by the slices (they exist for pause and cancel): with stable_ms one slice is
        # long enough to hold it.
        slice_ms = max(0, min(max(1000, stable + 500), (deadline - time.monotonic()) * 1000))
        if await _wait_until(check, int(slice_ms), stable):
            note = f"{subject} after {time.monotonic() - began:.1f}s" + (f" (held {stable / 1000:g}s)" if stable
                                                                         else "")
            if value.get("no_text"):
                note += await _passed_while_busy(page, ctx, f"wait_until no_text “{value['no_text']}”", stable)
            return note
        if time.monotonic() >= deadline and value.get("text") and echoed["seen"]:
            return f"{subject} after {time.monotonic() - began:.1f}s; " + _echo_note(ctx, page, wanted, "wait_until")
        if time.monotonic() >= deadline:
            message = (f"waited {limit / 1000:g}s for {what}{held}, but it did not happen (wait_until timeout_ms "
                       f"waits longer, up to 300000)")
            if value.get("text") and await _missed(page, str(value["text"])):
                ctx.log(f"wait_until: “{str(value['text'])[:60]}” is visible to the browser but not to LeanQA's "
                        "text lookup: reported as a LeanQA problem", "warning")
                raise ToolMissed(message + ". The browser does show this text, so LeanQA's own text lookup missed "
                                 "it: a LeanQA problem, not the app's" + await _before(ctx, page))
            raise StepFailed(message + await _before(ctx, page))
        await ctx.checkpoint()


async def _scoped_text(page: Page, target: Any, ctx: RunContext) -> str | None:
    """The text a person can read in the elements a text check's ``within`` names: all of them, or the last N.
    Elements that are not drawn (hidden, faded out, cut off, off the page) are left out. None: nothing on the
    page matches ``within`` at all."""
    for locator in build_locators(page, target, testid_attribute(ctx)):
        try:
            if not await locator.count():
                continue
            texts = await locator.evaluate_all(js.SHOWN_TEXTS)
        except Exception:
            continue
        if target.last:
            texts = texts[-target.last:]
        elif target.nth is not None:
            texts = texts[target.nth:target.nth + 1]
        return "\n".join(texts)
    return None


# Why a step failed, for the summary: "app" (the app did not do what was checked: an assertion that found its
# target, an HTTP error, a crash), "scenario" (the scenario cannot run as written: its target is not on the page or
# is not the kind of control the step needs, a secret is missing) or "unclear" (anything else: a timeout while
# acting, a browser error).
HARNESS_CAUSES = ("scenario", "tool", "environment")  # the harness was wrong, not the app


def result_cause(result: dict[str, Any]) -> str:
    """The cause of a failed result: its failed step's (app | scenario | tool | environment | unclear)."""
    steps_ = result.get("steps") or []
    if isinstance(steps_, str):
        try:
            steps_ = json.loads(steps_)
        except ValueError:
            steps_ = []
    step = next((s for s in steps_ if isinstance(s, dict) and s.get("status") == "failed"), {})
    return str(step.get("cause") or "unclear")


SCENARIO_ERRORS = ("could not find element", "no such enabled control", "elements match", "is not on the page")


def _crash_or_server_error(error: str) -> bool:
    return "the page crashed" in error or re.search(r"answered with HTTP 5\d\d", error) is not None


def failure_cause(exc: BaseException, step: Step, error: str) -> str:
    from ..secrets import MissingSecret

    if isinstance(exc, MissingSecret):
        return "scenario"
    if isinstance(exc, ToolMissed):
        return "tool"  # LeanQA's own lookup missed what the browser shows: not the app, not the scenario
    if isinstance(exc, EnvironmentProblem):
        return "environment"  # the address did not answer fully, twice: a gateway, tunnel or network
    if isinstance(exc, StepNotShown | UnverifiedExpectation | RedirectedExpectation):
        # a field on a step not opened yet; a model's guess never seen to hold; an address the app replaces
        return "scenario"
    if _crash_or_server_error(error):
        return "app"
    if step.action in ASSERTIONS:
        return "app"  # a check that does not see what it names: the app does not show it (or the check is wrong)
    if isinstance(exc, TargetNotFound) or any(error.startswith(e) for e in SCENARIO_ERRORS):
        return "scenario"  # an action whose target is not there as written
    if isinstance(exc, StepFailed):
        return "app"
    return "unclear"


# --- what has held (round 18) ----------------------------------------------------------------------------------
HELD_KEEP = 500  # how many held expectations a project remembers (the most recent)
UNVERIFIED_PREFIX = "unverified expectation (written by a model, never seen to hold): "
UNVERIFIED_ISSUE = ("This check was written by a model and has never been seen to hold, so its failure says nothing about "
                    "the app yet. Confirm it by hand, then fix or delete the step.")


def held_key(step: Step, url: str) -> str:
    """One assertion on one page: the action, its value (lower case, single spaces), its target and the page's path
    without the query. The same key holding once is what makes a later failure of it a regression."""
    value = step.value
    text = json.dumps(value, sort_keys=True, default=str) if isinstance(value, dict | list) else "" if value is None else str(value)
    target = step.target.describe() if step.target is not None else ""
    path = urlsplit(url).path or "/"
    raw = f"{step.action}|{' '.join(text.lower().split())}|{target}|{path}"
    return hashlib.sha1(raw.encode()).hexdigest()


def _remember_held(ctx: RunContext, step: Step, url: str, note: str) -> None:
    """A passing check proves its expectation, whoever wrote it, unless it passed only loosely or on the
    scenario's own typed text (those do not show the app does what the check says)."""
    if "another order or format" in note or note.startswith("weak evidence"):
        ctx.log(f"{step.action} passed without holding as written ({note[:60]}): not counted as a held expectation")
        return
    ctx.held.add(held_key(step, url))


def _judge_model_check(ctx: RunContext, step: Step, exc: BaseException, error: str, url: str,
                       number: int) -> tuple[BaseException, str, str]:
    """A failed check a model wrote is the app's only when the same check held before; else it is a guess nobody
    verified. Returns the exception to take the cause from, the error text, and "regression", "unverified" or ""
    (not a model's check, or a failure with a cause of its own: a missing tool, the environment, a crash)."""
    if ctx.scenario_source != "ai" or step.action not in ASSERTIONS:
        return exc, error, ""
    if failure_cause(exc, step, error) != "app" or _crash_or_server_error(error):
        return exc, error, ""
    key = held_key(step, url)
    where = "earlier in this run" if key in ctx.held else "in an earlier run" if key in ctx.held_before else ""
    if where:
        note = f" (this expectation held before: {where})"
        mark = BEFORE_MARK.search(error)
        error = error[:mark.start()] + note + error[mark.start():] if mark else error + note
        ctx.log(f"step {number} {step.action} failed, but the same check held {where}: a regression, the app's")
        return exc, error, "regression"
    ctx.log(f"step {number} {step.action} is a model's unverified expectation: it failed and was never seen to hold "
            "in this or an earlier run; listed as unverified, not as an app defect")
    error = UNVERIFIED_PREFIX + error
    return UnverifiedExpectation(error), error, "unverified"


def _load_held(ctx: RunContext) -> None:
    """The expectations earlier runs of the project saw hold (read from the stored project, not the run's copy)."""
    project = ctx.db.get("projects", ctx.project["id"]) or {}
    stored = (project.get("analysis") or {}).get("held_expectations") or {}
    ctx.held_before = set(stored) if isinstance(stored, dict) else set()
    ctx.log(f"{len(ctx.held_before)} expectation(s) held in earlier runs of this project")


def _save_held(ctx: RunContext) -> None:
    """Merge what held in this run into the project's record (the most recent HELD_KEEP are kept)."""
    if not ctx.held:
        ctx.log("no expectation held in this run: the project's record of held expectations is unchanged")
        return
    project = ctx.db.get("projects", ctx.project["id"])
    if not project:
        return
    analysis = project.get("analysis") or {}
    stored = analysis.get("held_expectations")
    stored = dict(stored) if isinstance(stored, dict) else {}
    now = time.time()
    stored.update({key: now for key in ctx.held})
    kept = dict(sorted(stored.items(), key=lambda item: item[1], reverse=True)[:HELD_KEEP])
    analysis["held_expectations"] = kept
    ctx.db.update("projects", project["id"], {"analysis": analysis})
    ctx.log(f"{len(ctx.held)} expectation(s) held in this run; {len(kept)} stored for the project")


async def _element_box(page: Page, step: Step, ctx: RunContext) -> dict[str, Any] | None:
    """The box and styles of the element a failed step names, when it is on the page at all."""
    target = step.target
    if target is None or page.is_closed():
        return None
    try:
        for locator in build_locators(page, target, testid_attribute(ctx)):
            if await locator.count():
                return await locator.first.evaluate("e => window.__leanqa && window.__leanqa.box(e)", timeout=1000)
    except Exception:
        return None
    return None


async def _text_box(page: Page, text: str) -> dict[str, Any] | None:
    """The box and styles of where a text stands (the first place it is shown, else the first place it is), and
    what hides it: attached to a failed text check."""
    try:
        return await page.evaluate(js.TEXT_BOX, text)
    except Exception:
        return None


async def _browser_sees(page: Page, text: str) -> bool:
    """Does the browser itself (Playwright's text lookup, which enters open shadow roots) show the text? Used after
    LeanQA's own lookup failed, to tell its own miss from the app's. A text area, a text input or a composer box
    that holds the words is not page content, so a match inside one does not count (round 24)."""
    try:
        matches = page.get_by_text(text)
        for i in range(min(await matches.count(), 20)):
            item = matches.nth(i)
            if await item.is_visible() and not await item.evaluate(js.IS_FIELD):
                return True
    except Exception:
        return False
    return False


async def _only_in_field(page: Page, ctx: RunContext, text: str, step: str) -> bool:
    """True when the words are on the page only inside a text area, a text input or a composer box (a draft, not
    shown content); logged, so a check that failed for it says why."""
    try:
        found = bool(await page.evaluate(js.TEXT_IN_FIELD, text))
    except Exception:
        return False
    if found:
        ctx.log(f"{step}: “{text[:60]}” is only inside a form field (text area, text input or composer box), "
                "which is not shown page content: it does not count; expect_value reads a control's content")
    return found


async def _missed(page: Page, text: str) -> bool:
    """LeanQA's lookup does not find the text at all, yet the browser shows it: LeanQA's miss. (Text LeanQA finds
    but calls hidden, such as cut off by a panel, stays the app's: the browser counts clipped text as visible.)"""
    return await _text_state(page, text) == "absent" and await _browser_sees(page, text)


def _typed_holding(ctx: RunContext, text: str) -> list[str]:
    """The values this scenario typed that contain ``text``: a check for it may be matched by the echo alone."""
    needle = " ".join(text.lower().split())
    return [t for t in ctx.typed if needle and needle in " ".join(t.lower().split())]


async def _beyond_typed(page: Page, ctx: RunContext, text: str) -> str:
    """"app" when the text is shown somewhere other than the scenario's own echoed input, "echo" when only there,
    "none" when not shown. Without a typed value that holds it, any shown place counts ("app")."""
    typed = _typed_holding(ctx, text)
    if not typed:
        return "app"
    try:
        return str(await page.evaluate(js.TEXT_BEYOND_TYPED, [text, typed]))
    except Exception:
        return "app"


def _echo_note(ctx: RunContext, page: Page, text: str, step: str) -> str:
    """A text check passed only on what the scenario itself typed: said in the note and as a notice."""
    note = (f"weak evidence: the only “{text[:60]}” on the page is the text this scenario typed ({step}), echoed "
            "back; nothing the app wrote contains it. Check for a text only the app writes, or use "
            "{text: ..., within: TARGET, last: 1} on the app's replies")
    ctx.log(f"{step}: “{text[:60]}” matched only the scenario's own typed text", "warning")
    ctx.notice("matched-own-input", "A text check passed only on the scenario's own typed message",
               f"In “{ctx.scenario}”, {note}.", url=page.url)
    return note


async def _loose_text(page: Page, text: str) -> str:
    """The shown text that holds every word and number of ``text`` in another order or format (js.TEXT_LOOSE);
    "" when none."""
    try:
        return str(await page.evaluate(js.TEXT_LOOSE, text) or "")
    except Exception:
        return ""


async def _text_state(page: Page, text: str) -> str:
    """Where a text stands on the page: "shown", "hidden" (in the page, but not drawn where a person can read
    it) or "absent"."""
    try:
        return str(await page.evaluate(js.TEXT_SHOWN, text))
    except Exception:
        return "absent"


def _no_region(target: Any) -> str:
    return (f"the `within` region {_scope_name(target)} is not on the page, so there is nothing to look in "
            "(check the selector, or open the part of the page it is in first)")


def _scope_name(target: Any) -> str:
    plain = target.model_copy(update={"last": None})
    if target.last:
        return f"the last {target.last if target.last > 1 else ''} {plain.describe()}".replace("  ", " ")
    return plain.describe()


async def _scope_shows(page: Page, target: Any, ctx: RunContext) -> str:
    if target is None:
        return ""
    shown = " ".join((await _scoped_text(page, target, ctx) or "").split())
    return f". It shows «{_ends(shown, 60, 240)}»" if shown else ". It shows no text"


def _matches(actual: str, expected: str) -> bool:
    if expected.startswith("re:"):
        return re.search(expected[3:], actual) is not None
    return expected.lower() in actual.lower()


def _moved_from(ctx: RunContext, url: str, expected: str) -> str:
    """The address the app moved away from that ``expected`` names, when ``url`` is where it went: asked by the
    scenario's goto (``ctx.moved``, or the goto right before this check) or redirected by the server
    (``ctx.redirects``). "" when no redirect explains the mismatch."""
    here = urlsplit(url)
    here_path = here.path.rstrip("/") or "/"

    def names(asked: str) -> bool:
        path = urlsplit(asked).path.rstrip("/") or "/"
        if expected.startswith("re:"):  # an address the pattern describes (the pattern is the caller's own words)
            return path != here_path and _matches(path, expected)
        wanted = urlsplit(expected).path.rstrip("/") if expected.startswith(("/", "http")) else ""
        return bool(wanted) and wanted == path.rstrip("/") and path != here_path

    candidates: list[str] = []
    if ctx.last_goto and ctx.goto_landed == url and ctx.same_origin(url) and ctx.same_origin(ctx.last_goto):
        candidates.append(ctx.last_goto)  # the goto right before: the page is where it left it
    if ctx.moved.get(here_path):
        candidates.append(ctx.moved[here_path])
    candidates += sorted(ctx.redirects.get(url_key(url), ()))
    return next((urlsplit(c).path.rstrip("/") or "/" for c in candidates if names(c)), "")


def _flow_urls(ctx: RunContext, page: Page, value: Any) -> list[str]:
    """The pages a flow check (offline, unused_code) runs on: the paths the step lists, else the open page."""
    if isinstance(value, list) and value:
        return [ctx.resolve(str(path)) for path in value]
    return [page.url if page.url.startswith("http") and ctx.same_origin(page.url) else ctx.resolve("/")]


async def _execute(page: Page, step: Step, ctx: RunContext, monitor: PageMonitor,
                   record: dict[str, Any] | None = None) -> str:
    """Perform one step. Returns a short note (for example how an element was healed). ``record`` is the step's
    record in the result, for steps that keep more than a note (a command's exit code and output)."""
    action, value, timeout = step.action, step.value, ctx.settings.step_timeout_ms
    note = ""
    before = page.url

    if action in NEEDS_PAGE and not page.url.startswith("http"):
        await page.goto(ctx.resolve("/"), wait_until="domcontentloaded")
        await settle(page)

    ctx.expected_error = False
    if action not in ("request", "stripe_test_pay", "command"):  # those expand their own values, field by field
        value = steps.expand(ctx, value)  # saved ${name} values, then secrets (MissingSecret says where to set it)
    target = step.target
    if target is not None and "${" in target.key():
        target = target.model_copy(update={k: steps.expand(ctx, v) for k, v in target.model_dump().items()
                                           if isinstance(v, str)})

    locator = None
    scoped = action in SCOPED_TEXT  # there the target is the `within` region, read by the check itself
    if target is not None and action not in ("expect_hidden", "expect_count") and not scoped:
        ctx.pick_note = ""
        found = await resolve(page, target, ctx, want_visible=action != "upload", heal=action not in ASSERTIONS,
                              acting=action in ("click", "dblclick", "hover"), kind=KINDS.get(action, ""))
        locator = found.locator
        if ctx.pick_note:
            note = ctx.pick_note
        if found.frame:
            note = f"found in the frame {found.frame[:80]}"
        if found.healed:
            note = f"healed ({found.healed})"
            await ctx.add_issue(
                "locator", "low", f"Test target changed: {step.target.describe()[:120]}",
                f"The element described in the scenario was not found as written, so it was matched by similarity "
                f"({found.healed}). The test continued; update the scenario if the change is permanent.",
                page=page, details={"target": step.target.model_dump(exclude_none=True), "healed": found.healed},
                fingerprint=f"locator|{step.target.key()}",
            )

    match action:
        case "goto":
            options = value if isinstance(value, dict) else {"path": value}
            wanted = ctx.resolve(str(options.get("path") or options.get("url") or "/"))
            expected = statuses(options["expect_status"]) if "expect_status" in options else None
            ctx.page_actions = []
            ctx.last_goto = wanted
            ctx.signin_redirect = ""
            if expected is not None:
                ctx.expected_status[url_key(wanted)] = set(expected)
                # The status is what is tested: open the address itself, so the answer is the document's own.
                response = await page.goto(wanted, wait_until="domcontentloaded")
                ctx.nav_kind[url_key(page.url)] = "address"
            else:
                response = await _open_with_retry(page, ctx, wanted)
            status = response.status if response is not None else None
            ctx.last_status = status
            if expected is not None:
                if status is None:
                    raise StepFailed("the page changed without loading a document, so its HTTP status is unknown")
                if status not in expected:
                    raise StepFailed(f"expected HTTP {' or '.join(map(str, expected))} but the page answered with "
                                     f"HTTP {status}" + (f" (it ended on {page.url})" if page.url != wanted else ""))
                note = f"answered HTTP {status}, as expected"
                if status >= 400:
                    ctx.expected_error = True
                    return note  # an error page the scenario asked for: no sign-in, no audit, no crash check
            elif status is not None and status >= 400:
                await settle(page)
                excerpt = ""
                if status >= 500:
                    try:
                        excerpt = _body_excerpt(await response.text())  # type: ignore[union-attr]
                    except Exception:
                        pass
                raise StepFailed(f"the page answered with HTTP {status}"
                                 + (f": {excerpt.splitlines()[0][:200]}" if excerpt else "")
                                 + (". If that is the expected answer, write goto: {path: ..., expect_status: "
                                    f"{status}}}" if status < 500 else ""))
            note = await _signin_on_the_way(page, ctx, monitor, wanted) or note
            await route_settled(page, ROUTE_SETTLE_MS)  # an SPA router that moves the address right after loading
            asked_path = urlsplit(wanted).path.rstrip("/") or "/"
            landed_path = urlsplit(page.url).path.rstrip("/") or "/"
            if ctx.same_origin(page.url) and ctx.same_origin(wanted) and landed_path != asked_path:
                ctx.moved[landed_path] = ctx.moved.get(asked_path, asked_path)
                where = landed_path + (f"?{urlsplit(page.url).query}" if urlsplit(page.url).query else "")
                ctx.log(f"goto {asked_path}: the app moved to {where}")
                note = "; ".join(filter(None, [note, f"the app moved to {where}"]))
            ctx.goto_landed = page.url  # an expect_url right after this goto asks whether the app moved it
            moved = _signin_page_left(ctx, wanted, page.url)
            if moved:
                ctx.signin_redirect = moved
                note = f"already signed in: {moved}"
                ctx.log(f"the scenario opened the sign-in page with a session alive: {moved}")
            if ctx.same_origin(page.url):
                await overlays.handle(page, ctx, mode="step")
            if ctx.page_actions:
                note = "; ".join([note, *ctx.page_actions] if note else ctx.page_actions)
        case "expect_status":
            expected = statuses(value)
            if ctx.last_status is None:
                raise StepFailed("no address has been opened in this scenario yet, so there is no status to check")
            if ctx.last_status not in expected:
                raise StepFailed(f"expected HTTP {' or '.join(map(str, expected))} but the last answer was HTTP "
                                 f"{ctx.last_status}")
            note = f"HTTP {ctx.last_status}, as expected"
        case "request":
            try:
                note = await steps.request_step(page, ctx, value)
            except (steps.RequestNotSent, steps.RequestThrottled) as exc:
                ctx.log(f"request step: {str(exc)[:160]}: an environment problem, not the app's answer")
                raise EnvironmentProblem(str(exc)) from None
            except steps.StepError as exc:
                raise StepFailed(str(exc)) from None
        case "stripe_test_pay":
            try:
                note = await steps.stripe_test_pay(page, ctx, value or {})
            except steps.StepError as exc:
                raise StepFailed(str(exc)) from None
        case "click":
            if ctx.scenario_source == "ai" and not sidefx.approved(ctx):
                # A model's guess at a step is not the caller's intent: a button whose label says it changes data
                # is not pressed without approval. A scenario the caller wrote is never held back.
                _hold_back_write_click(ctx, await _label_text(locator))
            watch = await _watch_click(page, locator, monitor)
            flicker = await _flicker_start(page, ctx)
            nav = _NavWatch(page)
            try:
                # The click does not wait for the navigation it starts (a sign-in POST can take longer than the
                # step timeout): that wait is the navigation timeout's, below.
                await _blocked_says_by_what(page, locator, lambda: _unblocked(
                    page, ctx, lambda: human.click(page, locator, ctx, timeout=timeout,  # type: ignore[arg-type]
                                                   no_wait_after=True)))
            except Exception as exc:
                if not nav.started and page.url == nav.url:
                    nav.stop()
                    raise
                ctx.log(f"click: “{str(exc).splitlines()[0][:120]}” after the page had started to navigate: the "
                        "click worked", "warning")
            note = "; ".join(filter(None, [note, await nav.finish(ctx)]))
            if await _click_did_nothing(page, ctx, monitor, watch):
                ctx.idle_click = ctx.current_step or "the click before"
                note = "; ".join(filter(None, [note, "nothing happened after this click (no request, no navigation, "
                                                     "no change on the page)"]))
            else:
                ctx.idle_click = ""
            if flicker:
                note = "; ".join(filter(None, [note, await _flicker_stop(page, ctx, watch, step)]))
        case "dblclick":
            await _blocked_says_by_what(page, locator, lambda: human.dblclick(
                page, locator, ctx, timeout=timeout))  # type: ignore[arg-type]
        case "hover":
            await _blocked_says_by_what(page, locator, lambda: human.hover(
                page, locator, ctx, timeout=timeout))  # type: ignore[arg-type]
        case "fill":
            note = await _fill_step(page, ctx, locator, step, "" if value is None else str(value), timeout) or note
            if value not in (None, "") and not SECRET_FIELD.search(step.target.describe()):  # type: ignore[union-attr]
                ctx.typed.append(str(value)[:300])
            try:
                # The target may be the field's label or a box around it (text: Password): read the type of the
                # field that was filled, which has the focus after the fill.
                kind = await locator.evaluate(  # type: ignore[union-attr]
                    "el => [el, el.control, el.querySelector && el.querySelector('input'), document.activeElement]"
                    ".some(f => f && (f.type || '').toLowerCase() === 'password')")
                if kind:
                    ctx.password_filled = True  # the scenario is signing in by itself: see _signed_in_by_scenario
                    ctx.password_page = page.url
                    ctx.log(f"“{ctx.scenario}” typed into a password field: watching whether it signs in")
            except Exception:
                pass
        case "select":
            try:
                await locator.select_option(label=str(value), timeout=timeout)  # type: ignore[union-attr]
            except Exception:
                await locator.select_option(value=str(value), timeout=timeout)  # type: ignore[union-attr]
        case "check":
            await _blocked_says_by_what(page, locator, lambda: locator.check(timeout=timeout))  # type: ignore[union-attr]
        case "uncheck":
            await locator.uncheck(timeout=timeout)  # type: ignore[union-attr]
        case "upload":
            path = Path(str(value))
            if not path.is_absolute():
                path = Path(ctx.project.get("path") or ".") / path
            await locator.set_input_files(str(path), timeout=timeout)  # type: ignore[union-attr]
        case "press":
            await page.keyboard.press(str(value))
        case "wait":
            from ..scenarios.model import MAX_WAIT_MS, _millis

            try:
                ms = 500 if value is None else _millis("wait", value, MAX_WAIT_MS)  # ${name} is checked once filled
            except ValueError as exc:
                raise StepFailed(str(exc)) from None
            end = time.monotonic() + ms / 1000
            while (left := end - time.monotonic()) > 0:  # in slices, so a pause or cancel is not held up
                await page.wait_for_timeout(min(left, 1.0) * 1000)
                await ctx.checkpoint()
        case "wait_until":
            note = await _wait_until_step(page, ctx, value, timeout)
        case "command":
            try:
                note, done = await steps.command_step(ctx, value, str(value.get("run") or ""))
            except steps.StepError as exc:
                if record is not None and getattr(exc, "record", None):
                    record["command"] = exc.record  # type: ignore[attr-defined]
                raise StepFailed(str(exc)) from None
            if record is not None:
                record["command"] = done
        case "wait_for":
            pass  # resolving the target above already waited for it
        case "back":
            await page.go_back(wait_until="domcontentloaded")
        case "forward":
            await page.go_forward(wait_until="domcontentloaded")
        case "reload":
            await page.reload(wait_until="domcontentloaded")
        case "reload_keeps":
            note = await _reload_keeps(page, ctx, value or {}, timeout)
        case "viewport":
            name = str(value)
            if name not in VIEWPORTS:
                raise StepFailed(f"unknown viewport {name!r}; use one of {', '.join(VIEWPORTS)}")
            await page.set_viewport_size(VIEWPORTS[name])  # type: ignore[arg-type]
            ctx.viewport = name
            await page.wait_for_timeout(300)
            await _auto_audit(page, ctx)
        case "screenshot":
            shot = await ctx.screenshot(page, str(value or "screenshot"))
            ctx.event({"type": "artifact", "kind": "screenshot", "path": shot, "name": str(value or "screenshot")})
            if record is not None and shot:  # listed with its step in get_run_summary and the reports
                record["screenshot"] = shot
        case "inspect":
            from .inspector import inspect_page

            found = await inspect_page(page, ctx, value)
            ctx.event({"type": "artifact", "kind": "inspect", "path": found["file"], "name": found.get("name") or ""})
            if record is not None:  # where the tools find what this step saved
                record["inspect"] = found["file"]
                if found["files"].get("screenshot"):
                    record["screenshot"] = found["files"]["screenshot"]
        case "expect_text":
            text = str(value)
            echoed = {"seen": False}
            async def has_text() -> bool:
                if target is not None:
                    return text.lower() in (await _scoped_text(page, target, ctx) or "").lower()
                state = await _text_state(page, text)
                if state == "shown" and _typed_holding(ctx, text):
                    # the scenario typed it: only a place other than its own echoed message proves the app
                    where = await _beyond_typed(page, ctx, text)
                    echoed["seen"] = where == "echo"
                    return where == "app"
                if state != "absent":
                    return state == "shown"
                # not in the page's own text: inside a web component, which the text lookup reaches (a form field
                # holding the words does not count)
                return await _browser_sees(page, text)
            found = await _wait_until(has_text, timeout)
            # The same words in another order or format ("Chicken Kebab x40" vs "40 × Chicken Kebab"): enough for
            # a check a model guessed, only a hint for one the caller wrote (round 16).
            loose = "" if found or echoed["seen"] or target is not None else await _loose_text(page, text)
            by_model = ctx.scenario_source == "ai"
            if not found and echoed["seen"]:  # shown, but only in the scenario's own message: a weak pass
                note = _echo_note(ctx, page, text, "expect_text")
            elif not found and loose and by_model:
                ctx.log(f"expect_text “{text[:60]}” matched loosely: «{loose[:80]}»")
                note = (f"matched in another order or format: the page shows «{loose[:120]}» (expectation written "
                        "by a model)")
            elif not found:
                if target is not None and await _scoped_text(page, target, ctx) is None:
                    raise StepFailed(f"expected to see the text “{text}”, but {_no_region(target)}"
                                     + await _before(ctx, page))
                where = f"in {_scope_name(target)}" if target is not None else "on the page"
                box = await _text_box(page, text) if target is None else None
                if box:
                    ctx.failure_element = box
                if target is None and await _missed(page, text):
                    ctx.log(f"expect_text: “{text[:60]}” is visible to the browser but LeanQA's lookup did not find "
                            "it: reported as a LeanQA problem", "warning")
                    raise ToolMissed(f"expected to see the text “{text}”: the browser shows it, but LeanQA's own "
                                     "text lookup did not find it, a LeanQA problem, not the app's"
                                     + await _before(ctx, page))
                hidden = ""
                if target is None and await _text_state(page, text) == "hidden":
                    why = (box or {}).get("hidden_by") or ("faded out, cut off, off the page or for screen readers "
                                                           "only")
                    hidden = f" (the text is in the page, but hidden: {why}, so a person does not see it)"
                    ctx.log(f"“{text[:60]}” is in the page but hidden: {why}")
                similar = (f". The page shows «{loose[:120]}», the same words in another order or format"
                           if loose else "")
                field = ""
                if await _only_in_field(page, ctx, text, "expect_text"):
                    field = (". The words were found only inside a form field (a text area, text input or composer "
                             "box), which is not shown page content; use expect_value for what a control holds")
                message = (f"expected to see the text “{text}” but it is not {where} after waiting "
                           f"{timeout / 1000:g}s (settings={{\"step_timeout_ms\": ...}} waits longer){hidden}"
                           + similar + field + await _scope_shows(page, target, ctx) + await _before(ctx, page))
                # Whether a model's failed check is the app's or a guess is decided where the step's failure is
                # classed (_judge_model_check): the same for every check, hidden text included.
                raise StepFailed(message)
        case "expect_request" | "expect_response":
            from .checks.monitor import request_matches

            spec = dict(value)
            def seen() -> list[dict[str, Any]]:
                return [r for r in ctx.responses if request_matches({**spec, "status": None}, r["method"], r["url"],
                                                                    None)]
            async def answered() -> bool:
                return any(request_matches(spec, r["method"], r["url"], r["status"]) for r in seen())
            if not await _wait_until(answered, timeout):
                what = f"{spec.get('method') or 'a'} request to {spec['path']}" + (
                    f" answering {' or '.join(map(str, spec['status']))}" if spec.get("status") else "")
                got = seen()
                found = ("; it answered " + ", ".join(f"{r['method']} {r['path']} {r['status']}" for r in got[-3:])
                         if got else "; the page made no request to that path since the scenario started")
                if got:
                    await monitor.settle()
                    body = ctx.response_bodies.get((got[-1]["method"], got[-1]["url"]))
                    if body:
                        found += f". The last answer said: {body[:600]}"
                raise StepFailed(f"expected a {what}{found}")
            match = next(r for r in seen() if request_matches(spec, r["method"], r["url"], r["status"]))
            note = f"{match['method']} {match['path']} answered {match['status']}, as expected"
        case "expect_cookie":
            note = await _expect_cookie(page, ctx, value, timeout)
        case "expect_storage":
            note = await _expect_storage(page, ctx, value, timeout)
        case "expect_no_console_errors":
            note = await _expect_no_console_errors(page, ctx, monitor, value)
        case "expect_download":
            note = await _expect_download(page, ctx, value, timeout, record)
        case "mailbox":
            note = await _mailbox_step(ctx, value)
        case "expect_image_text":
            note = await _expect_image_text(page, ctx, value, timeout)
        case "expect_no_failures":
            from .checks.monitor import request_matches

            await monitor.settle()
            since = ctx.scenario_began if value.get("since", "scenario") == "scenario" else ctx.step_began

            def watched(url: str) -> bool:
                path = urlsplit(url).path or "/"
                return any(request_matches({"path": p}, "GET", url, None)
                           or (("*" not in p) and path.startswith(p.rstrip("/") + "/")) for p in value["paths"])
            bad = [f"{r['method']} {r['path']} answered {r['status']}" for r in ctx.responses
                   if r.get("t", since) >= since and r["status"] >= 400 and watched(r["url"])]
            bad += [f"{r['method']} {urlsplit(r['url']).path or '/'} got no answer ({r['reason']})"
                    for r in ctx.failed_requests if r["at"] >= since and watched(r["url"])]
            ctx.log(f"expect_no_failures {', '.join(value['paths'])}: {len(bad)} failed request(s) since the "
                    f"{value.get('since', 'scenario')} started")
            if bad:
                shown = "; ".join(dict.fromkeys(bad))
                raise StepFailed(f"{len(bad)} request(s) to {', '.join(value['paths'])} failed: {shown[:900]}")
            seen = sum(1 for r in ctx.responses if r.get("t", since) >= since and watched(r["url"]))
            note = (f"{seen} request(s) to these addresses, none failed" if seen
                    else "no request to these addresses was made, so none failed")
        case "expect_no_text":
            text = str(value)
            await page.wait_for_timeout(300)  # let the step before it start its change
            async def gone() -> bool:
                if target is not None:
                    shown = await _scoped_text(page, target, ctx)
                    return shown is not None and text.lower() not in shown.lower()
                return await _text_state(page, text) != "shown"  # text nobody can see is not "on the page"
            stable = int(step.stable_ms or 0)
            if await _wait_until(gone, max(timeout, stable + 500), stable):
                note = (f"gone, and stayed gone for {stable / 1000:g}s" if stable else "")
                note += await _passed_while_busy(page, ctx, f"expect_no_text “{text}”", stable)
                note = note.removeprefix("; ")
            else:
                if target is not None and await _scoped_text(page, target, ctx) is None:
                    raise StepFailed(f"cannot tell that the text “{text}” is gone: {_no_region(target)}"
                                     + await _before(ctx, page))
                where = f"in {_scope_name(target)}" if target is not None else "on the page"
                hint = "" if target is not None else (
                    ". It checks the whole page, earlier messages included: {text: ..., within: TARGET, last: 1} "
                    "checks only the newest")
                held = f" (or it did not stay gone for {stable / 1000:g}s)" if stable else ""
                raise StepFailed(f"the text “{text}” should not be {where}, but it is still there after waiting "
                                 f"{timeout / 1000:g}s{held} (settings={{\"step_timeout_ms\": ...}} waits longer){hint}"
                                 + await _scope_shows(page, target, ctx) + await _before(ctx, page))
        case "expect_url":
            expected = str(value)
            # A client-side redirect still in flight must finish before the address is judged (as goto waits).
            await route_settled(page, ROUTE_SETTLE_MS)
            async def url_ok() -> bool:
                return _matches(page.url, expected)
            if not await _wait_until(url_ok, timeout):
                asked = _moved_from(ctx, page.url, expected)
                if asked:
                    here = urlsplit(page.url).path or "/"
                    ctx.log(f"expect_url “{expected[:60]}”: the app redirects {asked} to {here}, so the scenario "
                            "expects an address the app replaces by design")
                    raise RedirectedExpectation(
                        f"expected the address to contain “{expected}” but the app redirects {asked} to {here} "
                        f"(it is {page.url})" + await _before(ctx, page))
                raise StepFailed(f"expected the address to contain “{expected}” but it is {page.url}"
                                 + await _before(ctx, page))
        case "expect_title":
            expected = str(value)
            async def title_ok() -> bool:
                return _matches(await page.title(), expected)
            if not await _wait_until(title_ok, timeout):
                raise StepFailed(f"expected the title to contain “{expected}” but it is “{await page.title()}”")
        case "expect_visible":
            pass  # resolve() succeeded, so it is visible
        case "expect_hidden":
            target = step.target
            async def gone() -> bool:
                try:
                    await resolve(page, target, ctx, timeout_ms=0, heal=False)  # type: ignore[arg-type]
                    return False
                except TargetNotFound:
                    return True
            stable = int(step.stable_ms or 0)
            if not await _wait_until(gone, max(timeout, stable + 500), stable):
                held = f" (or it did not stay hidden for {stable / 1000:g}s)" if stable else ""
                raise StepFailed(f"expected {target.describe()} to be hidden, but it is visible{held}"  # type: ignore[union-attr]
                                 + await _before(ctx, page))
            note = (f"hidden, and stayed hidden for {stable / 1000:g}s" if stable else "")
            note += await _passed_while_busy(page, ctx, f"expect_hidden {target.describe()}", stable)  # type: ignore[union-attr]
            note = note.removeprefix("; ")
        case "expect_value":
            actual = await locator.input_value(timeout=timeout)  # type: ignore[union-attr]
            if actual != str(value):
                raise StepFailed(f"expected the field to contain “{value}” but it contains “{actual}”")
        case "expect_count":
            from .locator import build_locators, testid_attribute
            try:
                wanted = int(value)
                if wanted < 0:
                    raise ValueError
            except (TypeError, ValueError):
                ctx.log(f"expect_count: the value {value!r} is not a count (a whole number of 0 or more); step failed")
                raise StepFailed(f"expect_count needs a value: the number of matching elements, a whole number of "
                                 f"0 or more (got {value!r}). Write expect_count: {{target: ..., value: 3}}") from None
            candidates = build_locators(page, step.target, testid_attribute(ctx))  # type: ignore[arg-type]
            async def count_ok() -> bool:
                return any([await c.count() == wanted for c in candidates])
            if not await _wait_until(count_ok, timeout):
                counts = [await c.count() for c in candidates]
                raise StepFailed(f"expected {wanted} matching elements but found {max(counts) if counts else 0}"
                                 + await _before(ctx, page))
        case "crawl":
            options = value if isinstance(value, dict) else {}
            # The page the scenario is on, exactly (with its query: /wp-admin/admin.php?page=x), and its session.
            here = page.url if page.url.startswith("http") and ctx.same_origin(page.url) else ""
            asked = _expand_start(ctx, options.get("start", []))
            if asked and not ctx.scenario_moved:
                # The tab is wherever the scenario before left it (a desktop pass that ended on the sign-in page):
                # a crawl that opens the scenario starts from the addresses it was given; that page comes after.
                start = asked + ([here] if here else [])
            else:
                start = [here or "/"] + asked
            max_pages = int(options.get("max_pages", 25))
            # One page: only that page's controls; the app's route list would add others to the queue.
            use_routes = options.get("use_routes", max_pages > 1 and not options.get("stay_under"))
            # Clicking through every control once is enough: by default on the desktop size only, so phone and
            # tablet runs of the same crawl do not repeat every click.
            click = options.get("interact", options.get("click"))
            if click is None:
                click = ctx.viewport == "desktop" and ctx.project_settings.get("explore_clicks") is not False
            clicked_before = ctx.actions.get("clicked", 0)
            stay = str(options.get("stay_under") or "")
            if stay == "here" and here:
                parts = urlsplit(here)
                stay = parts.path + (f"?{parts.query}" if parts.query else "")
            ctx.stay_under = stay
            try:
                visited = await crawl(
                    page, ctx, monitor, start=start, max_pages=max_pages,
                    max_depth=int(options.get("depth", 3)), audits=options.get("audits"),
                    guessed=_static_routes(ctx) if use_routes else [], click=bool(click),
                    reliable=_reliable_routes(ctx) if use_routes else {},
                )
            finally:
                ctx.stay_under = ""
            note = f"visited {len(visited)} pages"
            if ctx.actions.get("clicked", 0) > clicked_before:
                note += f", clicked {ctx.actions['clicked'] - clicked_before} controls"
            if not visited:
                where = ctx.resolve(start[0])
                landed = page.url
                if ctx.signed_in and auth.SIGNIN_PATH.search(urlsplit(landed).path):
                    raise StepFailed(session_ended(ctx, where))
                why = _start_left_out(ctx, where, stay)
                if why:
                    ctx.log(f"crawl: the start page {where} was left out: {why}")
                raise StepFailed(f"no page could be opened starting from {where} (the browser is on {landed})"
                                 + (f": the start page {why}" if why else ""))
        case "audit":
            names = [value] if isinstance(value, str) else (value or None)
            for marker in [m for m in ctx.audited if m[0] == url_key(page.url)]:
                ctx.audited.discard(marker)  # an explicit audit always runs
            await settle(page)
            await human.scroll_page(page, ctx)
            await audit_page(page, ctx, names)
        case "fuzz_forms":
            started_on = page.url  # the page the step began on: the steps after it expect to find it
            try:
                options = value if isinstance(value, dict) else {}
                scoped = [p for p in ctx.scope.get("paths") or [] if ":" not in p and "*" not in p]
                if not any(e.get("forms") is not None for e in ctx.sitemap.values()):
                    # Nothing has mapped the site in this run yet: find the forms first, without auditing.
                    # Without paths the map starts at the page the url named (round 18: from "/" it found only the
                    # sign-in page an app sends its front page to), then at the front page.
                    requested = str(ctx.options.get("start") or "")
                    await crawl(page, ctx, monitor, start=scoped or [*([requested] if requested else []), "/"],
                                guessed=[] if scoped else _static_routes(ctx),
                                max_pages=int(options.get("max_pages", 15)), max_depth=0 if scoped else 2, audits=[])
                urls = [e["url"] for e in ctx.sitemap.values() if e.get("forms") and ctx.in_scope(e["url"])] \
                    or ([page.url] if ctx.in_scope(page.url) else [])
                for entry in ctx.sitemap.values():
                    if entry.get("forms") == [] and ctx.in_scope(entry["url"]):
                        known = ctx.coverage.get(url_key(entry["url"]), {})
                        if "forms" in known:
                            continue  # a dialog form was found (tested, or left alone and why): that says more
                        clicked = "clicks" in known
                        reason = ("no form in the page as loaded, and none opened from its controls" if clicked else
                                  "no form in the page as loaded (forms behind a click are found when clicks run)")
                        ctx.log(f"forms on {entry['url']}: {reason}")
                        ctx.cover(entry["url"], "forms", "skipped", reason)
                if not urls:
                    raise StepSkipped("no form was found on the requested pages")
                if not await forms_allowed(ctx, asked_for=True):
                    # The refusal is said once per run (round 18): the first skipped step names it, later ones point back.
                    if ctx.say_once("fuzz-forms-declined", "permission to submit forms was denied: the form tests are "
                                    "skipped for the rest of this run"):
                        raise StepSkipped("permission to submit forms was denied")
                    raise StepSkipped("skipped: submitting forms was declined earlier in this run")
                tested = await fuzz_forms(page, ctx, monitor, urls, max_forms=int(options.get("max_forms", 8)))
                note = f"tested {tested} forms"
            finally:
                await back_to_start(page, ctx, started_on)
        case "keyboard_nav":
            await flows.keyboard_nav(page, ctx)
        case "not_found":
            await flows.not_found(page, ctx, monitor)
        case "slow_network":
            await flows.slow_network(page, ctx, page.url if ctx.same_origin(page.url) else ctx.resolve("/"))
        case "throttle":
            await flows.throttle(page, ctx, value)
        case "offline":
            await flows.offline(page, ctx, monitor, _flow_urls(ctx, page, value))
        case "unused_code":
            await weight.unused_code(page, ctx, _flow_urls(ctx, page, value))
        case "memory":
            await weight.memory(page, ctx, value if isinstance(value, dict) else {})
        case "nav_resilience":
            urls = [e["url"] for e in ctx.sitemap.values() if e.get("status", 200) < 400][:2]
            if len(urls) < 2:
                links = [link for link in await page.evaluate(js.LINKS) if ctx.same_origin(link)
                         and url_key(link) != url_key(page.url)]
                urls = [page.url, *links[:1]]
            if len(urls) < 2:
                raise StepSkipped("the site has only one page")
            await flows.nav_resilience(page, ctx, monitor, urls)
        case "ask_vision":
            note = await _ask_vision(page, ctx, value)
        case "ask_agent":
            note = await _ask_agent_step(page, ctx, value)
        case _:
            raise StepFailed(f"action {action!r} is not implemented")

    if action in NAVIGATING:
        await settle(page, quiet_ms=1500)
        if page.url != before or action in ("goto", "reload"):
            await _auto_audit(page, ctx)
    return note


PAGE_GIST_JS = """() => {
  const q = window.__leanqa;  // the first heading a person can see, not a hidden "Loading..." one
  const h = [...document.querySelectorAll('h1, h2')].find(e => !q || q.shown(e));
  // Text a person can read (not "Skip to content" for screen readers), and each open shadow root's on its own:
  // a widget's text is not in the page's.
  // The start and the end: in a chat or a log the newest lines are at the end, and they are what a failure is about.
  const ends = (t) => t.length <= 400 ? t : t.slice(0, 120) + ' \u2026 ' + t.slice(-600);
  const text = q && document.body ? q.shownText(document.body, 20000)
    : (document.body ? document.body.innerText : '').replace(/\\s+/g, ' ').trim();
  const roots = q ? q.roots() : [];
  const shadow = roots.map(r => ({host: q.name(r.host), text: ends(q.shownText(r, 20000))})).filter(r => r.text).slice(0, 3);
  return {title: (document.title || 'no title').slice(0, 80),
          heading: h ? h.innerText.trim().slice(0, 80) : '', text: ends(text), roots: roots.length, shadow};
}"""


# Where uploaded files are served from: when they all fail, the file storage is not linked or served, not each
# image broken (Laravel's public/storage link, WordPress uploads).
STORAGE_PATH = re.compile(r"^/(storage|uploads|media|wp-content/uploads)/", re.I)


async def _storage_hint(ctx: RunContext) -> None:
    """Broken images under one storage folder on every page, or several of them: one environment hint instead of a
    defect per image (a missing `php artisan storage:link` in a fresh worktree)."""
    by_folder: dict[str, list[dict[str, Any]]] = {}
    for issue in ctx.issues.values():
        details = issue.get("details") or {}
        resource = str(details.get("resource") or details.get("src") or "")
        match = STORAGE_PATH.match(urlsplit(resource).path) if resource else None
        if issue["kind"] == "image" and match and details.get("status") in (None, 403, 404) and ctx.same_origin(
                resource):
            by_folder.setdefault(match.group(1).lower(), []).append(issue)
    def path_of(url: str) -> str:
        return urlsplit(url).path.rstrip("/") or "/"

    pages = {path_of(e.get("url") or "") for e in ctx.sitemap.values() if e.get("url")} | ctx.opened
    for folder, issues in by_folder.items():
        assets = sorted({str(i["details"].get("resource") or i["details"].get("src")) for i in issues})
        seen = {path_of(p) for i in issues for p in [i["url"], *(i["details"].get("pages") or [])] if p}
        everywhere = len(pages) >= 2 and len(seen) >= len(pages)
        if len(assets) < 2 and not everywhere:
            continue
        statuses = sorted({i["details"]["status"] for i in issues if i["details"].get("status")})
        for issue in issues:
            ctx.issues.pop(issue["fingerprint"], None)
            ctx.db.delete("issues", issue["id"])
        ctx.log(f"{len(assets)} files under /{folder}/ failed ({', '.join(map(str, statuses)) or 'not loaded'}) on "
                f"{len(seen)} pages: one environment hint instead of {len(issues)} broken images")
        hint = "php artisan storage:link" if folder == "storage" else "the web server's alias for that folder"
        await ctx.add_issue(
            "environment", "low", f"Files under /{folder}/ are not served"
            + (f" ({', '.join(map(str, statuses))})" if statuses else "") + f": {folder} link missing?",
            f"{len(assets)} file(s) under /{folder}/ failed to load on {len(seen)} page(s). That is how a missing "
            f"storage link or upload folder looks (a fresh checkout or worktree without {hint}), not a broken image "
            "on each page. Fix the environment and run again.\n\nFiles: " + ", ".join(assets[:10]),
            url=ctx.resolve(f"/{folder}/"),
            details={"folder": folder, "assets": assets[:50], "statuses": statuses, "pages": sorted(seen)[:100],
                     "environment": True},
            fingerprint=f"environment|storage|{folder}",
        )


def _start_left_out(ctx: RunContext, url: str, stay: str) -> str:
    """Why a crawl did not open its start page ("" when no rule left it out), naming a redirect that took it there.
    ``stay`` is the crawl's stay_under."""
    from ..projectfile import url_matches
    from .safety import unsafe_url

    path = urlsplit(url).path.rstrip("/") or "/"
    source = ctx.moved.get(path)
    came = f" (the app redirected there from {source})" if source else ""
    if not ctx.same_origin(url):
        return f"is on another site{came}"
    if why := unsafe_url(url):
        return f"is not opened: {why}"
    if ctx.excluded(url):
        return "is excluded by routes.exclude"
    if not ctx.in_scope(url):
        return f"is outside the run's paths ({', '.join(ctx.scope.get('paths') or [])}){came}"
    if stay and not url_matches(stay, url):
        return f"is outside stay_under ({stay}){came}"
    return ""


async def _left_keys(ctx: RunContext, session: BrowserSession) -> list[str]:
    """localStorage keys at the start of a scenario that earlier scenarios left. The site's own origin is cleared
    after every scenario, so these are on other origins the run opened (a widget's host, the app's other address);
    the sign-in's keys are not counted."""
    base = "{0.scheme}://{0.netloc}".format(urlsplit(ctx.base_url)) if ctx.base_url else ""
    try:
        state: dict[str, Any] = await session.context.storage_state()  # type: ignore[assignment]
    except Exception:
        return []
    kept = {(item.get("origin"), i["name"]) for item in ((session.saved_state or {}).get("origins") or [])
            for i in item.get("localStorage", [])}
    names = [i["name"] if item.get("origin") == base else f"{i['name']} on {urlsplit(item['origin']).netloc}"
             for item in state.get("origins", []) if str(item.get("origin", "")).startswith("http")
             for i in item.get("localStorage", [])
             if (item.get("origin"), i["name"]) not in kept and not i["name"].startswith("__leanqa")]
    if names:
        ctx.log(f"“{ctx.scenario}” starts with {len(names)} stored key(s) from earlier scenarios: "
                + ", ".join(names[:5]))
    return names


def _left_keys_note(ctx: RunContext) -> str:
    """Said on a scenario's first failed check when earlier scenarios left keys in the site's storage."""
    names = ", ".join(ctx.start_keys[:5]) + (" …" if len(ctx.start_keys) > 5 else "")
    ctx.log(f"first check of “{ctx.scenario}” failed with {len(ctx.start_keys)} key(s) from earlier scenarios stored")
    return (f"\nNote: the page started with {len(ctx.start_keys)} stored key{'s' if len(ctx.start_keys) != 1 else ''} "
            f"from earlier in this run ({names}): the app may have resumed where an earlier scenario left off. "
            "fresh: true on this scenario starts it clean")


REGION_STATE_JS = """el => {
  const fields = [...(el.matches('input,select,textarea') ? [el] : []), ...el.querySelectorAll('input,select,textarea')];
  return {text: (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 400),
          values: fields.map(f => (f.type === 'checkbox' || f.type === 'radio') ? String(f.checked) : f.value)};
}"""


async def _region_states(page: Page, ctx: RunContext, targets: list[Target], timeout_ms: int) -> list[dict | None]:
    states: list[dict | None] = []
    for target in targets:
        try:
            found = await resolve(page, target, ctx, timeout_ms=timeout_ms, heal=False)
            states.append(await found.locator.evaluate(REGION_STATE_JS))
        except Exception:
            states.append(None)  # gone after the reload: that is a change too
    return states


async def _reload_keeps(page: Page, ctx: RunContext, value: dict[str, Any], timeout: int) -> str:
    """Read each region, reload the page, read them again: a region that went back to its defaults (an empty
    list, "Nothing yet", a reset field) lost state the user gave. Opt-in, for apps that keep input in memory."""
    targets = [Target.parse(t) for t in value.get("targets") or []]
    wait = int(value.get("timeout_ms") or timeout)
    before = await _region_states(page, ctx, targets, wait)
    missing = [t.describe() for t, b in zip(targets, before, strict=True) if b is None]
    if missing:
        raise StepFailed(f"reload_keeps: {', '.join(missing)} not found before the reload")
    await page.reload(wait_until="domcontentloaded")
    await settle(page)
    after = await _region_states(page, ctx, targets, wait)
    changed: list[str] = []
    for target, old, new in zip(targets, before, after, strict=True):
        if new == old:
            continue
        name = target.describe()
        if new is None:
            what = "is gone"
        elif new["values"] != old["values"]:  # type: ignore[index]
            what = f"field values {old['values'][:3]} became {new['values'][:3]}"  # type: ignore[index]
        else:
            what = f"“{old['text'][:80]}” became “{new['text'][:80]}”"  # type: ignore[index]
        changed.append(f"{name}: {what}")
        await ctx.add_issue(
            "state", "high", f"{name} lost its state on a reload",
            f"After a reload of {page.url}, {name} {what}. What the user entered or chose is kept only in memory: "
            "a reload, a shared link or a back navigation resets it. Keep it in the address, storage or the server.",
            url=page.url, fingerprint=f"state|{ctx.scenario}|{name}")
    ctx.log(f"reload_keeps on {page.url}: " + ("; ".join(changed) if changed else f"{len(targets)} region(s) kept"))
    if changed:
        raise StepFailed("changed after a reload: " + "; ".join(changed))
    return f"{len(targets)} region(s) kept their state after a reload"


# --- cookies, storage, console errors, downloads and a test mailbox (round 22) ---------------------------------------
# A value that may be a session or a secret is never quoted in a failure: it is shown by its length only.
SENSITIVE_NAME = re.compile(r"sess|token|auth|jwt|\bsid\b|secret|pass|key|csrf|xsrf|otp|login|cred", re.I)
SHOWN_VALUE_CHARS = 60  # a stored value is quoted up to this many characters
NAMES_SHOWN = 15  # cookie names / storage keys listed in a failure
CONSOLE_ERRORS_SHOWN = 5  # console errors quoted in a failure, then "and N more"
MAILBOX_DEFAULT_URL = "http://127.0.0.1:8025"
MAILBOX_DEFAULT_MS = 10_000  # a message sent a moment ago may take a few seconds to reach the test mailbox
MAILBOX_POLL_S = 0.5
MAILBOX_LIST_LIMIT = 50  # newest messages read from the mailbox
CODE_PATTERN = r"\b\d{4,8}\b"  # a one-time code: 4 to 8 digits
LINK_PATTERN = re.compile(r"https?://[^\s<>\"'()\[\]]+")
HREF_PATTERN = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)


def _shown_value(name: str, value: str, hidden: bool = False) -> str:
    """A value for a failure message: quoted, unless its name or flags say it may be a secret."""
    if hidden or SENSITIVE_NAME.search(name):
        return f"({len(value)} characters, not shown)"
    return f"“{value[:SHOWN_VALUE_CHARS]}{'…' if len(value) > SHOWN_VALUE_CHARS else ''}”"


def _names_listed(names: list[str], what: str) -> str:
    unique = list(dict.fromkeys(names))
    if not unique:
        return f"no {what}"
    more = f" and {len(unique) - NAMES_SHOWN} more" if len(unique) > NAMES_SHOWN else ""
    return f"{len(unique)} {what}{'' if len(unique) == 1 else 's'}: {', '.join(unique[:NAMES_SHOWN])}{more}"


def _domain_matches(wanted: str, actual: str) -> bool:
    """A cookie domain is the wanted one (a leading dot does not matter), or covers it (.example.com for app.example.com)."""
    want, have = wanted.lower().lstrip("."), actual.lower().lstrip(".")
    return want == have or want.endswith("." + have)


def _cookie_traits(cookie: dict[str, Any]) -> str:
    traits = [cookie.get("domain", ""), "secure" if cookie.get("secure") else "not secure",
              "HttpOnly" if cookie.get("httpOnly") else "not HttpOnly", f"SameSite={cookie.get('sameSite', 'None')}"]
    return ", ".join(t for t in traits if t)


def _cookie_problems(spec: dict[str, Any], cookie: dict[str, Any]) -> list[str]:
    """What differs between the cookie and what the step expects (empty: it matches)."""
    problems: list[str] = []
    name, value = spec["name"], str(cookie.get("value", ""))
    hidden = bool(cookie.get("httpOnly"))
    if "value" in spec and value != spec["value"]:
        problems.append(f"its value is {_shown_value(name, value, hidden)}, expected "
                        f"{_shown_value(name, spec['value'], hidden)}")
    if "contains" in spec and spec["contains"] not in value:
        problems.append(f"its value {_shown_value(name, value, hidden)} does not contain "
                        f"{_shown_value(name, spec['contains'], hidden)}")
    for key, field, label in (("secure", "secure", "Secure"), ("http_only", "httpOnly", "HttpOnly")):
        if key in spec and bool(cookie.get(field)) != spec[key]:
            problems.append(f"it {'is' if cookie.get(field) else 'is not'} {label}, expected "
                            f"{'' if spec[key] else 'not '}{label}")
    if "same_site" in spec and str(cookie.get("sameSite", "None")).lower() != spec["same_site"].lower():
        problems.append(f"SameSite is {cookie.get('sameSite', 'None')}, expected {spec['same_site']}")
    return problems


async def _expect_cookie(page: Page, ctx: RunContext, spec: dict[str, Any], timeout: int) -> str:
    """The browser holds a cookie with these attributes (or, with absent: true, none of that name)."""
    name, domain = spec["name"], spec.get("domain", "")
    seen: dict[str, Any] = {"all": [], "named": [], "problems": {}}

    async def holds() -> bool:
        cookies = await page.context.cookies()
        named = [c for c in cookies if c.get("name") == name]
        scoped = [c for c in named if not domain or _domain_matches(domain, c.get("domain", ""))]
        seen.update(all=[c.get("name", "") for c in cookies], named=named, scoped=scoped)
        if spec.get("absent"):
            return not scoped
        results = [(_cookie_problems(spec, c), c) for c in scoped]
        seen["problems"] = {id(c): p for p, c in results}
        return any(not p for p, _ in results)

    where = f" for {domain}" if domain else ""
    if await _wait_until(holds, timeout):
        ctx.log(f"expect_cookie {name}{where}: " + ("not set, as expected" if spec.get("absent") else "set as expected"))
        if spec.get("absent"):
            return f"cookie “{name}” is not set{where}, as expected"
        cookie = next(c for c in seen["scoped"] if not _cookie_problems(spec, c))
        return f"cookie “{name}” is set ({_cookie_traits(cookie)}), as expected"
    scoped = seen.get("scoped", [])
    if spec.get("absent"):
        message = (f"expected no cookie named “{name}”{where} but it is set: "
                   + "; ".join(_cookie_traits(c) for c in scoped))
    elif not scoped:
        elsewhere = [c for c in seen.get("named", []) if c not in scoped]
        message = (f"expected a cookie named “{name}”{where} but none is set"
                   + (f" (one named so is set for {', '.join(c.get('domain', '') for c in elsewhere)})"
                      if elsewhere else "")
                   + f"; the browser holds {_names_listed(seen.get('all', []), 'cookie')}")
    else:
        found = "; ".join(f"{_cookie_traits(c)}: " + "; ".join(seen["problems"].get(id(c), []) or ["it matches"])
                          for c in scoped)
        message = f"cookie “{name}”{where} is set but not as expected: {found}"
    ctx.log(f"expect_cookie {name}{where}: {message[:200]}")
    raise StepFailed(message)


STORAGE_JS = """([kind, key]) => {
  try {
    const store = kind === 'session' ? window.sessionStorage : window.localStorage;
    const keys = [];
    for (let i = 0; i < store.length && i < 200; i++) keys.push(store.key(i));
    const value = store.getItem(key);
    return {ok: true, has: value !== null, value: value, keys: keys};
  } catch (e) { return {ok: false, error: String(e)}; }
}"""


def _storage_mismatch(spec: dict[str, Any], raw: str) -> str:
    """Why the stored text is not what the step expects ("" when it is). An expected object, list, number or
    true/false is compared with the stored text read as JSON, when it parses (objects by the keys given)."""
    key = spec["key"]
    if "value" in spec:
        expected = spec["value"]
        try:
            parsed: Any = json.loads(raw)
            readable = True
        except ValueError:
            parsed, readable = None, False
        if isinstance(expected, dict | list):
            if not readable:
                return f"it holds {_shown_value(key, raw)}, which is not JSON, expected {_show_json(expected)}"
            problem = steps.json_mismatch(expected, parsed)
            return f"the stored JSON differs: {problem}" if problem else ""
        wanted = json.dumps(expected) if isinstance(expected, bool) else str(expected)
        if raw == wanted or (readable and not steps.json_mismatch(expected, parsed)):
            pass
        elif isinstance(expected, str) and readable and _json_or_none(expected) == parsed and parsed is not None:
            pass  # the same JSON written with other spacing
        else:
            return f"it holds {_shown_value(key, raw)}, expected {_shown_value(key, wanted)}"
    if "contains" in spec and spec["contains"] not in raw:
        return f"it holds {_shown_value(key, raw)}, which does not contain {_shown_value(key, spec['contains'])}"
    return ""


def _json_or_none(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _show_json(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 80 else text[:79] + "…"


async def _expect_storage(page: Page, ctx: RunContext, spec: dict[str, Any], timeout: int) -> str:
    """A localStorage / sessionStorage key holds the value (or, with absent: true, is not there)."""
    key, kind = spec["key"], spec.get("kind", "local")
    store = "sessionStorage" if kind == "session" else "localStorage"
    seen: dict[str, Any] = {}

    async def holds() -> bool:
        try:
            state = await page.evaluate(STORAGE_JS, [kind, key])
        except Exception as exc:
            seen.clear()
            seen["error"] = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            raise
        seen.clear()
        seen.update(state)
        if not state.get("ok"):
            return False
        if spec.get("absent"):
            return not state["has"]
        if not state["has"]:
            return False
        seen["problem"] = _storage_mismatch(spec, str(state["value"]))
        return not seen["problem"]

    if await _wait_until(holds, timeout):
        ctx.log(f"expect_storage {store}.{key}: " + ("not there, as expected" if spec.get("absent") else "as expected"))
        return f"{store} “{key}” " + ("is not there" if spec.get("absent") else "holds what was expected") + ", as expected"
    if not seen.get("ok"):
        message = f"cannot read {store} on {page.url}: {str(seen.get('error', 'the page denied it'))[:160]}"
    elif spec.get("absent"):
        message = (f"expected no key “{key}” in {store} but it holds "
                   f"{_shown_value(key, str(seen.get('value', '')))}")
    elif not seen.get("has"):
        message = (f"expected {store} to hold the key “{key}” but it is not there; {store} holds "
                   f"{_names_listed(seen.get('keys', []), 'key')}")
    else:
        message = f"{store} “{key}”: {seen['problem']}"
    ctx.log(f"expect_storage {store}.{key}: {message[:200]}")
    raise StepFailed(message)


class ConsoleWatch:
    """The console errors and uncaught exceptions of one page since its last document load or the last time a
    step read them. The monitor turns the same messages into issues; this keeps them for expect_no_console_errors
    to name. Messages logged while the monitor is muted (LeanQA's own probes) and requests the network guard
    blocked are left out."""

    def __init__(self, page: Page, monitor: PageMonitor):
        self.page, self.monitor = page, monitor
        self.entries: list[dict[str, str]] = []
        self.opened = time.time()
        page.on("console", self._console)
        page.on("pageerror", self._page_error)
        page.on("request", self._request)

    def detach(self) -> None:
        for event, handler in (("console", self._console), ("pageerror", self._page_error),
                               ("request", self._request)):
            try:
                self.page.remove_listener(event, handler)
            except Exception:
                pass

    def _console(self, message: Any) -> None:
        if self.monitor.muted or message.type != "error":
            return
        text = (message.text or "").strip()
        if not text or "ERR_BLOCKED_BY_CLIENT" in text:  # LeanQA's network guard, not the app
            return
        where = message.location or {}
        line = where.get("lineNumber")
        source = f"{where['url']}:{line + 1 if isinstance(line, int) else ''}" if where.get("url") else ""
        self.entries.append({"kind": "console error", "text": text, "where": source})

    def _page_error(self, error: Any) -> None:
        if self.monitor.muted:
            return
        text = (str(error) or "").strip()
        if text:
            self.entries.append({"kind": "uncaught exception", "text": text.splitlines()[0], "where": ""})

    def _request(self, request: Any) -> None:
        try:
            if request.is_navigation_request() and request.frame == self.page.main_frame:
                self.entries.clear()  # a new document: what the old one logged is not this page's
                self.opened = time.time()
        except Exception:
            pass

    def take(self) -> list[dict[str, str]]:
        taken, self.entries = self.entries, []
        return taken


def console_watch(page: Page, monitor: PageMonitor) -> tuple[ConsoleWatch, bool]:
    """The scenario's console watch, made when the monitor was; (watch, True) when it had to be made just now."""
    watch = getattr(monitor, "console_watch", None)
    if watch is not None:
        return watch, False
    watch = ConsoleWatch(page, monitor)
    monitor.console_watch = watch  # type: ignore[attr-defined]
    return watch, True


async def _expect_no_console_errors(page: Page, ctx: RunContext, monitor: PageMonitor, spec: dict[str, Any]) -> str:
    """Fails when the page logged console errors or uncaught exceptions since it was opened (or since the last
    step of this kind), except messages holding one of the ``ignore`` texts."""
    watch, fresh = console_watch(page, monitor)
    await monitor.settle()
    await page.wait_for_timeout(300)  # a handler that logs right after the step before it
    entries = watch.take()
    ignore = [i.lower() for i in spec.get("ignore") or []]
    kept = [e for e in entries if not any(i in e["text"].lower() for i in ignore)]
    left_out = len(entries) - len(kept)
    since = "this step (nothing was listening before it)" if fresh else "the page opened or the last such step"
    ctx.log(f"expect_no_console_errors: {len(entries)} message(s) since {since}, {left_out} ignored, {len(kept)} counted")
    if kept:
        shown = [f"{e['kind']}: {e['text'][:200]}" + (f" ({e['where']})" if e["where"] else "")
                 for e in kept[:CONSOLE_ERRORS_SHOWN]]
        more = f" and {len(kept) - CONSOLE_ERRORS_SHOWN} more" if len(kept) > CONSOLE_ERRORS_SHOWN else ""
        raise StepFailed(f"expected no console errors since {since}, but the page logged {len(kept)}: "
                         + "; ".join(shown) + more
                         + (". To accept one, add ignore: [\"part of its text\"]" if not ignore else ""))
    return "no console errors" + (f" ({left_out} ignored)" if left_out else "") \
        + ("; listening started at this step" if fresh else "")


def _hold_back_write_click(ctx: RunContext, shown: str) -> None:
    """A click on a model's guess at a step is not the caller's intent: a control whose label says it changes data
    is not clicked without approval (the caller checks the scenario's source and the approval). Raises StepSkipped."""
    if sidefx.writes_label(shown):
        ctx.log(f"click «{shown[:60]}» skipped: its label says it changes data, and "
                f"{sidefx.NOT_APPROVED} (scenario written by a model)")
        raise StepSkipped("not clicked: its label says it changes data and side effects were not "
                          "approved (approve_side_effects=true)")


async def _expect_download(page: Page, ctx: RunContext, spec: dict[str, Any], timeout: int,
                           record: dict[str, Any] | None) -> str:
    """Click the control, wait for the browser to download a file, check its name, size and type, and keep the file
    in the run's folder."""
    import fnmatch
    import mimetypes

    from playwright.async_api import TimeoutError as PlaywrightTimeout

    target = Target.parse(spec["click"])
    found = await resolve(page, target, ctx, want_visible=True, heal=False, acting=True)
    locator = found.locator
    if ctx.scenario_source == "ai" and not sidefx.approved(ctx):
        _hold_back_write_click(ctx, await _label_text(locator))
    types: dict[str, str] = {}  # address -> content type, of the answers seen while waiting

    def on_response(response: Any) -> None:
        try:
            types.setdefault(response.url, str(response.headers.get("content-type", "")))
        except Exception:
            pass

    page.on("response", on_response)
    clicked = False
    try:
        async with page.expect_download(timeout=timeout) as waiting:
            await _blocked_says_by_what(page, locator, lambda: _unblocked(
                page, ctx, lambda: human.click(page, locator, ctx, timeout=timeout,  # type: ignore[arg-type]
                                               no_wait_after=True)))
            clicked = True
        download = await waiting.value
    except PlaywrightTimeout:
        if not clicked:
            raise
        ctx.log(f"expect_download: no download within {timeout / 1000:g}s of clicking {target.describe()}")
        raise StepFailed(f"clicked {target.describe()} but the browser started no download within "
                         f"{timeout / 1000:g}s (the page is at {page.url})") from None
    finally:
        page.remove_listener("response", on_response)
    problem = await download.failure()
    if problem:
        raise StepFailed(f"the download of “{download.suggested_filename}” failed: {problem}")
    name = download.suggested_filename or "download"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:80].strip("._") or "download"
    saved = ctx.run_dir / f"download-{new_id()}-{safe}"
    await download.save_as(str(saved))
    size = saved.stat().st_size
    header = types.get(download.url, "").split(";")[0].strip().lower()
    kind = header or (mimetypes.guess_type(name)[0] or "")
    kind_from = "the answer's Content-Type" if header else "its file name" if kind else "unknown"
    ctx.log(f"expect_download: “{name}”, {size} bytes, {kind or 'unknown type'} (from {kind_from}), saved as "
            f"{saved.name}")
    wrong: list[str] = []
    if spec.get("name") and not fnmatch.fnmatchcase(name.lower(), spec["name"].lower()):
        wrong.append(f"the name does not match “{spec['name']}”")
    if "min_bytes" in spec and size < spec["min_bytes"]:
        wrong.append(f"it has {size} bytes, expected at least {spec['min_bytes']}")
    if "max_bytes" in spec and size > spec["max_bytes"]:
        wrong.append(f"it has {size} bytes, expected at most {spec['max_bytes']}")
    if spec.get("type"):
        wanted = spec["type"]
        if "/" in wanted:
            if not kind or not fnmatch.fnmatchcase(kind, wanted):
                wrong.append(f"its content type is {kind or 'unknown'}, expected {wanted}")
        elif name.lower().rsplit(".", 1)[-1] != wanted.lstrip(".") or "." not in name:
            wrong.append(f"its extension is {('.' + name.rsplit('.', 1)[-1]) if '.' in name else 'none'}, "
                         f"expected .{wanted.lstrip('.')}")
    rel = f"{ctx.run_id}/{saved.name}"
    if record is not None:
        record["download"] = rel  # listed with its step, like a screenshot
    ctx.event({"type": "artifact", "kind": "download", "path": rel, "name": name})
    described = f"“{name}” ({size} bytes{', ' + kind if kind else ''})"
    if wrong:
        raise StepFailed(f"clicking {target.describe()} downloaded {described}, not as expected: "
                         + "; ".join(wrong))
    return f"downloaded {described}, saved as {rel}"


def _is_local_host(host: str) -> bool:
    import ipaddress

    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _mailbox_base(ctx: RunContext, wanted: str) -> str:
    """The test mailbox's address, only when it is on this machine or the one the project setting mailbox_url
    names: a public mail service is never contacted."""
    configured = str(ctx.project_settings.get("mailbox_url") or "").strip().rstrip("/")
    base = (wanted or configured or MAILBOX_DEFAULT_URL).rstrip("/")
    parts = urlsplit(base)
    own = urlsplit(configured)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise StepFailed(f"the mailbox address {base!r} is not an http address like {MAILBOX_DEFAULT_URL}")
    if not _is_local_host(parts.hostname) and not (configured and (own.scheme, own.netloc.lower())
                                                    == (parts.scheme, parts.netloc.lower())):
        ctx.log(f"mailbox: {parts.netloc} is not on this machine and is not the project's mailbox_url: not contacted")
        raise StepFailed(f"the mailbox at {parts.netloc} was not contacted: mailbox reads only a test mailbox on "
                         "this machine (127.0.0.1, localhost) or the address in the project setting mailbox_url")
    return base


def _decoded_header(text: str) -> str:
    from email.header import decode_header, make_header

    try:
        return str(make_header(decode_header(text)))
    except Exception:
        return text


def _decoded_body(raw: str, headers: dict[str, Any]) -> str:
    """A message body with its quoted-printable encoding undone (MailHog hands the body over as sent)."""
    import quopri

    encoding = " ".join(headers.get("Content-Transfer-Encoding") or []).lower()
    if "quoted-printable" in encoding:
        try:
            return quopri.decodestring(raw.encode()).decode("utf-8", "replace")
        except Exception:
            pass
    return raw


def _tags_dropped(markup: str) -> str:
    import html

    return html.unescape(re.sub(r"<[^>]+>", " ", markup))


async def _mail_messages(client: Any, base: str) -> list[dict[str, Any]]:
    """The newest messages, newest first, as {id, subject, to, text, html, snippet}. Mailpit answers
    /api/v1/messages (each body is a second request); MailHog answers /api/v2/messages (bodies included)."""
    listed = await client.get(f"{base}/api/v1/messages", params={"limit": MAILBOX_LIST_LIMIT})
    if listed.status_code == 200:
        out = []
        for item in (listed.json().get("messages") or [])[:MAILBOX_LIST_LIMIT]:
            out.append({"id": item.get("ID", ""), "subject": str(item.get("Subject", "")),
                        "to": [f"{t.get('Name', '')} <{t.get('Address', '')}>" for t in item.get("To") or []],
                        "text": None, "html": "", "snippet": str(item.get("Snippet", "")), "flavor": "mailpit"})
        return out
    if listed.status_code != 404:
        raise StepFailed(f"the mailbox at {base} answered HTTP {listed.status_code} to /api/v1/messages")
    listed = await client.get(f"{base}/api/v2/messages", params={"limit": MAILBOX_LIST_LIMIT})
    if listed.status_code != 200:
        raise StepFailed(f"the mailbox at {base} is neither Mailpit (/api/v1/messages) nor MailHog "
                         f"(/api/v2/messages answered HTTP {listed.status_code})")
    out = []
    for item in (listed.json().get("items") or [])[:MAILBOX_LIST_LIMIT]:
        content = item.get("Content") or {}
        headers = content.get("Headers") or {}
        to = [f"{t.get('Mailbox', '')}@{t.get('Domain', '')}" for t in item.get("To") or []]
        raw = _decoded_body(str(content.get("Body", "")), headers)
        body = _tags_dropped(raw) if "<" in raw and ">" in raw else raw
        out.append({"id": item.get("ID", ""), "subject": _decoded_header(" ".join(headers.get("Subject") or [])),
                    "to": to, "text": body, "html": raw, "snippet": " ".join(body.split())[:160],
                    "flavor": "mailhog"})
    return out


def _mail_matches(message: dict[str, Any], spec: dict[str, Any]) -> bool:
    if spec.get("to") and not any(spec["to"].lower() in t.lower() for t in message["to"]):
        return False
    return not spec.get("subject") or spec["subject"].lower() in message["subject"].lower()


def _mail_pick(message: dict[str, Any], spec: dict[str, Any]) -> str:
    """The one-time code or the first link in a message, "" when it has none."""
    import html as htmllib

    text, markup = message["text"] or "", message["html"] or ""
    if spec["pick"] == "code":
        regex = re.compile(spec.get("pattern") or CODE_PATTERN)
        found = regex.search(text) or regex.search(_tags_dropped(markup))
        if not found:
            return ""
        return found.group(1) if regex.groups else found.group(0)
    links = [m.rstrip(".,;:!") for m in LINK_PATTERN.findall(text)]
    links += [htmllib.unescape(m) for m in HREF_PATTERN.findall(markup) if m.startswith(("http://", "https://"))]
    wanted = re.compile(spec["pattern"]) if spec.get("pattern") else None
    return next((link for link in dict.fromkeys(links) if wanted is None or wanted.search(link)), "")


async def _mailbox_step(ctx: RunContext, spec: dict[str, Any]) -> str:
    """Read the newest message of a local test mailbox (Mailpit or MailHog) that matches ``to`` and ``subject``,
    pick its one-time code or first link, and keep it as the scenario variable ``save_as``. Only reads (GET)."""
    import httpx

    base = _mailbox_base(ctx, str(spec.get("url") or ""))
    limit = int(spec.get("timeout_ms") or MAILBOX_DEFAULT_MS)
    began = time.monotonic()
    wanted = " ".join(filter(None, [f"to {spec['to']}" if spec.get("to") else "",
                                    f"with “{spec['subject']}” in the subject" if spec.get("subject") else ""]))
    last = "the mailbox answered nothing yet"
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        while True:
            try:
                messages = await _mail_messages(client, base)
                match = next((m for m in messages if _mail_matches(m, spec)), None)
                if match is not None and match["text"] is None:  # Mailpit: the body is a request of its own
                    full = await client.get(f"{base}/api/v1/message/{match['id']}")
                    detail = full.json() if full.status_code == 200 else {}
                    match["text"], match["html"] = str(detail.get("Text", "")), str(detail.get("HTML", ""))
                    match["snippet"] = (match["text"] or match["snippet"])[:160]
            except httpx.HTTPError as exc:
                ctx.log(f"mailbox: {base} did not answer ({type(exc).__name__})", "warning")
                raise EnvironmentProblem(
                    f"the mailbox at {base} did not answer ({type(exc).__name__}): start Mailpit or MailHog there, "
                    "or give the mailbox's address as url (or the project setting mailbox_url)") from None
            if match is not None:
                value = _mail_pick(match, spec)
                if value:
                    ctx.variables[spec["save_as"]] = value
                    ctx.add_secret(value)  # a code or a reset link is a credential: masked in every report
                    what = (f"a link to {urlsplit(value).netloc}" if spec["pick"] == "link"
                            else f"a code of {len(value)} characters")
                    ctx.log(f"mailbox: {base}: saved {what} from “{match['subject'][:60]}” as ${{{spec['save_as']}}}")
                    return (f"saved {what} from the message “{match['subject'][:60]}” ({', '.join(match['to'])[:80]}) "
                            f"as ${{{spec['save_as']}}}")
                last = (f"the newest message {wanted or 'in the mailbox'} (“{match['subject'][:60]}”) holds no "
                        f"{spec['pick']}{' matching ' + repr(spec['pattern']) if spec.get('pattern') else ''}: "
                        f"it says “{(match['snippet'] or '')[:120]}”")
            else:
                seen = [f"“{m['subject'][:50]}” to {', '.join(m['to'])[:60]}" for m in messages[:5]]
                last = (f"no message {wanted or 'at all'} among the {len(messages)} in the mailbox"
                        + (f" (newest: {'; '.join(seen)})" if seen else ""))
            if time.monotonic() - began >= limit / 1000:
                ctx.log(f"mailbox: {base}: gave up after {limit / 1000:g}s: {last[:200]}")
                raise StepFailed(f"expected a message {wanted or ''} with a {spec['pick']} in the mailbox at {base} "
                                 f"within {limit / 1000:g}s, but {last}")
            await ctx.checkpoint()
            await asyncio.sleep(MAILBOX_POLL_S)


# --- text read from pixels (round 23) -------------------------------------------------------------------------------
IMAGE_TEXT_POLL_S = 0.4  # a canvas or a banner may be drawn a moment after the page loads: read again until it is
IMAGE_TEXT_SHOWN = 300  # characters of what was read that a failure quotes
SCREEN_TEXT_MAX = 20  # lines kept in a failed step's record
SCREEN_TEXT_SAID = 5  # lines named in the failure message itself
# A failure picture is read for free and unasked, so only what the reader is sure of counts: a wrong "text on screen"
# sentence sends a developer after something that is not there, while a missed one costs nothing.
SCREEN_TEXT_MIN_SCORE = 0.7
SCREEN_TEXT_MIN_CHARS = 4  # letters and digits in a line: shorter ones are icons and edges read as letters
SCREEN_TEXT_SIMILAR = 0.85  # a line this close to a line of the markup is that line, slightly misread
SCREEN_TEXT_WAIT_S = 25  # the first read starts the engine (seconds); a failure report never waits longer
SCREEN_TEXT_DOM_JS = """() => {
  const out = [document.body ? document.body.innerText : '', document.title];
  for (const el of document.querySelectorAll('input,textarea,select,img,[aria-label],[title]')) {
    out.push(el.value || '', el.placeholder || '', el.alt || '', el.getAttribute('aria-label') || '',
             el.title || '');
    if (el.tagName === 'SELECT') for (const o of el.options) out.push(o.text);
  }
  return out.join('\\n');
}"""


def _squash(text: str) -> str:
    """The way image text is compared everywhere: lower case, whitespace collapsed."""
    return " ".join(str(text).lower().split())


def _alnum(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


async def _markup_text(page: Page) -> str:
    """Everything the page's markup says in words, in every frame: its visible text, field values and placeholders,
    image descriptions, labels and titles."""
    parts: list[str] = []
    for frame in page.frames:
        try:
            parts.append(await frame.evaluate(SCREEN_TEXT_DOM_JS))
        except Exception:  # a frame that went away or is cross-origin and closed: its words are simply not known
            continue
    return "\n".join(parts)


def _not_in_markup(lines: list[str], markup: str) -> list[str]:
    """The lines that the markup does not say: not inside its text, and not a near copy of one of its lines."""
    flat = _alnum(markup)
    known = [_squash(line) for line in markup.splitlines() if _alnum(line)]
    found: list[str] = []
    for line in lines:
        key = _alnum(line)
        if len(key) < SCREEN_TEXT_MIN_CHARS or key in flat:
            continue
        squashed = _squash(line)
        similar = False
        for other in known:
            if abs(len(other) - len(squashed)) > max(len(squashed), len(other)) * (1 - SCREEN_TEXT_SIMILAR):
                continue  # too different in length to be a near copy
            matcher = difflib.SequenceMatcher(None, squashed, other, autojunk=False)
            if matcher.real_quick_ratio() >= SCREEN_TEXT_SIMILAR and matcher.ratio() >= SCREEN_TEXT_SIMILAR:
                similar = True
                break
        if not similar and line not in found:
            found.append(line.strip())
    return found[:SCREEN_TEXT_MAX]


async def _screen_only_text(page: Page, ctx: RunContext, shot: str) -> list[str]:
    """Text a failure picture shows that the page's markup does not (a message drawn in a canvas, a banner image, a
    video frame). Only local OCR is used, so a run without the extra, or an unreadable picture, adds nothing: it
    never costs a model call and never changes what failed."""
    from ..ai import ocr

    if not shot or not ocr.local_available():
        if shot:
            ctx.log("failure picture: not read for text drawn in pixels (no local OCR; pip install 'leanqa[ocr]')")
        return []
    try:
        picture = (ctx.run_dir / Path(shot).name).read_bytes()
        result = await asyncio.wait_for(
            ocr.read_text(picture, ctx.ai, run_id=ctx.run_id, project_id=ctx.project["id"], purpose="failure_text",
                          min_score=SCREEN_TEXT_MIN_SCORE, models=False, agent=False), SCREEN_TEXT_WAIT_S)
        if not result.read:
            ctx.log(f"failure picture: not read ({result.note[:120]})")
            return []
        lines = _not_in_markup([line["text"] for line in result.lines], await _markup_text(page))
    except Exception as exc:  # reading a picture must never change a failure
        ctx.log(f"failure picture: text drawn in pixels not read ({type(exc).__name__})", "warning")
        return []
    ctx.log(f"failure picture: {len(result.lines)} line(s) read, {len(lines)} not in the page's markup"
            + (f": {'; '.join(lines)[:200]}" if lines else ""))
    return lines


async def _expect_image_text(page: Page, ctx: RunContext, spec: dict[str, Any], timeout: int) -> str:
    """Read the text in a picture of the target (or of the visible page) and compare it with the words asked for:
    local OCR first, then a vision model, then the agent that views images (the scenario asked for this, so models
    may be used). Nobody being able to read is not an app defect: it is an environment problem with the reason."""
    from ..ai import ocr

    wanted = str(spec["text"])
    absent = bool(spec.get("absent"))
    contains = bool(spec.get("contains", True))
    options = {"min_score": float(spec["min_score"])} if "min_score" in spec else {}
    where = "the page"
    deadline = time.monotonic() + max(timeout, 1000) / 1000
    last = ""
    engine = ""
    while True:
        if spec.get("target"):
            described = Target.parse(spec["target"])
            where = described.describe()
            found = await resolve(page, described, ctx, want_visible=True, heal=False)
            picture = await found.locator.screenshot(type="png", animations="disabled", timeout=timeout,
                                                     style=js.HIDE_OVERLAY)
        else:
            picture = await page.screenshot(type="png", animations="disabled", caret="hide", timeout=timeout,
                                            style=js.HIDE_OVERLAY)
        result = await ocr.read_text(picture, ctx.ai, run_id=ctx.run_id, project_id=ctx.project["id"],
                                     purpose="expect_image_text", **options)
        if not result.read:
            ctx.log(f"expect_image_text: nobody could read the picture of {where}: {result.note[:200]}", "warning")
            raise EnvironmentProblem(f"could not read the text in the picture of {where}: {result.note}")
        engine = result.engine
        last = result.text
        seen = _squash(last)
        asked = _squash(wanted)
        found_it = asked in seen if contains else seen == asked
        if found_it != absent:
            ctx.log(f"expect_image_text: {where} read by {engine} ({len(result.lines) or len(seen.split())} "
                    f"line(s)): “{wanted[:60]}” {'absent' if absent else 'found'}, as expected")
            return (f"read by {engine}: “{wanted[:80]}” is {'not ' if absent else ''}in the picture of {where}"
                    + (" (from the cache)" if result.cached else ""))
        if time.monotonic() >= deadline:
            break
        await ctx.checkpoint()
        await asyncio.sleep(IMAGE_TEXT_POLL_S)
    shown = " / ".join(last.split("\n"))[:IMAGE_TEXT_SHOWN] or "no text"
    ctx.log(f"expect_image_text: {where} read by {engine}: {shown[:120]}: not as expected")
    how = "to be free of" if absent else ("to read" if not contains else "to contain")
    raise StepFailed(f"expected the picture of {where} {how} “{wanted}” but it reads “{shown}” (read by {engine})")


async def _signed_in_by_scenario(page: Page, ctx: RunContext) -> None:
    """After a scenario typed a password, a page with no password field left means it signed in by itself."""
    try:
        await settle(page)
        still = await page.locator("input[type=password]:visible").count()
    except Exception:
        return
    typed_on = urlsplit(ctx.password_page).path
    left = (bool(auth.SIGNIN_PATH.search(typed_on)) and ctx.same_origin(page.url)
            and not auth.SIGNIN_PATH.search(urlsplit(page.url).path))
    if not still or left:
        ctx.password_filled = False
        ctx.scenario_signed_in = True
        ctx.log(f"“{ctx.scenario}” signed in by itself ("
                + ("no password field is left" if not still else f"it left the sign-in page for {page.url}") + ")")


async def _before(ctx: RunContext, page: Page) -> str:
    """What LeanQA did on this page before a check failed, so its own actions are never taken for an app bug, and
    what the page shows now. A dialog LeanQA left open is only named when it is still there at the failure: a
    loader that went away on its own did not cause it."""
    done = list(dict.fromkeys(ctx.page_actions))[-5:]
    left = [a for a in done if a.startswith("left the dialog «")]
    if left:
        open_now = [overlays._quote(o, 60) for o in await overlays.probe(page)]
        done = [a for a in done if a not in left or any(f"«{q}»" in a for q in open_now)]
    note = f". Before this check LeanQA {'; '.join(done)}" if done else ""
    return (note + f". The page is now {page.url}" + _route_note(ctx, page.url) + await _page_gist(page)
            + await _visible_errors(page))


def _route_note(ctx: RunContext, url: str) -> str:
    """Which page this is, when the address alone hides it: the start page reached with a query (``/?diet=2``
    is still the home page, not a filtered list), or an address the app moved to from the one the scenario opened."""
    parts = urlsplit(url)
    path = parts.path or "/"
    asked = urlsplit(ctx.last_goto) if ctx.last_goto else None
    if asked is not None and ctx.same_origin(ctx.last_goto) and (asked.path.rstrip("/") or "/") != (
            path.rstrip("/") or "/"):
        moved = f" (the scenario opened {asked.path or '/'}; the app moved to {path})"
    else:
        moved = ""
    if path == "/" and parts.query:
        return moved + f", the start page (/) with the query ?{parts.query[:60]}, not another page"
    if path == "/":
        return moved + ", the start page"
    return moved


async def _visible_errors(page: Page) -> str:
    """The error or validation messages on screen at a failure: often the reason itself."""
    try:
        found = await page.evaluate(js.VISIBLE_ERRORS)
    except Exception:
        return ""
    found = found or []
    try:
        status = [t for t in await page.evaluate(js.VISIBLE_STATUS) if not any(t in e or e in t for e in found)]
    except Exception:
        status = []
    out = ""
    if found:
        quoted = "; ".join(f"«{text[:160]}»" for text in found[-2:])
        out = f". The page shows {'an error' if len(found) == 1 else 'errors'}: {quoted}"
    if status:
        out += ". Its status message says: " + "; ".join(f"«{text[:160]}»" for text in status)
    return out


async def _page_gist(page: Page) -> str:
    """The page's title, first heading and the start of its text: what it showed instead of what was expected."""
    try:
        gist = await page.evaluate(PAGE_GIST_JS)
    except Exception:
        return ""
    parts = [p for p in (gist.get("title"), gist.get("heading")) if p]
    text = gist.get("text") or ""
    inside = "".join(f"; inside {r['host']} (an open shadow root): «{_ends(r['text'], 60, 240)}»"
                     for r in gist.get("shadow") or [])
    roots = int(gist.get("roots") or 0)
    searched = (f" ({roots} open shadow root{'s' if roots != 1 else ''} searched too)"
                if roots and not inside else "")
    if not text:
        return (f" ({' / '.join(dict.fromkeys(parts))})" if parts else "") + ", and shows no text" + inside + searched
    return (f" ({' / '.join(dict.fromkeys(parts))})" if parts else "") + f", showing «{_ends(text, 60, 240)}»" \
        + inside + searched


def _cut(text: str, size: int) -> str:
    return text if len(text) <= size else text[:size - 1].rsplit(" ", 1)[0] + "…"


def _ends(text: str, head: int, tail: int) -> str:
    """A long text as its start and its end: a chat's or a log's newest lines are last, and a failure is about
    them. Short text is kept whole."""
    text = " ".join(text.split())
    if len(text) <= head + tail + 20:
        return text
    if "\u2026" in text:  # already cut in the page: keep its start and the end
        first, _, last = text.partition(" \u2026 ")
    else:
        first, last = text, text
    end = last[-tail:]
    end = end.split(" ", 1)[1] if " " in end[:40] else end
    return f"{_cut(first, head).removesuffix('…')} … {end}"


async def _fill_step(page: Page, ctx: RunContext, locator: Any, step: Step, text: str, timeout: int) -> str:
    """Type the scenario's value like a person and wait for what the field starts. A field that suggests: the next
    step clicks the suggestion (it was recorded) or presses a key, or the first suggestion is chosen here. The
    scenario's own text is never replaced by another search."""
    nxt = getattr(ctx, "next_step", None)
    pick = nxt is None or nxt.action not in ("press", "select")  # a key press works with the open list itself
    leave_for = ""
    if nxt is not None and nxt.action in ("click", "dblclick") and nxt.target is not None:
        leave_for = nxt.target.text or nxt.target.name or nxt.target.label or ""
    done: list[fields.Outcome] = []

    async def act() -> None:
        done.append(await fields.smart_fill(page, locator, text, ctx=ctx, hint={"selector": step.target.key()
                                            if step.target else ""}, pick=pick, explore=False, leave_for=leave_for,
                                            close=pick, timeout=timeout))

    await _unblocked(page, ctx, act)
    return done[-1].describe() if done else ""


class ActionBlocked(StepFailed):
    """A click that timed out because something else lies over its target; the message names it."""

    def __init__(self, message: str, call_log: str = "") -> None:
        super().__init__(message)
        self.call_log = call_log


def call_log(exc: BaseException) -> str:
    """Playwright's own account of what it tried (the "Call log" lines), kept whole for get_issue."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    _, found, rest = text.partition("Call log:")
    return rest.strip()[:6000] if found else ""


async def covered_by(page: Page, locator: Any) -> str:
    """What lies over the centre of ``locator``'s element: "<div class=backdrop> (1280×720) of the open dialog
    “Choose a company”". Empty when nothing else is there or it cannot be told."""
    marker = '[data-leanqa-cover="1"]'
    try:
        await locator.first.evaluate("el => el.setAttribute('data-leanqa-cover', '1')", timeout=1000)
        found = await page.evaluate(js.COVERER, marker)
    except Exception:
        return ""
    finally:
        try:
            await page.evaluate("s => document.querySelectorAll(s).forEach(e => e.removeAttribute('data-leanqa-cover'))",
                                marker)
        except Exception:
            pass
    if not found or found.get("hud"):
        return ""
    if found.get("hidden"):
        return ("nothing: it is not drawn where it can be clicked (inside an inert, hidden or collapsed region, "
                "or cut off by its panel)")
    if found.get("inside"):
        return ""
    if found.get("offscreen"):
        return "its centre is outside the window, so nothing there can be clicked"
    name = f"<{found['tag']}" + (f" id={found['id']}" if found.get("id") else "") \
        + (f" class={found['cls']}" if found.get("cls") else "") + ">"
    text = f"{name} ({found.get('w', 0)}×{found.get('h', 0)})"
    if found.get("modal"):
        text += f" of the open dialog “{found['modal']}”"
    return text


async def _blocked_says_by_what(page: Page, locator: Any, act: Any) -> None:
    """Run a pointer action; when it times out or is intercepted, say which element covers the target."""
    try:
        await act()
    except Exception as exc:
        message = str(exc)
        if "intercepts pointer events" not in message and "Timeout" not in message:
            raise
        cover = await covered_by(page, locator)
        if not cover:
            raise
        first = _explain(exc).splitlines()[0] if _explain(exc) else "the action timed out"
        if cover.startswith("nothing: "):
            raise ActionBlocked(f"{first}: the target cannot be clicked, {cover[9:]}. Open that region first (a "
                                "step before this one), or target the control that is in use.",
                                call_log(exc)) from exc
        raise ActionBlocked(f"{first}: the target is covered by {cover}. Close or finish that first (a step "
                            "before this one), or target the control inside it.", call_log(exc)) from exc


CLICK_MARK = "data-leanqa-clicked"
CLICK_EFFECT_JS = """() => {
  const q = window.__leanqa || {};
  const a = document.activeElement;
  return !!(q.changes || q.handed || (a && a !== q.focusBefore
    && a.matches('input, textarea, select, [contenteditable=""], [contenteditable=true]')));
}"""


async def _watch_click(page: Page, locator: Any, monitor: PageMonitor) -> dict[str, Any]:
    """Start watching for what a scenario's click does: requests, a new address, a change on the page."""
    from .netwatch import NetWatch

    net = NetWatch.of(page)
    watch = {"net": net, "net_mark": net.mark(), "mark": monitor.mark(), "url": page.url, "on": False,
             "pages": len(page.context.pages)}
    try:
        await locator.first.evaluate(f"el => el.setAttribute('{CLICK_MARK}', '1')", timeout=1000)
        await page.evaluate(js.WATCH_START, f"[{CLICK_MARK}]")
        watch["on"] = True
    except Exception:
        pass
    return watch


async def _open_with_retry(page: Page, ctx: RunContext, wanted: str) -> Any:
    """Open an address the way a person does. A load that times out, or a gateway's error page (a tunnel such as
    Cloudflare's answering 52x, a proxy's 502), is tried once more after 2 s: those come and go. A second failure
    is an environment problem, not the app's."""
    ctx.opening = wanted
    try:
        return await _open_twice(page, ctx, wanted)
    finally:
        ctx.opening = ""


async def _open_twice(page: Page, ctx: RunContext, wanted: str) -> Any:
    first = ""
    try:
        response, _how = await human.open_page(page, ctx, wanted)
        status = response.status if response is not None else None
        if status not in GATEWAY_STATUSES:
            return response
        first = f"answered HTTP {status} (a gateway or tunnel in front of the app)"
    except Exception as exc:
        if "Timeout" not in type(exc).__name__ and "timeout" not in str(exc).lower():
            raise
        first = f"did not finish loading in {ctx.settings.nav_timeout_ms / 1000:g}s"
    ctx.log(f"goto {wanted}: {first}; trying once more in 2 s", "warning")
    await page.wait_for_timeout(2000)
    try:
        response = await page.goto(wanted, wait_until="domcontentloaded")
    except Exception as exc:
        if "Timeout" not in type(exc).__name__ and "timeout" not in str(exc).lower():
            raise
        raise EnvironmentProblem(f"the address did not answer fully, twice: it {first}, then did not finish loading "
                                 f"in {ctx.settings.nav_timeout_ms / 1000:g}s. A gateway, tunnel or network problem, "
                                 "not the app's code: run again when the address answers") from exc
    ctx.nav_kind[url_key(page.url)] = "address"
    status = response.status if response is not None else None
    if status in GATEWAY_STATUSES:
        raise EnvironmentProblem(f"the address did not answer fully, twice: it {first}, then answered HTTP {status}. "
                                 "A gateway, tunnel or proxy in front of the app, not the app's code: run again when "
                                 "the address answers")
    ctx.log(f"goto {wanted}: the second try answered" + (f" HTTP {status}" if status else ""))
    return response


class _NavWatch:
    """Did a click start a navigation of the main frame? Then wait for the new page up to the navigation timeout,
    not the step timeout, and say how long it took."""

    def __init__(self, page: Page):
        self.page, self.url, self.started, self.began = page, page.url, "", time.monotonic()
        self.arrived = False  # the main frame committed the new document (until then the old page is "loaded")
        self._on, self._on_nav = self._request, self._navigated
        page.on("request", self._on)
        page.on("framenavigated", self._on_nav)

    def _navigated(self, frame: Any) -> None:
        try:
            if frame == self.page.main_frame:
                self.arrived = True
        except Exception:
            pass

    def _request(self, request: Any) -> None:
        try:
            if request.is_navigation_request() and request.frame == self.page.main_frame and not self.started:
                self.started = request.url
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self.page.remove_listener("request", self._on)
            self.page.remove_listener("framenavigated", self._on_nav)
        except Exception:
            pass

    async def finish(self, ctx: RunContext) -> str:
        try:
            # A navigation's request comes within a few ms of the click, or not at all. Kept short: every click waits
            # this long, and a request the click started must still be in flight for the steps after it.
            deadline = time.monotonic() + 0.15
            while not self.started and self.page.url == self.url and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            if not self.started and self.page.url == self.url:
                return ""
            # The request went out; the old page stays "loaded" until the answer comes (a slow sign-in POST), so
            # first wait for the new document, then for it to load.
            until = self.began + ctx.settings.nav_timeout_ms / 1000
            while not self.arrived and time.monotonic() < until and not self.page.is_closed():
                await asyncio.sleep(0.05)
            if not self.arrived:
                ctx.log(f"click: the navigation it started ({self.started[:120]}) did not arrive in "
                        f"{ctx.settings.nav_timeout_ms / 1000:.0f}s", "warning")
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=ctx.settings.nav_timeout_ms)
            except Exception as exc:
                ctx.log(f"click: the page it opened did not finish loading: {str(exc).splitlines()[0][:120]}",
                        "warning")
            took = time.monotonic() - self.began
            if took > ctx.settings.step_timeout_ms / 1000:
                ctx.log(f"click: the navigation it started took {took:.1f}s, longer than the step timeout")
                return f"the page it opened took {took:.1f}s to load (longer than the step timeout; waited for it)"
            return ""
        finally:
            self.stop()


FLICKER_MIN_MS = 100  # blank for less than this is a repaint, not something a person sees


async def _flicker_start(page: Page, ctx: RunContext) -> bool:
    """Start the flicker check before a scenario click. Opt-in: only when checks names flicker."""
    if "flicker" not in ((ctx.scope or {}).get("checks") or []):
        return False
    try:
        return bool(await page.evaluate(js.FLICKER_START))
    except Exception as exc:
        ctx.log(f"flicker: could not start watching ({str(exc).splitlines()[0][:120]})", "warning")
        return False


async def _flicker_stop(page: Page, ctx: RunContext, watch: dict[str, Any], step: Step) -> str:
    """After the click's requests settle: each heading or status line that was blank for a while and then had
    text again is an issue (once per page and element). A navigation ends the check: a new page is no flicker."""
    try:
        await watch["net"].settle(watch["net_mark"], grace_ms=150, timeout_ms=4000)
        await page.wait_for_timeout(150)
        if page.url != watch["url"]:
            await page.evaluate(js.FLICKER_STOP)
            return ""
        seen = await page.evaluate(js.FLICKER_STOP)
    except Exception:
        return ""  # the document went away: a navigation
    ctx.cover(page.url, "flicker")
    hits = [f for f in seen or [] if f["blank_ms"] >= FLICKER_MIN_MS and not f["still_blank"] and f["after"]]
    for hit in hits:
        same = hit["after"] == hit["before"]
        await ctx.add_issue(
            "interaction", "low", "Content disappears during a transition",
            f"After “{step.label()}”, the text “{hit['before'][:80]}” went blank for {hit['blank_ms']} ms while the "
            "page's requests were in flight, then "
            + ("came back unchanged" if same else f"showed “{hit['after'][:80]}”")
            + ". People see the area empty for a moment, and a check that the old text is gone passes during that "
            "moment (use stable_ms). Keep the old content (or a placeholder of the same size) until the new one "
            "arrives.", page=page, elements=[hit["path"]] if hit["path"] else None,
            details={"check": "flicker", "before": hit["before"], "after": hit["after"], "blank_ms": hit["blank_ms"],
                     "step": step.label(), "element": hit["path"]},
            fingerprint=f"flicker|{url_key(page.url)}|{hit['path']}")
    if hits:
        ctx.log(f"flicker: {len(hits)} element(s) went blank after “{step.label()}”: "
                + ", ".join(f"{h['path']} {h['blank_ms']}ms" for h in hits[:5]))
        return f"{len(hits)} element{'s' if len(hits) != 1 else ''} went blank during this click (flicker check)"
    return ""


async def _click_did_nothing(page: Page, ctx: RunContext, monitor: PageMonitor, watch: dict[str, Any]) -> bool:
    """True only when a click demonstrably changed nothing within half a second: no request of any kind, no new
    address or tab, no change in the page, nothing handed to the browser, no field focused. When that cannot be
    watched (the page went away, the watcher could not start) the answer is False: never a guess."""
    if not watch["on"]:
        return False
    deadline = time.monotonic() + 0.5
    nothing = True
    try:
        while True:
            if (page.is_closed() or page.url != watch["url"] or len(page.context.pages) != watch["pages"]
                    or monitor.since(watch["mark"])["requests"] or watch["net"].since(watch["net_mark"])
                    or await page.evaluate(CLICK_EFFECT_JS)):
                nothing = False
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
    except Exception:
        nothing = False  # the document was replaced while looking: something happened
    try:
        await page.evaluate(js.WATCH_STOP)
        await page.evaluate(f"() => document.querySelectorAll('[{CLICK_MARK}]')"
                            f".forEach(e => e.removeAttribute('{CLICK_MARK}'))")
    except Exception:
        pass
    return nothing


async def _unblocked(page: Page, ctx: RunContext, act: Any) -> None:
    """A click or fill that a dialog on top blocks: close what blocks it (never a confirmation) and try once more."""
    try:
        await act()
    except Exception as exc:
        if "intercepts pointer events" not in str(exc) or not await overlays.probe(page):
            raise
        before = len(ctx.page_actions)
        await overlays.handle(page, ctx, mode="blocked")
        if len(ctx.page_actions) == before:
            raise
        await act()


# Steps that look at many pages: an exception on one of them is reported as an issue, not as this step failing.
WIDE_STEPS = {"crawl", "audit", "fuzz_forms", "keyboard_nav", "not_found", "slow_network", "nav_resilience",
              "ask_vision", "ask_agent", "offline", "unused_code", "memory"}
MAIN_EMPTY_JS = r"""() => {
  const main = document.querySelector('main, [role=main], #root, #app, #wpbody-content, .wrap');
  if (!main) return '';
  const text = (main.innerText || '').trim();
  const things = main.querySelectorAll('img,svg,canvas,video,iframe,input,button,select,textarea,table').length;
  if (text.length > 0 || things > 0) return '';
  // a web component's content is in its shadow root, not in main's own text
  if ([...main.querySelectorAll('*')].some((el) => el.shadowRoot && (el.shadowRoot.textContent || '').trim())) return '';
  return main.id ? '#' + main.id : (main.getAttribute('role') ? '[role=' + main.getAttribute('role') + ']' : main.tagName.toLowerCase());
}"""


async def _crashed(page: Page, ctx: RunContext, step: Step, monitor: PageMonitor, before: int) -> str:
    """Why a step that otherwise worked counts as failed: the app's own code threw while it ran, or the page
    is left with an empty main area. ``""`` when neither."""
    if step.action in WIDE_STEPS or ctx.signing_in or ctx.expected_error:
        return ""
    errors = monitor.app_errors[before:]
    if errors:
        return (f"the page crashed: the app's code threw an uncaught exception ({errors[0][:400]})"
                + (f", and {len(errors) - 1} more" if len(errors) > 1 else "")
                + ". The step's own check passed, but a person would see a broken page.")
    if step.action in ("click", "dblclick", "press"):
        empty = await _empty_panel(page, ctx)
        if empty:
            return empty
    if step.action in ("goto", "reload") and page.url.startswith("http") and ctx.same_origin(page.url):
        try:
            await page.wait_for_function(f"() => !({MAIN_EMPTY_JS})()", timeout=1500)
        except Exception:
            try:
                empty = await page.evaluate(MAIN_EMPTY_JS)
            except Exception:
                empty = ""
            if empty:
                return (f"the page's main area ({empty}) is empty after loading: the app rendered nothing where its "
                        "content belongs (usually a script that failed while starting)")
    return ""


PANEL_BUDGET_MS = 1000  # how long an opened panel may show only its header before it counts as empty
PANEL_LOADING_MS = 10000  # ... and how long when it says it is loading


async def _empty_panel(page: Page, ctx: RunContext) -> str:
    """Why a click that opened a panel or dialog counts as failed: the panel stays empty (only its header, no
    content, no loading sign) past PANEL_BUDGET_MS. ``""`` when there is no such panel or it filled in."""
    began = time.monotonic()
    found: dict[str, Any] | None = None
    while True:
        try:
            found = await page.evaluate(js.EMPTY_PANEL)
        except Exception:
            return ""
        if not found:
            return ""
        waited = (time.monotonic() - began) * 1000
        if waited >= (PANEL_LOADING_MS if found.get("loading") else PANEL_BUDGET_MS):
            break
        await asyncio.sleep(0.2)
    if found.get("loading"):
        ctx.log(f"a panel opened by this step still says it is loading after {PANEL_LOADING_MS / 1000:g}s: not "
                "judged as empty")
        return ""
    heading = f" «{found['heading']}»" if found.get("heading") else ""
    ctx.log(f"the panel {found['empty']}{heading} stayed empty for {PANEL_BUDGET_MS / 1000:g}s after this step")
    return (f"the panel this step opened ({found['empty']}{heading}) stayed empty: after "
            f"{PANEL_BUDGET_MS / 1000:g}s it shows only its header, with no content and no sign of loading. A person "
            "would see a blank panel")


async def _crash_cause(monitor: PageMonitor, since: int) -> str:
    """The app's own uncaught error on the current page, when a step failed: it usually explains the failure
    ("could not find element" on a page that never mounted). A late error gets a moment to arrive."""
    if len(monitor.app_errors) <= since:
        await asyncio.sleep(0.15)
    errors = monitor.app_errors[since:]
    if not errors:
        return ""
    return errors[-1][:400] + (f" (and {len(errors) - 1} more uncaught errors)" if len(errors) > 1 else "")


def _signin_page_left(ctx: RunContext, wanted: str, now: str) -> str:
    """A goto to the sign-in page that ended inside the app: the browser has a session, so the app skipped the
    form. Returns "/login redirected to /dashboard" ("" when the sign-in page is open, or it was not asked for)."""
    asked = urlsplit(wanted).path or "/"
    roles = ctx.spec.signin.roles.values() if ctx.spec is not None else []
    logins = {(urlsplit(ctx.resolve(r.login_url)).path or "/").rstrip("/") for r in roles if r.login_url}
    if not ctx.same_origin(now) or not (auth.SIGNIN_PATH.search(asked) or asked.rstrip("/") in logins):
        return ""
    landed = urlsplit(now).path or "/"
    if landed.rstrip("/") == asked.rstrip("/") or auth.SIGNIN_PATH.search(landed):
        return ""
    return f"{asked} redirected to {landed}"


async def _signin_on_the_way(page: Page, ctx: RunContext, monitor: PageMonitor, wanted: str) -> str:
    """A scenario opened an address and the app answered with its sign-in screen: sign in and open it again."""
    if ctx.signing_in or ctx.signed_out_scenario or not ctx.same_origin(page.url):
        return ""
    await settle(page, quiet_ms=1500)
    if url_key(page.url) == url_key(wanted):
        return ""  # no redirect: a scenario that opens the sign-in page on purpose is testing it
    state = auth.auth_state(ctx)
    if state.skipped:
        return ""
    screen = await auth.detect(page, ctx, redirected=True)
    if screen is None:
        return ""
    if not state.failed:
        muted, monitor.muted = monitor.muted, True
        try:
            signed = await auth.ensure_signed_in(page, ctx, ctx.session, screen, wanted=wanted)
        finally:
            monitor.muted = muted
        if signed:
            return "signed in on the way"
    if state.failed:
        # The sign-in cannot happen in this run: what is behind it is not tested, and the session is not alive.
        ctx.signed_in = False
        ctx.log(f"“{ctx.scenario}” needs a sign-in that cannot happen ({state.failed}): not tested", "warning")
        raise SignInBlocked(f"not tested: {urlsplit(wanted).path or '/'} needs a sign-in, and {state.failed}")
    return ""


async def _auto_audit(page: Page, ctx: RunContext) -> None:
    if ctx.signing_in:
        return
    if page.url.startswith("http") and ctx.same_origin(page.url):
        ctx.opened.add(urlsplit(page.url).path.rstrip("/") or "/")  # visited, audited or not
    if ctx.project_settings.get("auto_audit", True) and page.url.startswith("http") and ctx.same_origin(page.url):
        ctx.sitemap.setdefault(url_key(page.url), {"url": page.url, "status": 200, "depth": 0})
        await audit_page(page, ctx)


PARAM = re.compile(r":(\w+)")


async def _reopen(ctx: RunContext, browser: BrowserManager, session: BrowserSession,
                  project_settings: dict[str, Any]) -> BrowserSession:
    """The window was closed in the middle of a run. A person did that on purpose more often than not: hold the
    run (paused, the agent is told once) until it is resumed or cancelled, then reopen the project's window, still
    signed in. Unattended runs, and runs nobody can resume (``leanqa run`` in a terminal), reopen it at once."""
    unattended = ctx.spec is not None and ctx.spec.unattended
    # Only when someone can resume it: the panel (a server runs) or the agent that started the run.
    resumable = bool(ctx.api_url) or bool(ctx.options.get("agent"))
    if not unattended and resumable and ctx.options.get("pause_on_close", True):
        ctx.request_pause("user:window_closed", "the test window was closed while the run was using it")
    else:
        ctx.user_action("closed_window", "user:window_closed", "the test window was closed while the run was using it",
                        "LeanQA opened it again and went on; the scenario that was cut short runs again")
        await ctx.checkpoint()  # raises RunCancelled when cancelled while paused
    ctx.log("the browser was closed; opening the project's window again for the remaining scenarios", "warning")
    saved = session.saved_state
    await session.close()
    session = await browser.open(
        settings=ctx.settings,
        locale=project_settings.get("locale") or None, timezone=project_settings.get("timezone") or None,
        video_dir=ctx.run_dir / "video" if ctx.settings.record_video else None,
        project_id=ctx.project.get("id", ""), project_name=ctx.project.get("name", ""),
    )
    ctx.session = session
    await _install_guards(ctx, session)
    _attach_netlog(ctx, session)  # the new window is a new context: the run's log goes on in it
    if saved:
        await session.restore_state(saved)
    return session


def _reliable_routes(ctx: RunContext) -> dict[str, str]:
    """Routes known to exist (read from the framework itself, e.g. ``php artisan route:list``) that need neither
    sign-in nor parameters: path -> where the route came from. A 403/404 on one of them is a defect, not a guess."""
    out: dict[str, str] = {}
    for route in (ctx.project.get("analysis") or {}).get("routes") or []:
        if not isinstance(route, dict) or not route.get("verified"):
            continue
        path = route.get("path")
        if not isinstance(path, str) or not path.startswith("/") or route.get("auth"):
            continue
        if route.get("method", "GET") not in ("GET", "PAGE", "ANY") or re.search(r"[:{\[*<(]", path):
            continue
        out[path] = str(route.get("source") or route.get("framework") or "the route list")
    return out


def _static_routes(ctx: RunContext) -> list[str]:
    """Paths from the code to open even when nothing links to them. Routes with parameters are filled from the
    project file (routes.params, routes.values, routes.params_file); without values they are listed as untested."""
    routes = (ctx.project.get("analysis") or {}).get("routes") or []
    spec = ctx.spec
    params = _route_params(ctx) if spec is not None else {}
    values = spec.routes.values if spec is not None else {}
    first = [*(ctx.options.get("priority_paths") or []), *(spec.routes.include if spec is not None else []),
             *ctx.discovered_routes]
    out: list[str] = []
    for route in routes:
        path = route.get("path") if isinstance(route, dict) else route
        if not isinstance(path, str) or not path.startswith("/"):
            continue
        if isinstance(route, dict) and route.get("method", "GET") not in ("GET", "PAGE", "ANY"):
            continue
        if not re.search(r"[:{\[*<(]", path):
            out.append(path)
            continue
        filled = _fill_params(path, params.get(path), values)
        if filled:
            out += filled
        else:
            ctx.mark_untested(path, "needs_params")
    ordered = list(dict.fromkeys(_expand_start(ctx, first) + out))
    return [p for p in ordered if not ctx.excluded(ctx.resolve(p))][:60 if spec is not None else 40]


def _expand_start(ctx: RunContext, paths: list[Any]) -> list[str]:
    """Start paths with parameters get the project file's values; without values they are listed as untested."""
    out: list[str] = []
    params = _route_params(ctx) if ctx.spec is not None else {}
    values = ctx.spec.routes.values if ctx.spec is not None else {}
    for path in paths:
        if not isinstance(path, str):
            continue
        if not PARAM.search(path):
            out.append(path)
            continue
        filled = _fill_params(path, params.get(path), values)
        if filled:
            out += filled
        else:
            ctx.mark_untested(path, "needs_params")
    return out


def _fill_params(path: str, examples: list[dict[str, Any]] | None, values: dict[str, Any]) -> list[str]:
    if re.search(r"[{\[*<(]", path):
        return []
    names = PARAM.findall(path)
    filled = []
    for example in examples or ([{}] if all(n in values for n in names) else []):
        merged = {**values, **(example or {})}
        if all(n in merged and str(merged[n]) != "" for n in names):
            filled.append(PARAM.sub(lambda m, v=merged: str(v[m.group(1)]), path))
    return filled[:3]


def _route_params(ctx: RunContext) -> dict[str, list[dict[str, Any]]]:
    import json

    params = {k: v for k, v in ctx.spec.routes.params.items()}
    name = ctx.spec.routes.params_file
    if name and ctx.project.get("path"):
        file = Path(ctx.project["path"]) / name
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            ctx.log(f"routes.params_file {name} could not be read ({exc}); routes with parameters stay untested",
                    "warning")
            data = {}
        for key, value in (data or {}).items() if isinstance(data, dict) else []:
            if isinstance(value, dict):
                value = [value]
            if isinstance(value, list):
                params[key] = [v for v in value if isinstance(v, dict)] + params.get(key, [])
    return params


async def _ask_agent_step(page: Page, ctx: RunContext, value: Any) -> str:
    """Hand one check LeanQA cannot do itself to the agent: usually a database query after an action.

    ``{ask_agent: {kind: db_query, question: "...", expect: "..."}}``. With ``expect`` the answer must contain it (or
    match ``re:REGEX``); without, the step only records the answer. ``remember: true`` keeps the answer for later
    runs, for facts that do not change.
    """
    from ..mcp.protocol import REQUEST_KINDS

    options = value if isinstance(value, dict) else {"question": value}
    question = str(options.get("question") or "").strip()
    kind = str(options.get("kind") or "question")
    if not question:
        raise StepFailed("ask_agent needs a question")
    if kind not in REQUEST_KINDS:
        raise StepFailed(f"ask_agent kind must be one of {', '.join(REQUEST_KINDS)}")
    if ctx.ask_agent is None:
        raise StepSkipped("no coding agent is connected to this run")
    key = ""
    if options.get("remember"):
        import hashlib

        key = "step:" + hashlib.sha1(f"{kind}|{question}".encode()).hexdigest()[:16]
    answer = await ctx.ask_agent(kind, question, payload={"step": True, "page": page.url, "scenario": ctx.scenario},
                                 expects="text", key=key)
    if answer is None:
        ctx.notice("agent-step-unanswered", "A check meant for the coding agent was skipped",
                   f"“{question[:200]}” needs a coding agent with the right capability ({kind}); none answered, so the "
                   "step was skipped. Start the run from an agent that called `connect` with that capability.")
        raise StepSkipped("no agent answered")
    expected = options.get("expect")
    shown = answer.strip().replace("\n", " ")[:160]
    if expected is not None and not _matches(answer, str(expected)):
        raise StepFailed(f"the agent's answer “{shown}” does not contain “{expected}”")
    return f"agent: {shown}"


async def _ask_vision(page: Page, ctx: RunContext, value: Any) -> str:
    question = value.get("question") if isinstance(value, dict) else value
    if not question:
        raise StepFailed("ask_vision needs a question")
    if ctx.ai is None or not ctx.ai.can_look(ctx.run_id):
        raise StepSkipped("no vision model is configured")
    shot = await page.screenshot(type="jpeg", quality=75, style=js.HIDE_OVERLAY)
    answer = await ctx.ai.ask_vision(
        "ask_vision",
        f"Look at this screenshot of a web page and answer the question.\nQuestion: {question}\n"
        'Answer with JSON only: {"answer": "yes" | "no", "explanation": "one short sentence"}',
        shot, run_id=ctx.run_id, project_id=ctx.project["id"], json_mode=True, max_tokens=800,
        accept=lambda text: isinstance(parse_json(text), dict) and "answer" in parse_json(text),
    )
    parsed = parse_json(answer)
    if not isinstance(parsed, dict):
        raise StepSkipped("the vision model gave no usable answer")
    explanation = str(parsed.get("explanation", ""))
    if str(parsed.get("answer", "")).lower().startswith("y"):
        return f"vision: yes. {explanation}"
    raise StepFailed(f"vision check failed for “{question}”: {explanation}")
