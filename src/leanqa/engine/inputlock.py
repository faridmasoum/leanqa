"""Watch-only test window: while a run uses a visible window, what a person does in its tab is dropped.

A person who scrolls, clicks or types in the window a test is using breaks that test. An overlay in the page cannot
stop this: it would catch the test's clicks too, and it would show in screenshots. The tab is locked in the browser
instead, with ``Input.setIgnoreInputEvents``: the page looks exactly the same, and the person's mouse, wheel,
keyboard and touch input do not reach it.

That command also drops the input Playwright sends, so the lock is lifted for exactly as long as the engine acts:
Playwright's input methods (clicks, typing, the mouse and keyboard, ...) are wrapped once, here, so every caller is
covered without knowing about the lock. It comes back a moment after the last action (``RELOCK_S``), so a mouse
path made of many small moves does not toggle it for every move.

A paused run gives the window back to the person (``hold``) until it resumes. The window is unlocked when the run
ends (``unlock``), so the project's window can be used between runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import AsyncIterator
from typing import Any

from playwright.async_api import CDPSession, ElementHandle, Frame, Keyboard, Locator, Mouse, Page, Touchscreen

RELOCK_S = 0.15

ACTIONS: dict[type, tuple[str, ...]] = {
    Page: ("click", "dblclick", "tap", "fill", "type", "press", "check", "uncheck", "set_checked", "hover",
           "drag_and_drop", "select_option"),
    Frame: ("click", "dblclick", "tap", "fill", "type", "press", "check", "uncheck", "set_checked", "hover",
            "drag_and_drop", "select_option"),
    Locator: ("click", "dblclick", "tap", "fill", "type", "press", "press_sequentially", "check", "uncheck",
              "set_checked", "hover", "drag_to", "select_option", "clear", "select_text"),
    ElementHandle: ("click", "dblclick", "tap", "fill", "type", "press", "check", "uncheck", "set_checked", "hover",
                    "select_option", "select_text"),
    Mouse: ("move", "down", "up", "click", "dblclick", "wheel"),
    Keyboard: ("down", "up", "press", "type", "insert_text"),
    Touchscreen: ("tap",),
}


class PageLock:
    """The lock of one tab. ``wanted``: the run keeps the tab watch-only; ``held``: paused, the person has it."""

    def __init__(self, page: Page, cdp: CDPSession):
        self.page = page
        self.cdp = cdp
        self.wanted = True
        self.held = False
        self.acting = 0
        self.ignoring: bool | None = None  # what the browser was last told
        self._relock: asyncio.TimerHandle | None = None
        self._order = asyncio.Lock()

    @property
    def locked(self) -> bool:
        return self.wanted and not self.held

    async def apply(self) -> None:
        """Tell the browser what the tab should do now: drop the person's input, or not."""
        async with self._order:
            ignore = self.locked and self.acting == 0
            if ignore == self.ignoring:
                return
            try:
                await self.cdp.send("Input.setIgnoreInputEvents", {"ignore": ignore})
                self.ignoring = ignore
            except Exception:
                self.ignoring = None

    def _cancel_relock(self) -> None:
        if self._relock is not None:
            self._relock.cancel()
            self._relock = None

    def _schedule_relock(self) -> None:
        self._cancel_relock()
        loop = asyncio.get_running_loop()
        self._relock = loop.call_later(RELOCK_S, lambda: _spawn(self.apply()))

    @contextlib.asynccontextmanager
    async def act(self) -> AsyncIterator[None]:
        self.acting += 1
        self._cancel_relock()
        try:
            await self.apply()
            yield
        finally:
            self.acting -= 1
            if self.acting == 0:
                self._schedule_relock()


_locks: dict[int, PageLock] = {}  # id(page) -> its lock
_devices: dict[int, int] = {}  # id(page.mouse / keyboard / touchscreen) -> id(page)
_patched = False


async def lock(page: Page) -> None:
    """Make ``page`` watch-only until ``unlock``. Nothing happens when the browser does not allow it."""
    current = _locks.get(id(page))
    if current is not None and current.page is page:
        current.wanted = True
        await current.apply()
        return
    try:
        cdp = await page.context.new_cdp_session(page)
    except Exception:
        return
    _patch()
    entry = PageLock(page, cdp)
    _locks[id(page)] = entry
    for device in (page.mouse, page.keyboard, page.touchscreen):
        _devices[id(device)] = id(page)
    page.once("close", lambda _p: _forget(id(page)))
    await entry.apply()


async def unlock(page: Page | None) -> None:
    """Give the tab back to the person for good (the run is over)."""
    entry = _locks.pop(id(page), None) if page is not None else None
    if entry is None:
        return
    entry._cancel_relock()
    entry.wanted = False
    await entry.apply()
    with contextlib.suppress(Exception):
        await entry.cdp.detach()
    for device_id in [d for d, p in _devices.items() if p == id(page)]:
        _devices.pop(device_id, None)


def hold(page: Page | None, held: bool) -> None:
    """From synchronous code (pause, resume): the person may use the tab while the run is paused."""
    entry = _locks.get(id(page)) if page is not None else None
    if entry is None:
        return
    entry.held = held
    _spawn(entry.apply())


def is_locked(page: Page | None) -> bool:
    entry = _locks.get(id(page)) if page is not None else None
    return entry is not None and entry.locked


def _forget(page_id: int) -> None:
    entry = _locks.pop(page_id, None)
    if entry is not None:
        entry._cancel_relock()
    for device_id in [d for d, p in _devices.items() if p == page_id]:
        _devices.pop(device_id, None)


def _spawn(coro: Any) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)


def _owners(target: Any) -> list[PageLock]:
    """The locks an action on ``target`` must lift: its tab's, or every one when its tab is not known at once."""
    if not _locks:
        return []
    page_id: int | None = None
    if isinstance(target, Page):
        page_id = id(target)
    elif isinstance(target, (Frame, Locator)):
        with contextlib.suppress(Exception):
            page_id = id(target.page)
    elif isinstance(target, (Mouse, Keyboard, Touchscreen)):
        page_id = _devices.get(id(target))
        if page_id is None:
            return []  # a tab that is not locked
    if page_id is None:  # an element handle: its tab is only known asynchronously; lift every lock briefly
        return list(_locks.values())
    entry = _locks.get(page_id)
    return [entry] if entry is not None else []


def _wrap(method: Any) -> Any:
    @functools.wraps(method)
    async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        owners = _owners(self)
        if not owners:
            return await method(self, *args, **kwargs)
        async with contextlib.AsyncExitStack() as stack:
            for entry in owners:
                await stack.enter_async_context(entry.act())
            return await method(self, *args, **kwargs)

    wrapper.__leanqa_input_lock__ = True  # type: ignore[attr-defined]
    return wrapper


def _patch() -> None:
    global _patched
    if _patched:
        return
    for cls, names in ACTIONS.items():
        for name in names:
            method = getattr(cls, name, None)
            if method is None or getattr(method, "__leanqa_input_lock__", False):
                continue
            setattr(cls, name, _wrap(method))
    _patched = True
