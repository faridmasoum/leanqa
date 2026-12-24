"""Defects found while making CI green again: tests that failed there now and then for a real reason."""

from __future__ import annotations

from leanqa.engine.checks.monitor import ENDPOINTS_HEAD, Finding, PageMonitor
from leanqa.engine.context import RunContext


def _refused(origin: str, endpoints: list[str]) -> Finding:
    listing = "\n".join(f"- {e}" for e in endpoints)
    return Finding(
        "network", "high", f"The API does not accept the session cookie ({origin})",
        f"The API answers HTTP 401.\n\n{ENDPOINTS_HEAD}{listing}\n\nResponse body (first 2 KB):\n{{}}",
        f"{origin}/orders", {"resource": f"{origin}/api/profile", "status": 401, "endpoints": list(endpoints)},
        fingerprint=f"denied-cookie|{origin}",
    )


async def test_an_endpoint_refused_after_the_issue_was_stored_is_added_to_it(settings, db):
    # Two API calls of one page, both refused. A check that runs between the two answers stores the issue with
    # the first endpoint only; the second finding has the same fingerprint and used to be dropped whole.
    logged: list[str] = []
    ctx = RunContext(run_id="r1", project={"id": "p1", "settings": {}}, settings=settings, db=db,
                     emit=lambda event: logged.append(str(event.get("message", ""))), ask_permission=None,
                     ai=None)  # type: ignore[arg-type]
    monitor = PageMonitor.__new__(PageMonitor)
    monitor.ctx, monitor.page = ctx, None  # type: ignore[assignment]
    origin = "http://127.0.0.1:8000"
    first, second = f"GET {origin}/api/profile", f"GET {origin}/api/orders"
    assert await monitor._store([_refused(origin, [first])]) == 1
    assert await monitor._store([_refused(origin, [first, second])]) == 0  # still one issue
    (issue,) = ctx.issues.values()
    listed = issue["description"].split(ENDPOINTS_HEAD, 1)[1].split("\n\n", 1)[0].splitlines()
    assert listed == [f"- {first}", f"- {second}"], issue["description"]
    assert "Response body" in issue["description"]  # what followed the list is kept
    assert issue["details"]["endpoints"] == [first, second]
    stored = db.get("issues", issue["id"])
    assert second in stored["description"] and stored["details"]["endpoints"] == [first, second]
    assert any("added to it" in line and "/api/orders" in line for line in logged), logged
    # The same endpoints again change nothing.
    before = issue["description"]
    await monitor._store([_refused(origin, [first, second])])
    assert issue["description"] == before


async def test_the_run_that_waits_for_another_run_of_this_server_always_says_so(monkeypatch):
    # Two runs against one site start in the same moment. On Python 3.11 asyncio.wait_for() runs what it waits
    # for in a task of its own, so the first run had not taken the lock yet when the second looked at it: the
    # second saw it free, logged nothing, and then waited in silence. A wait_for() that always gives way first
    # makes that order certain here, on every Python.
    import asyncio
    from types import SimpleNamespace

    from leanqa.engine import shared
    from leanqa.projectfile import SharedSpec

    real_wait_for = asyncio.wait_for

    async def giving_way(awaitable, timeout=None):
        return await real_wait_for(asyncio.ensure_future(awaitable), timeout)

    monkeypatch.setattr(shared.asyncio, "wait_for", giving_way)
    origin = "http://127.0.0.1:8000"
    logs: dict[str, list[str]] = {"one": [], "two": []}
    inside: list[str] = []
    together = 0

    def context(run_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            run_id=run_id, base_url=origin, project={"path": None},
            spec=SimpleNamespace(shared=SharedSpec(lock="local"), commands=SimpleNamespace(wp="wp", allow=None)),
            log=lambda message, level="info": logs[run_id].append(message))

    async def body(run_id: str) -> dict:
        nonlocal together
        inside.append(run_id)
        together = max(together, len(inside))
        await asyncio.sleep(0.05)
        inside.remove(run_id)
        return {"status": "passed"}

    locks: dict[str, asyncio.Lock] = {}
    results = await asyncio.gather(*(shared.around_run(context(r), locks, lambda r=r: body(r), origin)
                                     for r in ("one", "two")))
    assert [r["status"] for r in results] == ["passed", "passed"]
    assert together == 1  # they took turns
    waited = [r for r, lines in logs.items() if any("waiting for it" in line for line in lines)]
    assert waited == ["two"], logs
    assert "run one of this server is testing" in " ".join(logs["two"])
    assert any("to itself" in line for line in logs["one"]), logs
    assert not locks[origin].locked() and origin not in shared.LOCAL_HOLDERS


# --- a form paced by the app's announced limit: a double click is two requests ------------------------------------
def _pacing(remaining: float, limit: float = 2):
    import time
    from types import SimpleNamespace

    from leanqa.engine.checks import forms

    endpoint = "POST http://127.0.0.1:8000/apply"
    logged: list[str] = []

    async def checkpoint() -> None:
        return None

    ctx = SimpleNamespace(throttled_until=0.0, form_started=time.time(), checkpoint=checkpoint,
                          log=lambda message, level="info": logged.append(message))
    monitor = SimpleNamespace(rate_limits={endpoint: {"limit": limit, "remaining": remaining, "at": time.time()}})
    limits = forms.Limits()
    limits.endpoint = endpoint
    return forms, ctx, monitor, limits, logged


async def test_a_double_click_waits_when_the_limit_has_room_for_one_request_only(monkeypatch):
    forms, ctx, monitor, limits, logged = _pacing(remaining=1)
    monkeypatch.setattr(forms, "RATE_WINDOW_S", 0.2)
    assert await forms._make_room(ctx, monitor, limits, "Apply") is True  # one request: there is room, no wait
    assert limits.waited == 0 and logged == []
    assert await forms._make_room(ctx, monitor, limits, "Apply", need=2) is True  # two requests: the window first
    assert limits.waited > 0
    assert any("sends 2 requests" in line and "room for 1" in line for line in logged), logged
    assert monitor.rate_limits[limits.endpoint]["remaining"] == 2  # a fresh window


async def test_a_limit_of_one_request_does_not_keep_a_double_click_waiting_for_two(monkeypatch):
    forms, ctx, monitor, limits, logged = _pacing(remaining=1, limit=1)
    monkeypatch.setattr(forms, "RATE_WINDOW_S", 0.2)
    assert await forms._make_room(ctx, monitor, limits, "Apply", need=2) is True
    assert limits.waited == 0 and logged == []


def test_a_request_whose_answer_was_never_read_is_still_counted():
    forms, _ctx, _monitor, limits, _logged = _pacing(remaining=2)
    url = limits.endpoint.split(" ", 1)[1]
    answer = {"endpoint": limits.endpoint, "status": 302, "url": url}
    # a double click: two requests left the browser, the first was replaced before its answer came
    assert limits.unanswered({"requests": [("POST", url), ("POST", url + "?again=1")], "submissions": [answer]}) == 1
    assert limits.unanswered({"requests": [("POST", url)], "submissions": [answer]}) == 0
    assert limits.unanswered({"requests": [("POST", "http://127.0.0.1:8000/other")], "submissions": []}) == 0
