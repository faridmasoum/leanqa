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
