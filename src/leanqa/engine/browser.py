"""Browser lifecycle.

One browser window per project with one working tab, reused by every scenario and every run, so a run never opens window after
window or pulls the person's focus with new tabs. Three modes:

* a visible window (or the extension enabled) -> one window per project, with its own persistent profile (and the
                                 companion extension side-loaded). It is launched on the project's first run and stays
                                 open between runs; runs of the same project take turns using it.
* ``LEANQA_CDP_URL`` set       -> attach to an already running Chrome/Chromium, one context per project, kept.
* hidden, without extension    -> one hidden Chromium kept open between runs, one isolated context per run (also
                                 used for video recording, so it never adds a visible window).

Within a run, every scenario uses the same tab: it is cleaned between scenarios instead of being replaced.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import Browser, BrowserContext, CDPSession, Page, Playwright, async_playwright

from ..config import Settings
from ..scenarios.model import VIEWPORTS
from . import inputlock, js

EXTENSION_DIR = Path(__file__).resolve().parent.parent / "extension"

# Everything a page could ask for is granted up front so tests never stall on a permission bubble.
BROWSER_PERMISSIONS = (
    "geolocation", "notifications", "camera", "microphone", "clipboard-read", "clipboard-write",
    "midi", "background-sync", "accelerometer", "gyroscope", "magnetometer", "payment-handler",
    "storage-access", "local-fonts",
)
LAUNCH_ARGS = [
    "--use-fake-ui-for-media-stream",
    "--use-fake-device-for-media-stream",
    "--disable-features=Translate,MediaRouter",
    "--no-first-run",
    "--no-default-browser-check",
]
WINDOW_CHROME_PX = 87  # tab strip and address bar above the page, so the window opens at the viewport's size
# Storage the test cannot put back once cleared: kept while the run is signed in, or the session may go with it.
RESETTABLE_SIGNED_IN = "local_storage,websql,file_systems,shader_cache"
OLD_PROFILE_S = 12 * 3600

# Runs before the page's own scripts. Fills keys that are missing, and keys an earlier LeanQA snapshot filled in
# this document (so the newest snapshot wins); values the app wrote itself are left alone.
# The marker cookie ties the script to one signed-in session: after a switch to another role, older scripts (which
# cannot be removed from a context) see a different generation and do nothing.
_KEEP_STORAGE = """((stores, gen) => { try {
  if (gen && !document.cookie.split('; ').includes('__leanqa_keep=' + gen)) return;
  const filled = (window.__leanqaFilled = window.__leanqaFilled || { local: new Set(), session: new Set() });
  const s = stores[location.origin]; if (!s) return;
  for (const [area, items] of [['local', s.local || {}], ['session', s.session || {}]]) {
    const store = area === 'local' ? localStorage : sessionStorage;
    for (const [k, v] of Object.entries(items)) {
      if (store.getItem(k) === null || filled[area].has(k)) { store.setItem(k, v); filled[area].add(k); }
    }
  }
} catch (e) {} })"""


def _only_known(state: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    """``state`` with only the storage keys ``known`` has (per origin; cookies are kept whole)."""
    keys = {item["origin"]: {i["name"] for i in item.get("localStorage", [])} for item in known.get("origins", [])}
    origins = [{**item, "localStorage": [i for i in item.get("localStorage", []) if i["name"] in keys[item["origin"]]]}
               for item in state.get("origins", []) if item.get("origin") in keys]
    session_keys = {o: set(items) for o, items in (known.get("session_storage") or {}).items()}
    session = {o: {k: v for k, v in items.items() if k in session_keys.get(o, set())}
               for o, items in (state.get("session_storage") or {}).items()}
    return {**state, "origins": origins, "session_storage": {o: i for o, i in session.items() if i}}


def watch_only(settings: Settings) -> bool:
    """Whether a run keeps its window watch-only: only a window a person can see and touch is locked."""
    return settings.lock_input and (bool(settings.cdp_url) or not settings.headless)


def extension_available() -> bool:
    return (EXTENSION_DIR / "manifest.json").is_file()


@dataclass
class BrowserSession:
    """What one run uses: a context and its single working tab."""

    context: BrowserContext
    manager: BrowserManager
    profile_dir: Path | None = None  # a temporary profile to delete when the session ends
    owns_context: bool = True  # False for the shared persistent window: it outlives the run
    with_extension: bool = False
    saved_state: dict[str, Any] | None = None  # cookies, localStorage and sessionStorage after signing in
    locale: str | None = None
    timezone: str | None = None
    page: Page | None = None
    popups: list[str] = field(default_factory=list)  # addresses of tabs the app opened, closed right away
    _emulation: CDPSession | None = None
    _listening: bool = False
    _keep_gen: int = 1
    _keep_origins: set[str] = field(default_factory=set)
    window: SharedWindow | None = None  # the project's kept window, when this session runs in it
    carried: bool = False  # the tab still shows the page the previous piece of work left (release_page(blank=False))
    lock_input: bool = False  # keep the working tab watch-only while the run uses it (engine.inputlock)
    _opening: bool = False  # the session is opening its own new working tab: not a tab the app opened

    # --- the working tab --------------------------------------------------
    async def acquire_page(self, viewport: str = "desktop") -> Page:
        """The run's one tab, ready for the next piece of work. Created only when there is none yet."""
        if self.page is None or self.page.is_closed():
            self.page = None
            self._emulation = None
            reusable = [p for p in self.context.pages if not p.is_closed()]
            self.page = reusable[0] if reusable else await self.context.new_page()
            for extra in reusable[1:]:
                await _close_quietly(extra)
            await self._emulate()
        if self.lock_input:
            await inputlock.lock(self.page)
        if not self._listening:
            self.context.on("page", self._on_new_tab)
            self._listening = True
        await self.page.set_viewport_size(VIEWPORTS[viewport])  # type: ignore[arg-type]
        return self.page

    async def new_page(self, viewport: str = "desktop") -> Page:
        """Kept for callers of the old API: returns the working tab."""
        return await self.acquire_page(viewport)

    async def release_page(self, page: Page | None = None, *, blank: bool = True) -> None:
        """Leave the tab free of routes, and blank, so the next piece of work starts clean. ``blank=False`` keeps
        the page on screen when the next piece of work opens a page anyway: no white flash in between."""
        page = page or self.page
        if page is None or page.is_closed():
            return
        try:
            await page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        self.carried = not blank
        if not blank:
            return
        try:
            await page.goto("about:blank", wait_until="commit", timeout=5000)
        except Exception:
            pass

    async def show_idle(self) -> None:
        """Between runs the window shows which project it belongs to, not a blank page."""
        page = self.page
        if page is None or page.is_closed():
            return
        import html

        name = html.escape((self.window.name if self.window else "") or "this project")
        try:
            await page.set_content(IDLE_PAGE.format(name=name), timeout=3000)
        except Exception:
            pass

    def _on_new_tab(self, page: Page) -> None:
        """A tab the app opened (``target=_blank``, ``window.open``): note where it went and close it, so the
        person's screen does not fill up with tabs and the test keeps working in its own tab."""
        if page is self.page or self._opening:
            return
        asyncio.ensure_future(self._close_new_tab(page))

    async def _close_new_tab(self, page: Page) -> None:
        try:
            await page.wait_for_load_state("commit", timeout=3000)
        except Exception:
            pass
        if page.url and page.url != "about:blank" and len(self.popups) < 50:
            self.popups.append(page.url)
        await _close_quietly(page)

    async def _emulate(self) -> None:
        """Locale and time zone for a shared window, where they cannot be set per context."""
        if self.owns_context or not (self.locale or self.timezone) or self.page is None:
            return
        try:
            self._emulation = await self.context.new_cdp_session(self.page)
            if self.locale:
                await self._emulation.send("Emulation.setLocaleOverride", {"locale": self.locale})
            if self.timezone:
                await self._emulation.send("Emulation.setTimezoneOverride", {"timezoneId": self.timezone})
        except Exception:
            pass

    async def alive(self) -> bool:
        """Is the browser still there? Asked without opening anything."""
        try:
            await self.context.cookies()
        except Exception:
            return False
        return True

    # --- session (signed-in state) ----------------------------------------
    async def remember_state(self, *, known_only: bool = False) -> None:
        """Keep the signed-in session so every scenario starts signed in without signing in again.
        ``known_only`` (after a scenario): the newest values of the keys kept at sign-in (a rotated token), but no
        key a scenario added (a chat widget's conversation), so the next scenario does not start inside it."""
        state: dict[str, Any] = await self.context.storage_state()  # type: ignore[assignment]
        session_store: dict[str, dict[str, str]] = {}
        if self.page is not None and not self.page.is_closed() and self.page.url.startswith("http"):
            try:
                origin, items = await self.page.evaluate(
                    "() => [location.origin, Object.fromEntries(Object.entries(sessionStorage))]")
                if items:
                    session_store[origin] = items
            except Exception:
                pass
        state["session_storage"] = session_store
        if known_only and self.saved_state:
            state = _only_known(state, self.saved_state)
        self.saved_state = state
        await self._keep_storage(state)

    async def restore_state(self, state: dict[str, Any]) -> None:
        """Carry a signed-in session over to a new browser (after the previous one was closed)."""
        try:
            if state.get("cookies"):
                await self.context.add_cookies(state["cookies"])  # type: ignore[arg-type]
        except Exception:
            pass
        await self._keep_storage(state)
        self.saved_state = state

    async def fresh_start(self, origin: str = "") -> None:
        """A clean start for one scenario (fresh: true): a new tab (sessionStorage belongs to it) and no storage on
        any origin the run stored something on. A signed-in run keeps its session: its cookies come back and the
        keys kept at sign-in are filled in again."""
        origins = {origin} if origin else set()
        try:
            state: dict[str, Any] = await self.context.storage_state()  # type: ignore[assignment]
            origins |= {item["origin"] for item in state.get("origins", []) if item.get("origin", "").startswith("http")}
        except Exception:
            pass
        await self._fresh_tab()
        for each in sorted(origins):
            await self.reset_state(each)

    async def _keep_storage(self, state: dict[str, Any]) -> None:
        stores: dict[str, dict[str, dict[str, str]]] = {}
        for item in state.get("origins", []):
            local = {i["name"]: i["value"] for i in item.get("localStorage", [])}
            if local:
                stores.setdefault(item["origin"], {})["local"] = local
        for origin, items in (state.get("session_storage") or {}).items():
            stores.setdefault(origin, {})["session"] = items
        if stores:
            await self.context.add_init_script(f"{_KEEP_STORAGE}({json.dumps(stores)}, {self._keep_gen})")
            self._keep_origins.update(stores)
            await self._mark_keep()

    async def _mark_keep(self) -> None:
        if not self._keep_origins:
            return
        try:
            await self.context.add_cookies([{"name": "__leanqa_keep", "value": str(self._keep_gen), "url": origin}
                                            for origin in self._keep_origins])  # type: ignore[arg-type]
        except Exception:
            pass

    async def forget_state(self, origin: str = "") -> None:
        """Sign out completely (before signing in as another role): no saved session, no cookies, no storage, on
        every origin the run stored something on (an SPA and its API often live on different ports), and a fresh
        tab, because sessionStorage belongs to the tab and nothing else clears it."""
        self.saved_state = None
        self._keep_gen += 1
        self._keep_origins.clear()
        origins = {origin} if origin else set()
        try:
            state: dict[str, Any] = await self.context.storage_state()  # type: ignore[assignment]
            origins |= {item["origin"] for item in state.get("origins", []) if item.get("origin", "").startswith("http")}
        except Exception:
            pass
        await self._fresh_tab()
        for each in sorted(origins - {origin}):
            await self.reset_state(each)
        await self.reset_state(origin)

    async def _fresh_tab(self) -> None:
        """Replace the working tab with a new one (the new one opens first, so a shared window never closes)."""
        old = self.page
        if old is None or old.is_closed():
            return
        self._opening = True
        try:
            fresh = await self.context.new_page()
        except Exception:
            return
        finally:
            self._opening = False
        self.page, self._emulation, self.carried = fresh, None, False
        await _close_quietly(old)
        await self._emulate()

    async def reset_state(self, origin: str) -> None:
        """Forget cookies and storage so scenarios do not leak into each other. A signed-in run keeps what cannot
        be put back (IndexedDB, service workers, caches), then gets its saved cookies again."""
        try:
            await self.context.clear_cookies()
            if origin:
                page = await self.acquire_page()
                cdp = await self.context.new_cdp_session(page)
                kinds = RESETTABLE_SIGNED_IN if self.saved_state else "all"
                await cdp.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": kinds})
                try:  # sessionStorage is the tab's: "all" above does not reach it
                    await cdp.send("DOMStorage.enable")
                    await cdp.send("DOMStorage.clear", {"storageId": {"securityOrigin": origin,
                                                                      "isLocalStorage": False}})
                except Exception:
                    pass
                await cdp.detach()
        except Exception:
            pass
        if self.saved_state and self.saved_state.get("cookies"):
            try:
                await self.context.add_cookies(self.saved_state["cookies"])  # type: ignore[arg-type]
            except Exception:
                pass
        if self.saved_state:
            await self._mark_keep()

    async def close(self) -> None:
        await inputlock.unlock(self.page)  # the run is over: the window is the person's again
        try:
            self.context.remove_listener("page", self._on_new_tab)
        except Exception:
            pass
        if self._emulation is not None:
            try:
                await self._emulation.detach()
            except Exception:
                pass
        if self.owns_context:
            try:
                await self.context.close()
            except Exception:
                pass
            if self.profile_dir:
                shutil.rmtree(self.profile_dir, ignore_errors=True)
        else:
            # The project's window stays open for its next run: clean it and leave one tab that says what it is.
            try:
                await self.context.clear_cookies()
            except Exception:
                pass
            await self.release_page()
            await self.show_idle()
            for extra in [p for p in self.context.pages if p is not self.page]:
                await _close_quietly(extra)
        await self.manager._released(self)


