"""Breadth-first crawl of the application under test, auditing every page it reaches."""

from __future__ import annotations

import re
from collections import deque
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.async_api import Page

from . import auth, human, interact, js, overlays
from .checks.monitor import PageMonitor
from .checks.page import audit_page
from .context import RunContext, route_key, url_key, url_pattern
from .safety import unsafe_url

SKIP_LINK = re.compile(
    # sign-out as a word of its own (/logout, ?action=sign_out), not inside an article's address (/how-to-log-out-of-x)
    r"((?<![a-z0-9-])(log[-_ ]?out|sign[-_ ]?out)(?![a-z0-9-])|/delete|/remove|/destroy|\.(pdf|zip|gz|dmg|exe|csv|xlsx?|docx?|png|jpe?g|gif|svg|webp|ico|mp4|mp3|ics|json|xml|webmanifest|txt|js|css|map)(\?|$))",
    re.I,
)
MAX_PER_PATTERN = 3
SAME_LANDING = 4
SIGNIN_PATH = re.compile(r"/(log-?in|sign-?in|auth|wp-login\.php|account/login|users?/sign_in)\b", re.I)  # this many addresses in a row ending on the same page: say so instead of looping quietly


class BrowserGone(RuntimeError):
    """The page or the whole browser was closed while testing; nothing more can be opened with it."""


def is_closed_error(exc: BaseException) -> bool:
    return "has been closed" in str(exc) or "Target closed" in str(exc)


async def settle(page: Page, quiet_ms: int = 2500) -> None:
    """Wait for the page to finish loading without hanging on apps that poll forever."""
    try:
        await page.wait_for_load_state("load", timeout=10000)
    except Exception:
        pass
    try:
        await page.wait_for_load_state("networkidle", timeout=quiet_ms)
    except Exception:
        pass


