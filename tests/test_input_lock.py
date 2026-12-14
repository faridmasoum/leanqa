"""The test window is watch-only while a run uses it: a person's input cannot disturb the test."""

from __future__ import annotations

from playwright.async_api import async_playwright

from leanqa.engine import inputlock
from leanqa.engine.browser import BrowserManager, watch_only

PAGE = """<!doctype html><button onclick="window.clicks=(window.clicks||0)+1">go</button><input id="field">
<div style="height:5000px"></div>"""


async def _wheel(cdp, page) -> int:
    """What a person's wheel would do: input that does not come from the engine's own actions."""
    before = await page.evaluate("window.scrollY")
    await cdp.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 20, "y": 20, "deltaX": 0, "deltaY": 400})
    await page.wait_for_timeout(300)
    return await page.evaluate("window.scrollY") - before


async def test_a_locked_tab_drops_outside_input_but_not_the_tests_own():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chromium", headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(PAGE)
            outside = await page.context.new_cdp_session(page)
            await inputlock.lock(page)
            assert inputlock.is_locked(page)
            # The engine still clicks, types, fills and scrolls.
            await page.click("button")
            await page.locator("button").click()
            await (await page.query_selector("button")).click()
            await page.locator("#field").fill("a")
            await page.keyboard.type("bc")
            await page.mouse.wheel(0, 300)
            await page.wait_for_timeout(inputlock.RELOCK_S * 1000 + 200)
            assert await page.evaluate("[window.clicks, document.querySelector('#field').value]") == [3, "abc"]
            assert await page.evaluate("window.scrollY") > 0
            # Anything else is dropped while locked...
            assert await _wheel(outside, page) == 0
            # ...and reaches the page while the run is paused, and after the run.
            inputlock.hold(page, True)
            await page.wait_for_timeout(100)
            assert not inputlock.is_locked(page)
            assert await _wheel(outside, page) > 0
            inputlock.hold(page, False)
            await page.wait_for_timeout(100)
            assert await _wheel(outside, page) == 0
            await inputlock.unlock(page)
            assert await _wheel(outside, page) > 0
        finally:
            await browser.close()


def test_only_a_window_a_person_can_see_is_locked(settings):
    assert watch_only(settings.model_copy(update={"headless": False}))
    assert not watch_only(settings.model_copy(update={"headless": False, "lock_input": False}))
    assert not watch_only(settings.model_copy(update={"headless": True}))
    assert watch_only(settings.model_copy(update={"headless": True, "cdp_url": "http://127.0.0.1:9222"}))


async def test_a_run_locks_its_tab_and_gives_it_back_at_the_end(settings):
    manager = BrowserManager(settings)
    try:
        for wanted in (True, False):
            session = await manager.open(settings=settings)
            session.lock_input = wanted
            page = await session.acquire_page()
            assert inputlock.is_locked(page) is wanted
            assert await session.acquire_page() is page and inputlock.is_locked(page) is wanted
            await session.close()
            assert not inputlock.is_locked(page)
    finally:
        await manager.shutdown()
