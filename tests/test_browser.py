"""One browser window and one tab, reused by every scenario and every run."""

from __future__ import annotations

from leanqa.engine.browser import BrowserManager, extension_available


async def _use(manager: BrowserManager, settings, url: str) -> tuple[int, int]:
    session = await manager.open(settings=settings)
    try:
        first = await session.acquire_page()
        await first.goto(url)
        second = await session.acquire_page("mobile")
        assert second is first  # the same tab, not a new one
        await first.evaluate("() => window.open('about:blank#popup')")
        await first.wait_for_timeout(500)
        return len(session.context.pages), manager.launches
    finally:
        await session.close()


async def test_shared_window_is_launched_once(settings, demo_url):
    if not extension_available():
        return
    shared = settings.model_copy(update={"extension": True, "headless": True})
    manager = BrowserManager(shared)
    try:
        tabs, launches = await _use(manager, shared, demo_url)
        assert tabs == 1, "a tab opened by the app must be closed"
        tabs, launches = await _use(manager, shared, demo_url)
        assert tabs == 1
        assert launches == 1, "the second run must reuse the window"
    finally:
        await manager.shutdown()


async def test_shared_browser_survives_between_runs(settings, demo_url):
    manager = BrowserManager(settings)
    try:
        await _use(manager, settings, demo_url)
        _, launches = await _use(manager, settings, demo_url)
        assert launches == 1
    finally:
        await manager.shutdown()


async def test_runs_take_turns_in_the_shared_window(settings):
    if not extension_available():
        return
    shared = settings.model_copy(update={"extension": True, "headless": True})
    manager = BrowserManager(shared)
    waited: list[str] = []
    try:
        first = await manager.open(settings=shared)
        import asyncio

        second_task = asyncio.ensure_future(manager.open(settings=shared, on_wait=waited.append))
        await asyncio.sleep(0.3)
        assert not second_task.done() and waited
        await first.close()
        second = await asyncio.wait_for(second_task, 10)
        await second.close()
    finally:
        await manager.shutdown()


async def test_each_project_keeps_its_own_window(settings, demo_url):
    """One window per project, reused by all its runs; another project gets its own and does not wait."""
    if not extension_available():
        return
    import asyncio

    shared = settings.model_copy(update={"extension": True, "headless": True})
    manager = BrowserManager(shared)
    try:
        a1 = await manager.open(settings=shared, project_id="aaa111", project_name="Shop")
        # A run of another project starts at once (no turn to wait for) in a window of its own.
        b1 = await asyncio.wait_for(manager.open(settings=shared, project_id="bbb222", project_name="Blog"), 20)
        assert a1.context is not b1.context and manager.launches == 2
        page = await a1.acquire_page()
        await page.goto(demo_url)
        await a1.close()
        await b1.close()
        # Between runs the window says which project it belongs to, instead of a blank tab.
        assert await page.title() == "LeanQA · Shop"
        assert len(a1.context.pages) == 1
        a2 = await manager.open(settings=shared, project_id="aaa111")
        assert a2.context is a1.context and manager.launches == 2  # the same window again
        await a2.close()
        assert (shared.profiles_dir / "project-aaa111").is_dir()  # its own profile
    finally:
        await manager.shutdown()


async def test_a_closed_project_window_is_opened_again(settings):
    if not extension_available():
        return
    shared = settings.model_copy(update={"extension": True, "headless": True})
    manager = BrowserManager(shared)
    try:
        first = await manager.open(settings=shared, project_id="aaa111")
        await first.close()
        await first.context.close()  # a person closed the window
        second = await manager.open(settings=shared, project_id="aaa111")
        assert second.context is not first.context and await second.alive()
        await second.close()
        assert manager.launches == 2
    finally:
        await manager.shutdown()


async def test_a_video_run_never_adds_a_visible_window(settings, tmp_path):
    visible = settings.model_copy(update={"headless": False, "extension": False})
    manager = BrowserManager(visible)
    try:
        session = await manager.open(settings=visible, video_dir=tmp_path / "video", project_id="aaa111")
        assert set(manager._browsers) == {"headless"}  # recorded in the hidden browser
        assert manager.window("aaa111") is None
        await session.close()
    finally:
        await manager.shutdown()