async def _close_quietly(page: Page) -> None:
    try:
        await page.close()
    except Exception:
        pass


IDLE_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>LeanQA · {name}</title>
<style>html,body{{height:100%;margin:0}}body{{display:grid;place-items:center;background:#0f172a;color:#e2e8f0;
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}}main{{max-width:460px;padding:24px;text-align:center}}
b{{color:#93c5fd}}small{{color:#94a3b8}}</style></head><body><main>
<p><b>LeanQA</b> test window for <b>{name}</b></p>
<p>Waiting for the next run. This window is reused by every test of this project.</p>
<small>Closing it is fine: the next run opens it again.</small></main></body></html>"""
MAX_WINDOWS = 4  # projects with an open window at once; the one idle the longest is closed beyond this


@dataclass
class SharedWindow:
    """One project's browser window: launched once, kept open between runs, used by one run at a time."""

    project_id: str
    name: str = ""
    context: BrowserContext | None = None
    key: tuple[Any, ...] | None = None
    profile: Path | None = None  # set when a temporary profile had to be used
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)
    owner: int | None = None
    used_at: float = 0.0
    idle_close: asyncio.TimerHandle | None = None  # closes the window when no run used it for window_idle_s


class BrowserManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._playwright: Playwright | None = None
        self._browsers: dict[str, Browser] = {}  # "headed" / "headless" / "cdp" -> a browser kept between runs
        self._lock = asyncio.Lock()  # launch and bookkeeping
        self._sessions: set[int] = set()
        # One window per project (keyed by project id), each used by one run at a time.
        self._windows: dict[str, SharedWindow] = {}
        self.launches = 0  # how many browser processes or windows this manager started (for tests and logs)

    async def _pw(self) -> Playwright:
        if self._playwright is None:
            self._playwright = await async_playwright().start()
        return self._playwright

    def window(self, project_id: str) -> SharedWindow | None:
        return self._windows.get(project_id or "main")

    async def open(self, *, settings: Settings | None = None, locale: str | None = None, timezone: str | None = None,
                   video_dir: Path | None = None, on_wait: Callable[[str], None] | None = None,
                   project_id: str = "", project_name: str = "") -> BrowserSession:
        settings = settings or self.settings
        # A window people can see is always the project's own window, kept between runs (never one per run).
        # Recording a video needs a fresh context: that one runs hidden, so it never adds a visible window.
        if video_dir is None and (settings.cdp_url or not settings.headless or self._use_extension(settings)):
            return await self._open_shared(settings, locale, timezone, on_wait, project_id, project_name)
        if video_dir is not None and not settings.headless and on_wait:
            on_wait("recording a video needs its own browser context; it runs hidden, next to the project's window")

        options: dict[str, Any] = {"viewport": VIEWPORTS["desktop"], "ignore_https_errors": True,
                                   "accept_downloads": True}
        if locale:
            options["locale"] = locale
        if timezone:
            options["timezone_id"] = timezone
        if video_dir:
            options["record_video_dir"] = str(video_dir)
        async with self._lock:
            browser = await self._browser(settings, headless=True)
            context = await browser.new_context(**options)
            session = BrowserSession(context, self, locale=locale, timezone=timezone)
            self._sessions.add(id(session))
        await self._prepare(context, settings)
        return session

    def _use_extension(self, settings: Settings) -> bool:
        return settings.extension and extension_available() and not settings.cdp_url

    async def _browser(self, settings: Settings, *, headless: bool) -> Browser:
        name = "cdp" if settings.cdp_url else ("headless" if headless else "headed")
        browser = self._browsers.get(name)
        if browser is None or not browser.is_connected():
            pw = await self._pw()
            if settings.cdp_url:
                browser = await pw.chromium.connect_over_cdp(settings.cdp_url)
            else:
                browser = await pw.chromium.launch(channel="chromium", headless=headless,
                                                   slow_mo=settings.slow_mo_ms or None, args=LAUNCH_ARGS)
                self.launches += 1
            self._browsers[name] = browser
        return browser

    async def _open_shared(self, settings: Settings, locale: str | None, timezone: str | None,
                           on_wait: Callable[[str], None] | None, project_id: str, project_name: str) -> BrowserSession:
        key_id = project_id or "main"
        async with self._lock:
            window = self._windows.get(key_id)
            if window is None:
                window = self._windows[key_id] = SharedWindow(key_id, project_name)
            window.name = project_name or window.name
        if window.turn.locked() and on_wait:
            on_wait("waiting for this project's browser window: another run of the project is using it")
        await window.turn.acquire()
        try:
            async with self._lock:
                key = (settings.headless, settings.slow_mo_ms, self._use_extension(settings), settings.cdp_url)
                if window.context is not None and (window.key != key or not await _context_usable(window.context)):
                    await self._close_window(window)
                if window.context is None:
                    await self._close_idle_windows(keep=window)
                    window.context = await self._launch_window(settings, window)
                    window.key = key
                session = BrowserSession(window.context, self, owns_context=False,
                                         with_extension=self._use_extension(settings), locale=locale,
                                         timezone=timezone, window=window,
                                         lock_input=watch_only(settings))
                self._sessions.add(id(session))
                window.owner = id(session)
                if window.idle_close is not None:  # in use again: not closed for being idle
                    window.idle_close.cancel()
                    window.idle_close = None
                window.used_at = time.time()
            window.context.set_default_timeout(settings.step_timeout_ms)
            window.context.set_default_navigation_timeout(settings.nav_timeout_ms)
            return session
        except BaseException:
            window.turn.release()
            raise

    async def _launch_window(self, settings: Settings, window: SharedWindow) -> BrowserContext:
        if settings.cdp_url:
            # Someone else's Chrome: one context (window) per project in it, kept between runs.
            browser = await self._browser(settings, headless=settings.headless)
            context = await browser.new_context(viewport=VIEWPORTS["desktop"], ignore_https_errors=True,  # type: ignore[arg-type]
                                                accept_downloads=True)
            self.launches += 1
        else:
            context = await self._launch_persistent(settings, window)
        context.on("close", lambda _c: self._forget_window(window, context))
        await self._prepare(context, settings)
        for extra in context.pages[1:]:
            await _close_quietly(extra)
        return context

    async def _launch_persistent(self, settings: Settings, window: SharedWindow) -> BrowserContext:
        pw = await self._pw()
        settings.profiles_dir.mkdir(parents=True, exist_ok=True)
        _remove_old_profiles(settings.profiles_dir)
        args = [*LAUNCH_ARGS]
        if not settings.headless:
            # Open the window at its final size: otherwise Chrome opens at its own size and is resized a moment
            # later, which makes the page jump.
            size = VIEWPORTS["desktop"]
            args += [f"--window-size={size['width']},{size['height'] + WINDOW_CHROME_PX}", "--window-position=40,40"]
        if self._use_extension(settings):
            args += [f"--disable-extensions-except={EXTENSION_DIR}", f"--load-extension={EXTENSION_DIR}"]
        options: dict[str, Any] = {
            "channel": "chromium", "headless": settings.headless, "slow_mo": settings.slow_mo_ms or None,
            "viewport": VIEWPORTS["desktop"], "ignore_https_errors": True, "accept_downloads": True, "args": args,
        }
        window.profile = None
        folder = "main" if window.project_id == "main" else f"project-{window.project_id}"
        try:
            context = await pw.chromium.launch_persistent_context(str(settings.profiles_dir / folder), **options)
        except Exception:
            # The profile is in use (another LeanQA process) or damaged: use a temporary one for this process.
            window.profile = Path(tempfile.mkdtemp(prefix="run-", dir=settings.profiles_dir))
            context = await pw.chromium.launch_persistent_context(str(window.profile), **options)
        self.launches += 1
        return context

    def _forget_window(self, window: SharedWindow, context: BrowserContext) -> None:
        if window.context is context:
            window.context = None  # closed by a person or a crash: the project's next run opens it again

    async def _close_window(self, window: SharedWindow) -> None:
        context, window.context = window.context, None
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if window.profile:
            shutil.rmtree(window.profile, ignore_errors=True)
            window.profile = None

    async def _close_idle_windows(self, keep: SharedWindow) -> None:
        """Beyond MAX_WINDOWS open windows, close those of projects idle the longest (never one in use)."""
        open_windows = [w for w in self._windows.values() if w.context is not None and w is not keep]
        idle = sorted((w for w in open_windows if not w.turn.locked()), key=lambda w: w.used_at)
        while idle and len(open_windows) + 1 > MAX_WINDOWS:
            oldest = idle.pop(0)
            await self._close_window(oldest)
            open_windows.remove(oldest)

    async def _prepare(self, context: BrowserContext, settings: Settings) -> None:
        context.set_default_timeout(settings.step_timeout_ms)
        context.set_default_navigation_timeout(settings.nav_timeout_ms)
        await context.add_init_script(js.HELPERS)
        await self._grant_all(context)

    _supported_permissions: list[str] | None = None

    async def _grant_all(self, context: BrowserContext) -> None:
        """Grant every permission this Chromium build knows. A grant call replaces the previous one,
        so the supported names are probed once and then granted together."""
        if self._supported_permissions is None:
            supported = []
            for permission in BROWSER_PERMISSIONS:
                try:
                    await context.grant_permissions([permission])
                    supported.append(permission)
                except Exception:
                    continue
            self._supported_permissions = supported
        try:
            await context.grant_permissions(self._supported_permissions)
        except Exception:
            pass

    async def _released(self, session: BrowserSession) -> None:
        async with self._lock:
            self._sessions.discard(id(session))
            window = session.window
            if window is not None and window.owner == id(session):
                window.owner = None
                window.used_at = time.time()
                window.turn.release()
                self._close_when_idle(window)
        # The window stays open for the project's next run, until it is idle for window_idle_s (or shutdown).

    def _close_when_idle(self, window: SharedWindow) -> None:
        idle_s = int(getattr(self.settings, "window_idle_s", 0) or 0)
        if window.idle_close is not None:
            window.idle_close.cancel()
            window.idle_close = None
        if idle_s <= 0:
            return
        used_at = window.used_at

        def fire() -> None:
            window.idle_close = None
            if window.context is None or window.owner is not None or window.used_at != used_at:
                return  # a run took it again
            asyncio.ensure_future(self._close_idle(window, used_at, idle_s))

        window.idle_close = asyncio.get_running_loop().call_later(idle_s, fire)

    async def _close_idle(self, window: SharedWindow, used_at: float, idle_s: int) -> None:
        async with self._lock:
            if window.context is None or window.owner is not None or window.used_at != used_at:
                return
            from .. import serverlock

            serverlock.log(self.settings.home, f"browser: closed the test window of project {window.project_id}: no "
                           f"run used it for {idle_s}s (window_idle_s)")
            await self._close_window(window)

    async def shutdown(self) -> None:
        async with self._lock:
            for window in list(self._windows.values()):
                await self._close_window(window)
            self._windows.clear()
            for browser in list(self._browsers.values()):
                try:
                    await browser.close()
                except Exception:
                    pass
            self._browsers.clear()
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None


async def _context_usable(context: BrowserContext) -> bool:
    """Is a kept window still there? A persistent context has no browser object to ask, so it is asked directly."""
    if not _context_alive(context):
        return False
    try:
        await asyncio.wait_for(context.cookies(), 3)
    except Exception:
        return False
    return True


def _context_alive(context: BrowserContext) -> bool:
    try:
        browser = context.browser
        return browser is None or browser.is_connected()
    except Exception:
        return False


def _remove_old_profiles(folder: Path) -> None:
    """Temporary profiles left by older versions or crashed runs."""
    now = time.time()
    for path in folder.glob("run-*"):
        try:
            if now - path.stat().st_mtime > OLD_PROFILE_S:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue
