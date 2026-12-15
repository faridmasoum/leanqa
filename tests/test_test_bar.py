"""The "LeanQA is testing" bar (extension/hud.js): shows progress, never catches the test's own clicks, and its
buttons work for a person."""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import async_playwright

HUD = Path(__file__).resolve().parent.parent / "src" / "leanqa" / "extension" / "hud.js"
PAGE = """<!doctype html><html><body style="margin:0;height:100vh">
<button id="under" style="position:fixed;bottom:4px;right:40px;width:200px;height:24px"
  onclick="window.clicked=(window.clicked||0)+1">under the bar</button></body></html>"""


async def _page(pw):
    browser = await pw.chromium.launch(channel="chromium", headless=True)
    page = await browser.new_page(viewport={"width": 1000, "height": 600})
    await page.set_content(PAGE)
    await page.add_script_tag(path=str(HUD))
    await page.evaluate("""() => { window.controls = [];
        LeanQAHud.setControlHandler((c) => window.controls.push(c)); }""")
    return browser, page


async def test_the_bar_shows_progress_and_lets_test_clicks_through():
    async with async_playwright() as pw:
        browser, page = await _page(pw)
        try:
            state = await page.evaluate("""() => LeanQAHud.update({run: 'abc123def456', api: 'http://127.0.0.1:7878',
                scenario: 'Checkout', step: 'click “Pay”', index: 3, total: 8, status: 'running', percent: 42,
                scenario_index: 2, scenario_total: 5, eta_s: 80})""")
            assert state["percent"] == 42 and not state["hidden"]
            assert await page.locator("leanqa-hud").count() == 1
            # The test clicks a button that sits under the bar's buttons: the click reaches it.
            await page.click("#under", timeout=3000)
            assert await page.evaluate("window.clicked") == 1
            assert await page.evaluate("window.controls") == []
            # A message with progress only keeps the scenario and step.
            state = await page.evaluate("() => LeanQAHud.update({run: 'abc123def456', percent: 50})")
            assert state["scenario"] == "Checkout" and state["percent"] == 50 and state["status"] == "running"
        finally:
            await browser.close()


async def test_a_person_can_pause_from_the_bar():
    async with async_playwright() as pw:
        browser, page = await _page(pw)
        try:
            await page.evaluate("""() => LeanQAHud.update({run: 'abc123def456', api: 'http://127.0.0.1:7878',
                scenario: 'Checkout', status: 'running', percent: 10})""")
            # A person moves the mouse along the bar for a moment: the buttons arm.
            for x in range(600, 1000, 40):
                await page.mouse.move(x, 588)
                await page.wait_for_timeout(30)
            box = await page.evaluate("""() => { const host = document.querySelector('leanqa-hud');
                const r = host.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, right: r.right}; }""")
            assert box["bottom"] == 600
            # Pause is the first button: find it by scanning the bar's right side for the first control.
            # (Gaps between the buttons let clicks through to the page; the button itself takes its click.)
            clicked = False
            for x in range(int(box["right"]) - 300, int(box["right"]) - 5, 6):
                before = await page.evaluate("window.clicked || 0")
                await page.mouse.move(x, 588)
                await page.mouse.down()
                await page.mouse.up()
                if await page.evaluate("window.controls.length"):
                    clicked = True
                    assert await page.evaluate("window.clicked || 0") == before  # not also a click on the page
                    break
            assert clicked
            controls = await page.evaluate("window.controls")
            assert controls[0] == {"action": "pause", "run": "abc123def456", "api": "http://127.0.0.1:7878"}
        finally:
            await browser.close()


async def test_hidden_bar_is_not_in_the_page_and_stays_hidden_for_the_run():
    async with async_playwright() as pw:
        browser, page = await _page(pw)
        try:
            await page.evaluate("""() => LeanQAHud.update({run: 'abc123def456', status: 'running', percent: 5,
                hidden: true})""")
            assert await page.locator("leanqa-hud").count() == 0
            # Messages from another origin's API or a made-up run id are not trusted with buttons.
            state = await page.evaluate("""() => LeanQAHud.update({run: '<x>', api: 'https://evil.example',
                status: 'running'})""")
            assert state["run"] == "" and state["api"] == ""
        finally:
            await browser.close()


async def _person_clicks_along_the_bar(page) -> int:
    for x in range(600, 1000, 40):
        await page.mouse.move(x, 588)
        await page.wait_for_timeout(30)
    for x in range(700, 995, 6):
        await page.mouse.move(x, 588)
        await page.mouse.down()
        await page.mouse.up()
        if await page.evaluate("window.controls.length"):
            break
    return await page.evaluate("window.controls.length")


async def test_a_watch_only_window_s_bar_offers_no_buttons_until_the_run_pauses():
    async with async_playwright() as pw:
        browser, page = await _page(pw)
        try:
            state = await page.evaluate("""() => LeanQAHud.update({run: 'abc123def456', api: 'http://127.0.0.1:7878',
                scenario: 'Checkout', status: 'running', percent: 10, locked: true})""")
            assert state["locked"] is True
            # A message with progress only keeps the lock.
            assert (await page.evaluate("() => LeanQAHud.update({run: 'abc123def456', percent: 20})"))["locked"]
            assert await _person_clicks_along_the_bar(page) == 0
            # Paused: the window is the person's again and Resume works.
            await page.evaluate("""() => LeanQAHud.update({run: 'abc123def456', api: 'http://127.0.0.1:7878',
                scenario: 'Checkout', status: 'paused', paused: 'user:panel', percent: 20, locked: false})""")
            assert await _person_clicks_along_the_bar(page) == 1
            assert (await page.evaluate("window.controls"))[0]["action"] == "resume"
        finally:
            await browser.close()