async def crawl(page: Page, ctx: RunContext, monitor: PageMonitor, *, start: list[str], max_pages: int = 25,
                max_depth: int = 3, audits: list[str] | None = None, guessed: list[str] | None = None,
                click: bool = False, reliable: dict[str, str] | None = None) -> list[str]:
    """Visit pages reachable from ``start``. Returns the URLs visited, in order.

    With ``click``, the buttons, tabs, menus and dialogs of every page are also clicked through (engine.interact);
    addresses those clicks lead to join the queue.

    ``guessed`` are paths read from the project's code. They are only candidates: one that does not open is
    logged and skipped, never reported as a broken page, because the guess may be what is wrong. Two exceptions:
    a server error (5xx) is always reported, and ``reliable`` (path -> source, e.g. ``php artisan route:list``)
    names routes known to exist that need neither sign-in nor parameters: a 403/404 on them is reported too.
    """
    guesses = {url_key(ctx.resolve(path)) for path in guessed or []}
    reliable = {url_key(ctx.resolve(path)): source for path, source in (reliable or {}).items()}
    queue: deque[tuple[str, int]] = deque()
    queued: set[str] = set()
    link_from: dict[str, str] = {}  # url key -> the page whose link led to it (opened by clicking that link)
    here: set[str] = set()  # url keys linked from the page that is open: opened next, by a click, without a reload
    per_pattern: dict[str, int] = {}
    visited: list[str] = []

    def push(url: str, depth: int, source: str = "") -> None:
        key = url_key(url)
        if source and key not in queued:
            link_from.setdefault(key, source)
        if key in queued or not ctx.same_origin(url) or SKIP_LINK.search(url):
            return
        why = unsafe_url(url)
        if why:
            ctx.mark_untested(url, f"not opened: {why}")
            return
        if ctx.excluded(url):
            ctx.mark_untested(url, "excluded")
            return
        if not ctx.in_scope(url):
            return  # the agent asked for part of the project: nothing outside it is opened
        if not interact.within(ctx, url):
            return  # the crawl step was told to stay under one area
        pattern = url_pattern(url)
        if per_pattern.get(pattern, 0) >= MAX_PER_PATTERN:
            return
        per_pattern[pattern] = per_pattern.get(pattern, 0) + 1
        queued.add(key)
        queue.append((url, depth))

    for url in [*start, *(guessed or [])]:
        push(ctx.resolve(url), 0)

    retried: set[str] = set()  # addresses opened again after signing in
    landing_streak: tuple[str, int] = ("", 0)
    known_dead = set() if ctx.signed_in else {
        source for landing, sources in ctx.redirects.items() if auth.SIGNIN_PATH.search(urlsplit(landing).path)
        for source in sources
    }
    throttled_retry: set[str] = set()
    skipped_dead = 0
    first = True

    while queue and len(visited) < max_pages:
        await ctx.checkpoint()
        url, depth = _next(queue, here, max_pages - len(visited)) if human.click_links(ctx) else queue.popleft()
        guess = url_key(url) in guesses
        if url in known_dead and url_key(url) not in retried and not ctx.signed_in:
            skipped_dead += 1  # an earlier crawl of this run saw it end on the sign-in page: nothing new to learn
            continue
        if not first:
            await ctx.pause()
        first = False
        before = len(monitor.pending)  # findings after this mark come from this navigation
        ctx.event({"type": "page", "url": url, "index": len(visited) + 1, "queued": len(queue)})
        ctx.progress.step_part(len(visited) / max(1, min(max_pages, len(visited) + len(queue) + 1)))
        ctx.progressed()
        try:
            response, how = await human.open_page(page, ctx, url, source=link_from.get(url_key(url), ""))
        except Exception as exc:
            reason = str(exc).splitlines()[0][:300]
            if page.is_closed() or is_closed_error(exc):
                raise BrowserGone(f"the browser was closed while opening {url}; {len(queue)} queued pages were "
                                  "not tested") from None
            target = await _dead_redirect(page, ctx, url) if ctx.same_origin(url) else ""
            if target:
                # The app's own address redirects to a host that does not answer (a web server dropping the port).
                del monitor.pending[before:]
                monitor.quiet_origins.add(_origin(target))  # the browser's own failure for it says the same thing
                await ctx.add_issue(
                    "network", "medium", f"A redirect leads to an address that does not answer: {url[:100]}",
                    f"{url} redirects to {target}, where nothing answers ({reason}). The redirect probably uses the "
                    "wrong host or drops the port (for nginx: `absolute_redirect off;`, or `port_in_redirect` behind "
                    "a proxy). Visitors who open the first address get an error page.",
                    url=url, page=page, details={"redirect_to": target},
                    fingerprint=f"badredirect|{url.split('?')[0]}",
                )
                continue
            if guess:
                del monitor.pending[before:]
                ctx.log(f"skipped {url}: a path read from the code did not open ({reason})")
                ctx.mark_untested(url, "error: did not open")
                continue
            await ctx.add_issue(
                "network", "high", f"Page could not be opened: {url[:110]}",
                f"Navigation failed: {reason}", url=url, page=page,
                fingerprint=f"crawl|open|{url_key(url)}",
            )
            continue
        here = set()
        status = response.status if response else 0
        if how == "address" and status < 400:
            await _inert_link(page, ctx, url)
        if status == 429 and url_key(url) not in throttled_retry:
            throttled_retry.add(url_key(url))  # rate-limited: wait as asked, then open it once more
            del monitor.pending[before:]
            queue.appendleft((url, depth))
            continue
        if status == 429:
            # Still limited after waiting: the page was not seen, so nothing is concluded about it. Not a defect.
            ctx.mark_untested(url, "rate limited (HTTP 429 again after waiting as asked; raise the test "
                                   "environment's limit or set the pace to gentle)")
            del monitor.pending[before:]
            continue
        if status >= 500 and ctx.same_origin(url):
            # A crash is a defect wherever the address came from: a guessed path that the app routes and then
            # fails on is still a page that fails.
            await _server_error(page, ctx, monitor, before, url, response, status)
            if guess:
                continue
        elif guess and status >= 400:
            del monitor.pending[before:]
            if url_key(url) in reliable and status in (403, 404, 410):
                await ctx.add_issue(
                    "link", "medium", f"A route of the app answers HTTP {status}: {urlsplit(url).path}",
                    f"{url} is in the app's own route list ({reliable[url_key(url)]}), needs no sign-in and no "
                    f"parameters, yet it answers HTTP {status}. Either the route is broken or it is dead code.",
                    url=url, page=page, details={"status": status, "source": reliable[url_key(url)]},
                    fingerprint=f"route|{status}|{url_key(url)}",
                )
                ctx.sitemap.setdefault(url_key(url), {"url": url, "status": status, "depth": depth})
                continue
            ctx.log(f"skipped {url}: a path read from the code answers HTTP {status}")
            ctx.mark_untested(url, f"error: HTTP {status}")
            continue
        await settle(page)
        final = page.url
        await ctx.bar(page, step=f"page {len(visited) + 1}: {urlsplit(final).path or '/'}")
        redirected = url_key(final) != url_key(url)
        if redirected:
            landing = url_key(final)
            landing_streak = (landing, landing_streak[1] + 1) if landing_streak[0] == landing else (landing, 1)
            if landing_streak[1] == SAME_LANDING:
                _note_same_landing(ctx, landing, final)
        else:
            landing_streak = ("", 0)
        if ctx.same_origin(final) and status < 400:
            await overlays.handle(page, ctx)
        if redirected and ctx.same_origin(final):
            ctx.redirects.setdefault(url_key(final), set()).add(url)  # e.g. a protected page sending to sign-in
        if not ctx.same_origin(final):  # redirected away (e.g. to an external login)
            if redirected and not ctx.signed_in:
                ctx.log(f"{url} sent the browser to another site ({urlsplit(final).netloc}), probably to sign in; "
                        "signing in on another site is not automated, add sign-in steps for it", "warning")
            continue
        key = url_key(final)
        if status < 400 and not ctx.signing_in:
            signed = await _sign_in_if_asked(page, ctx, monitor, url, final, redirected, key, depth)
            if signed:
                # Every address that only showed the sign-in screen is opened again, now signed in.
                sources = ctx.redirects.pop(key, set()) | ({url} if redirected else set())
                for source in sorted(sources, reverse=True):
                    if url_key(source) in retried:
                        continue
                    retried.add(url_key(source))
                    queue.appendleft((source, depth))
                if not redirected and url_key(page.url) != key:
                    push(page.url, depth + 1)  # where the app took us after signing in
                continue
        if redirected and not ctx.signed_in and is_signin_page(ctx, final):
            # A protected address this identity may not open: it is not tested here (needs_signin), and the
            # sign-in page it led to is audited once per run, not once per protected address.
            ctx.mark_untested(url, "needs_signin" + (" (signed out; a role in signin.roles opens it)"
                                                     if ctx.spec is not None and ctx.spec.signin.roles else ""))
            ctx.private_paths.add(route_key(url))
            key = signin_key(final)
            if key in ctx.sitemap:
                del monitor.pending[before:]  # the same sign-in page again: nothing new
                continue
        if key in ctx.sitemap and final != url:
            continue  # a redirect to a page that was already covered
        entry: dict[str, Any] = ctx.sitemap.setdefault(key, {"url": final, "status": status, "depth": depth})
        entry.setdefault("opened", how)
        try:
            entry["title"] = (await page.title())[:120]
        except Exception:
            pass
        visited.append(final)

        if status < 400:
            try:
                forms = await page.evaluate(js.FORMS)
                entry["forms"] = [
                    {"submit": f["submit_text"], "fields": [x["name"] or x["label"] or x["type"] for x in f["fields"]]}
                    for f in forms
                ]
            except Exception as exc:
                entry["forms"] = None  # unknown, not "no form": the reason is kept for the coverage
                reason = str(exc).splitlines()[0][:120]
                ctx.log(f"the forms on {final} could not be read: {reason}", "warning")
                ctx.cover(final, "forms", "skipped", f"the forms on the page could not be read ({reason})")
            await human.scroll_page(page, ctx)
            await audit_page(page, ctx, audits)
            if click:
                await monitor.flush()
                await interact.explore_page(
                    page, ctx, monitor,
                    push=(lambda found, d=depth: push(found, d + 1)) if depth < max_depth else None,
                )
                while ctx.found_pages:
                    found_page = ctx.found_pages.pop(0)
                    if depth < max_depth:
                        push(found_page, depth + 1)
            if depth < max_depth:
                try:
                    links: list[str] = await page.evaluate(js.LINKS)
                except Exception:
                    links = []
                for link in links:
                    push(link, depth + 1, final)
                here = {url_key(link) for link in links}
        await monitor.flush()
        ctx.calm()
    if skipped_dead:
        ctx.log(f"skipped {skipped_dead} addresses that already ended on the sign-in page earlier in this run")
    for url, _depth in queue:  # the page limit was reached first
        ctx.mark_untested(url, "page_limit")
    return visited


def is_signin_page(ctx: RunContext, url: str) -> bool:
    """Is ``url`` the app's sign-in page (by its path, or the login_url the project file declares)?"""
    path = urlsplit(url).path
    if auth.SIGNIN_PATH.search(path):
        return True
    roles = ctx.spec.signin.roles.values() if ctx.spec is not None else []
    return any(role.login_url and urlsplit(ctx.resolve(role.login_url)).path == path for role in roles)


def signin_key(url: str) -> str:
    """One sitemap entry for the sign-in page, whatever ``redirect_to`` / ``reauth`` it was opened with."""
    parts = urlsplit(url)
    return url_key(f"{parts.scheme}://{parts.netloc}{parts.path}")


async def _sign_in_if_asked(page: Page, ctx: RunContext, monitor: PageMonitor, url: str, final: str,
                            redirected: bool, key: str, depth: int) -> bool:
    """When the page is a sign-in screen: audit it once, then sign in. ``True`` when now signed in.

    A page the app sent us to (a protected address) always triggers signing in. A sign-in page reached through a
    plain link only does when the details are already known: nobody is asked for a password just because the
    home page has a "Log in" link.
    """
    state = auth.auth_state(ctx)
    if state.skipped or state.failed:
        return False
    if ctx.signed_in and not redirected:
        return False  # the app shows its sign-in page to signed-in users too: nothing to do
    if not redirected and not state.values and not auth.SIGNIN_PATH.search(urlsplit(final).path):
        return False
    screen = await auth.detect(page, ctx, redirected=redirected)
    if screen is None:
        return False
    if not redirected and not all(state.values.get(k) for k in screen.kinds):
        return False
    if key not in ctx.sitemap:  # the sign-in page itself is tested once, like any page
        ctx.sitemap[key] = {"url": final, "status": 200, "depth": depth, "title": await _title(page), "forms": []}
        await audit_page(page, ctx, None)
        await monitor.flush()
    muted = monitor.muted
    monitor.muted = True  # requests made while signing in are not findings
    try:
        return await auth.ensure_signed_in(page, ctx, ctx.session, screen, verify=url if redirected else "")
    finally:
        monitor.muted = muted


def _next(queue: deque[tuple[str, int]], here: set[str], budget: int) -> tuple[str, int]:
    """The next page to open: one linked from the page that is open when there is one (it is opened by clicking
    that link, with no extra page load), otherwise the oldest in the queue.

    Only the first ``budget`` entries (those the page limit will reach anyway) are reordered, so preferring a link
    on screen changes the order pages are opened in, never which pages are tested."""
    if here:
        for index, (url, depth) in enumerate(queue):
            if index >= budget:
                break
            if url_key(url) in here:
                del queue[index]
                return url, depth
    return queue.popleft()


async def _inert_link(page: Page, ctx: RunContext, url: str) -> None:
    """A link to ``url`` did nothing when clicked, yet the address itself opens: visitors who click it are stuck."""
    key = url_key(url)
    for link in ctx.inert_links:
        if url_key(link["to"]) != key or link.get("reported"):
            continue
        link["reported"] = "1"
        label = f"“{link['text']}”" if link.get("text") else f"to {urlsplit(url).path or '/'}"
        await ctx.add_issue(
            "interaction", "medium", f"Link {label} does nothing when clicked",
            f"On {link['from']}, clicking the link {label} did not open {url} within "
            f"{human.LINK_WAIT_MS // 1000}s, but opening that address directly works. Visitors who click it stay "
            "where they are. Usually a click handler calls preventDefault() without navigating, or a router does not "
            "know this route.",
            url=link["from"], details={"link": url, "text": link.get("text", "")},
            fingerprint=f"interaction|inert-link|{url_key(link['from'])}|{key}",
        )


BODY_LINES = 12


async def _server_error(page: Page, ctx: RunContext, monitor: PageMonitor, before: int, url: str,
                        response: Any, status: int) -> None:
    """One issue for a page that answers 5xx, with the start of what the server sent back (the exception)."""
    excerpt = ""
    try:
        excerpt = _body_excerpt(await response.text())
    except Exception:
        pass
    final = response.url if response is not None else url
    # The monitor saw the same document response: keep only this, fuller, finding.
    monitor.pending[before:] = [
        f for f in monitor.pending[before:]
        if not (f.details.get("resource_type") == "document" and url_key(f.details.get("resource", "")) in
                (url_key(final), url_key(url)))
    ]
    path = urlsplit(url).path or "/"
    await ctx.add_issue(
        "network", "high", f"Page crashes with HTTP {status}: {path}",
        f"Opening {url} answers HTTP {status}: the server failed while building the page."
        + (f"\n\nFirst lines of the answer:\n{excerpt}" if excerpt else ""),
        url=url, page=page, details={"status": status, "body": excerpt},
        fingerprint=f"server-error|{url_key(url)}",
    )
    ctx.sitemap.setdefault(url_key(url), {"url": url, "status": status, "depth": 0})


def _body_excerpt(body: str) -> str:
    """The readable start of an error page: tags, scripts and styles removed, blank lines dropped."""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", body or "")
    text = re.sub(r"(?s)<[^>]+>", "\n", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&lt;", "<", re.sub(r"&gt;", ">", re.sub(r"&quot;", '"', re.sub(r"&#0?39;", "'", text))))
    text = re.sub(r"&amp;", "&", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join([line for line in lines if line][:BODY_LINES])[:1200]


async def _dead_redirect(page: Page, ctx: RunContext, url: str) -> str:
    """Where ``url`` redirects, when that is another host (the browser's failure was there, not here). Asked
    outside the page, so a service worker that follows redirects itself cannot hide it."""
    try:
        response = await page.context.request.get(url, timeout=8000, max_redirects=0)
    except Exception:
        return ""
    location = response.headers.get("location") or ""
    if not (300 <= response.status < 400 and location):
        return ""
    target = urljoin(url, location)
    return target if not ctx.same_origin(target) else ""


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


async def _title(page: Page) -> str:
    try:
        return (await page.title())[:120]
    except Exception:
        return ""


def _owner_role(ctx: RunContext) -> str:
    """The role every route belongs to: audits.api_access.owner, else the first declared role."""
    spec = ctx.spec
    if spec is None or not spec.signin.roles:
        return ""
    access = spec.audits.api_access
    owner = access.owner if not isinstance(access, bool) else ""
    return owner or next(iter(spec.signin.roles))


def _note_same_landing(ctx: RunContext, landing: str, final: str) -> None:
    """Several addresses in a row ended on the same page. When that page is the sign-in screen and the run is signed
    out, or signed in as a role that is not the routes' owner, the app is doing its job: a note, not a problem."""
    path = urlsplit(final).path or "/"
    role = ctx.role or ""
    owner = _owner_role(ctx)
    expected = bool(SIGNIN_PATH.search(path)) and (not ctx.signed_in or (role and owner and role != owner))
    who = f"the role “{role}”" if role and ctx.signed_in else "a visitor who is not signed in"
    if expected:
        ctx.notice(
            f"same-landing|{landing}|{role}", f"{SAME_LANDING}+ addresses sent {who} to {path}",
            f"{SAME_LANDING} addresses in a row sent {who} to {final}. That is the expected answer for pages "
            f"{who} may not open, so it is not a problem; their content was not tested as {who}.",
            url=final, level="info",
        )
        return
    ctx.notice(
        f"same-landing|{landing}", f"Many addresses end on the same page: {path}",
        f"{SAME_LANDING} addresses in a row were sent to {final}"
        + (f" even though LeanQA signed in{f' as “{role}”' if role else ''}" if ctx.signed_in else "")
        + ". LeanQA keeps going but cannot test their content. Usually the app needs a sign-in it "
        "did not get (check the sign-in details), or these routes need data or a role the test account "
        "does not have.", url=final,
    )
