"""Code weight: JavaScript and CSS a page loads but never runs, and a page that keeps growing in memory.

Both read what Chromium knows through the DevTools protocol (Playwright's Python API has no coverage object), so on
another browser they say "not measurable on this browser" and file nothing. Neither is a default check.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Page

from .. import interact
from ..context import RunContext, url_key
from . import flows

KIB = 1024
MIB = 1024 * 1024

# Unused own code worth a finding: both an absolute size and a share of the page's own code of that kind.
JS_UNUSED_MIN, JS_UNUSED_SHARE, JS_MEDIUM_FROM = 150 * KIB, 0.5, 500 * KIB
CSS_UNUSED_MIN, CSS_UNUSED_SHARE = 50 * KIB, 0.6
FILES_LISTED = 8

# Memory growth worth a finding, first reading to last (after a garbage collection each).
GROWTH_MIN, GROWTH_SHARE, GROWTH_MEDIUM_FROM = 10 * MIB, 0.5, 50 * MIB
RISE_STEP = 1 * MIB  # a visit "raised" the heap when it ended more than this above the visit before
DEFAULT_ROUNDS, MAX_ROUNDS = 5, 10
NOT_MEASURABLE = "not measurable on this browser"


# --- what the ranges say -------------------------------------------------------------------------------------------
def used_bytes(ranges: list[tuple[int, int, int]], total: int) -> int:
    """Characters of a script that ran, from V8's ranges ``(start, end, count)`` (offsets into the source).

    The outermost range covers the whole script and says how often it ran; ranges inside it (a function, a branch)
    say how often that part ran, and the innermost range that covers a character decides it. So a function that never
    ran (count 0) inside a script that did (count 1) is not used, and a branch that ran again inside it is. A
    character no range covers did not run."""
    spans = sorted(((max(start, 0), min(end, total), count) for start, end, count in ranges),
                   key=lambda r: (r[0], -r[1]))
    spans = [s for s in spans if s[1] > s[0]]
    if not spans:
        return 0
    points = sorted({p for start, end, _ in spans for p in (start, end)})
    used, active, nxt = 0, [], 0
    for left, right in zip(points, points[1:], strict=False):
        while nxt < len(spans) and spans[nxt][0] <= left:
            active.append(spans[nxt])
            nxt += 1
        active = [s for s in active if s[1] > left]
        if active and active[-1][2] > 0:  # sorted by start, then longest first: the last one is the innermost
            used += right - left
    return used


def union_bytes(ranges: list[tuple[int, int]], total: int) -> int:
    """Characters covered by at least one of the ``(start, end)`` ranges."""
    covered, edge = 0, 0
    for start, end in sorted((max(s, 0), min(e, total)) for s, e in ranges):
        if end <= start:
            continue
        covered += end - max(start, edge)
        edge = max(edge, end)
    return max(covered, 0)


def unused_severity(kind: str, total: int, unused: int) -> str | None:
    """low or medium when the unused part of a page's own ``js`` or ``css`` is big enough in size and share."""
    if total <= 0:
        return None
    if kind == "js":
        if unused < JS_UNUSED_MIN or unused / total < JS_UNUSED_SHARE:
            return None
        return "medium" if unused >= JS_MEDIUM_FROM else "low"
    if unused < CSS_UNUSED_MIN or unused / total < CSS_UNUSED_SHARE:
        return None
    return "low"


def split_files(files: list[dict[str, Any]], page_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The page's own files (the page's host) and the others, each worst first (most unused bytes)."""
    host = (urlsplit(page_url).hostname or "").lower()
    own = [f for f in files if (urlsplit(f["url"]).hostname or "").lower() == host]
    other = [f for f in files if f not in own]
    key = lambda f: -f["unused"]  # noqa: E731
    return sorted(own, key=key), sorted(other, key=key)


def totals(files: list[dict[str, Any]]) -> dict[str, int]:
    return {"total": sum(f["total"] for f in files), "unused": sum(f["unused"] for f in files)}


def judge_growth(heaps: list[int]) -> dict[str, Any]:
    """Does the heap keep rising from visit to visit? ``heaps``: the used JS heap after a garbage collection, one
    reading before the visits and one after each. ``severity`` is low or medium, or None.

    A single-page app that keeps state on purpose (a cache, a store filled once) grows once and then stays level, so
    growth alone is not a leak: the heap must also have risen in most of the visits. Noise around a level heap has
    neither the size nor the rises."""
    first, last = heaps[0], heaps[-1]
    growth = last - first
    steps = len(heaps) - 1
    rises = sum(1 for before, after in zip(heaps, heaps[1:], strict=False) if after - before > RISE_STEP)
    severity = None
    if steps and growth >= GROWTH_MIN and growth >= first * GROWTH_SHARE and rises * 2 > steps:
        severity = "medium" if growth >= GROWTH_MEDIUM_FROM else "low"
    return {"first": first, "last": last, "growth": growth, "rises": rises, "steps": steps, "severity": severity}


# --- unused code ----------------------------------------------------------------------------------------------------
class Coverage:
    """Script and style sheet usage of one page load, read through a DevTools session. Like the coverage objects of
    other Playwright languages, it keeps only what was parsed after the last navigation."""

    def __init__(self, cdp: CDPSession):
        self.cdp = cdp
        self.scripts: dict[str, dict[str, Any]] = {}
        self.sheets: dict[str, dict[str, Any]] = {}
        cdp.on("Debugger.scriptParsed", self._script)
        cdp.on("CSS.styleSheetAdded", self._sheet)
        cdp.on("Runtime.executionContextsCleared", self._cleared)

    def _script(self, event: dict[str, Any]) -> None:
        url = event.get("url") or ""
        # A script inside the page's markup carries the page's address but starts somewhere in the document; a
        # file starts at its first character. Only files are weighed: inline code has no file to cut.
        starts_a_file = not event.get("startLine") and not event.get("startColumn")
        if url.startswith("http") and starts_a_file:
            self.scripts[event["scriptId"]] = {"url": url, "length": event.get("length")}

    def _sheet(self, event: dict[str, Any]) -> None:
        header = event.get("header") or {}
        url = header.get("sourceURL") or ""
        if url.startswith("http") and not header.get("isInline"):
            self.sheets[header["styleSheetId"]] = {"url": url, "length": header.get("length") or 0}

    def _cleared(self, _event: dict[str, Any] | None = None) -> None:
        self.scripts.clear()
        self.sheets.clear()

    async def start(self) -> None:
        for method in ("Runtime.enable", "Profiler.enable", "Debugger.enable", "DOM.enable", "CSS.enable"):
            await self.cdp.send(method)
        await self.cdp.send("Profiler.startPreciseCoverage", {"callCount": True, "detailed": True})
        await self.cdp.send("CSS.startRuleUsageTracking")

    async def stop(self) -> dict[str, list[dict[str, Any]]]:
        """Per address: ``{url, total, unused}`` of every script and style sheet this page loaded (a file seen
        twice is added up)."""
        taken = (await self.cdp.send("Profiler.takePreciseCoverage")).get("result") or []
        rules = (await self.cdp.send("CSS.stopRuleUsageTracking")).get("ruleUsage") or []
        files: dict[str, dict[str, dict[str, Any]]] = {"js": {}, "css": {}}
        for entry in taken:
            script = self.scripts.get(entry.get("scriptId"))
            if script is None:
                continue
            total = script["length"]
            if total is None:
                source = await self.cdp.send("Debugger.getScriptSource", {"scriptId": entry["scriptId"]})
                total = len(source.get("scriptSource") or "")
            ranges = [(r["startOffset"], r["endOffset"], r["count"]) for fn in entry.get("functions") or []
                      for r in fn.get("ranges") or []]
            _add(files["js"], script["url"], total, total - used_bytes(ranges, total))
        # Chromium lists the rules that were used (a rule no element matched is not in the list at all), so what is
        # left of the sheet is unused: comments and white space between rules count with it, as in other tools.
        used_rules: dict[str, list[tuple[int, int]]] = {}
        for rule in rules:
            if rule.get("used"):
                used_rules.setdefault(rule["styleSheetId"], []).append((rule["startOffset"], rule["endOffset"]))
        for sheet_id, sheet in self.sheets.items():
            _add(files["css"], sheet["url"], sheet["length"],
                 sheet["length"] - union_bytes(used_rules.get(sheet_id, []), sheet["length"]))
        for method in ("Profiler.stopPreciseCoverage", "Profiler.disable", "Debugger.disable", "CSS.disable"):
            try:
                await self.cdp.send(method)
            except Exception:
                pass
        return {kind: list(by_url.values()) for kind, by_url in files.items()}


def _add(into: dict[str, dict[str, Any]], url: str, total: int, unused: int) -> None:
    row = into.setdefault(url, {"url": url, "total": 0, "unused": 0})
    row["total"] += total
    row["unused"] += max(min(unused, total), 0)


def _listing(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"url": f["url"], "total": f["total"], "unused": f["unused"],
             "unused_percent": round(100 * f["unused"] / f["total"]) if f["total"] else 0}
            for f in files[:FILES_LISTED]]


async def unused_code(page: Page, ctx: RunContext, urls: list[str]) -> None:
    """Load each page with coverage on, scroll once to the bottom (lazy code runs then), and file the JavaScript and
    CSS of the page's own host that is loaded but not used."""
    from ..crawler import settle

    cdp = await flows.cdp_session(page, ctx, "unused_code")
    if cdp is None:
        for url in urls:
            ctx.cover(url, "unused_code", "skipped", NOT_MEASURABLE)
        return
    try:
        for url in urls:
            coverage = Coverage(cdp)
            try:
                await coverage.start()
            except Exception as exc:  # a browser that answers DevTools but has no coverage
                ctx.log(f"unused_code: {NOT_MEASURABLE} ({str(exc).splitlines()[0][:120]})")
                ctx.cover(url, "unused_code", "skipped", NOT_MEASURABLE)
                return
            try:
                await page.goto(url, wait_until="load")
                await settle(page)
                await page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
                await page.wait_for_timeout(400)
                await settle(page)
                files = await coverage.stop()
            finally:
                cdp.remove_listener("Debugger.scriptParsed", coverage._script)
                cdp.remove_listener("CSS.styleSheetAdded", coverage._sheet)
                cdp.remove_listener("Runtime.executionContextsCleared", coverage._cleared)
            await _judge_weight(page, ctx, page.url, files)
    finally:
        try:
            await cdp.detach()
        except Exception:
            pass


async def _judge_weight(page: Page, ctx: RunContext, url: str, files: dict[str, list[dict[str, Any]]]) -> None:
    where = url_key(url)
    summary: dict[str, Any] = {}
    for kind, name in (("js", "JavaScript"), ("css", "CSS")):
        own, other = split_files(files[kind], url)
        summary[kind] = totals(own)
        total, unused = summary[kind]["total"], summary[kind]["unused"]
        severity = unused_severity(kind, total, unused)
        share = round(100 * unused / total) if total else 0
        ctx.log(f"unused_code: {url} {name}: {total} bytes of its own, {unused} unused ({share}%), "
                f"{len(other)} third-party file(s); " + (f"filed as {severity}" if severity else "below the limits"))
        if severity is None:
            continue
        await ctx.add_issue(
            "perf", severity, f"{round(unused / KIB)} KB of {name} is loaded but not used on this page",
            f"{round(unused / KIB)} KB of the {round(total / KIB)} KB of {name} this page loads from its own host "
            f"({share}%) never ran while the page loaded and scrolled to the bottom. Unused code is downloaded, "
            "parsed and kept for nothing: split it by route, load it when it is needed, or remove it. Code a click "
            "or another page needs counts as unused here.",
            page=page, url=url, fingerprint=f"unused-{kind}|{where}",
            details={"files": _listing(own), "other_hosts": _listing(other), "total": total, "unused": unused,
                     "unused_percent": share},
        )
    ctx.code_weight[urlsplit(url).path or "/"] = summary
    ctx.cover(url, "unused_code")


# --- memory ---------------------------------------------------------------------------------------------------------
async def heap_reading(page: Page) -> dict[str, int]:
    """The JavaScript heap in use after a garbage collection, with the page's DOM nodes and event listeners."""
    cdp = await page.context.new_cdp_session(page)
    try:
        for _ in range(2):  # a second pass frees what the first one's finalisers released
            await cdp.send("HeapProfiler.collectGarbage")
        usage = await cdp.send("Runtime.getHeapUsage")
        counters = await cdp.send("Memory.getDOMCounters")
    finally:
        await cdp.detach()
    return {"heap": int(usage["usedSize"]), "nodes": int(counters.get("nodes", 0)),
            "listeners": int(counters.get("jsEventListeners", 0))}


async def memory(page: Page, ctx: RunContext, options: dict[str, Any]) -> None:
    """Open a page again and again and read the heap after each visit: does it keep growing? ``mode: navigate``
    leaves the page for the start page and comes back by address; ``mode: spa`` stays in the document and clicks the
    page's first safe control (one that redraws the view) as the visit."""
    from ..crawler import settle

    path = options.get("path")
    url = ctx.resolve(path) if path else (page.url if page.url.startswith("http") and ctx.same_origin(page.url)
                                          else ctx.resolve("/"))
    rounds = min(int(options.get("rounds") or DEFAULT_ROUNDS), MAX_ROUNDS)
    mode = options.get("mode") or "navigate"
    probe = await flows.cdp_session(page, ctx, "memory")
    if probe is None:
        ctx.cover(url, "memory", "skipped", NOT_MEASURABLE)
        return
    await probe.detach()
    await page.goto(url, wait_until="load")
    await settle(page)
    control = None
    if mode == "spa":
        control = await flows.safe_control(page, ctx, url)
        if control is None:
            reason = "no control on the page is safe to click, so there is no in-page visit to repeat"
            ctx.log(f"memory: {url} skipped: {reason}")
            ctx.cover(url, "memory", "skipped", reason)
            return
    away = ctx.resolve("/") if url_key(url) != url_key(ctx.resolve("/")) else "about:blank"
    readings = [await heap_reading(page)]
    for number in range(1, rounds + 1):
        if control is not None:
            found = await interact.find(page, control)
            if found is None:
                ctx.log(f"memory: {interact.describe(control)} is gone after visit {number - 1}; stopping")
                break
            await interact.locate(page, found).click(timeout=3000)
            await page.wait_for_timeout(300)
        else:
            await page.goto(away, wait_until="load")
            await page.goto(url, wait_until="load")
        await settle(page)
        readings.append(await heap_reading(page))
    visits = len(readings) - 1
    heaps = [r["heap"] for r in readings]
    verdict = judge_growth(heaps)
    path_key = urlsplit(url).path or "/"
    ctx.memory_readings[path_key] = {
        "mode": mode, "visits": visits, "heap_mb": [round(h / MIB, 1) for h in heaps],
        "dom_nodes": [r["nodes"] for r in readings], "event_listeners": [r["listeners"] for r in readings],
        "growth_mb": round(verdict["growth"] / MIB, 1),
    }
    ctx.cover(url, "memory")
    ctx.log(f"memory: {url} ({mode}): heap after each visit in MB {ctx.memory_readings[path_key]['heap_mb']}; "
            f"growth {verdict['growth'] / MIB:.1f} MB, risen in {verdict['rises']} of {verdict['steps']} visits; "
            + (f"filed as {verdict['severity']}" if verdict["severity"] else "not a leak"))
    if verdict["severity"] is None:
        return
    size = round(verdict["growth"] / MIB)
    how = (f"clicking {interact.describe(control)} {visits} times" if control is not None
           else f"leaving the page and opening it again {visits} times")
    await ctx.add_issue(
        "perf", verdict["severity"], f"Memory grows each time the page is opened ({size} MB after {visits} visits)",
        f"After {how}, with a garbage collection before each reading, the JavaScript heap grew from "
        f"{verdict['first'] / MIB:.1f} MB to {verdict['last'] / MIB:.1f} MB and rose in {verdict['rises']} of "
        f"{verdict['steps']} visits. Something the page creates on every visit is never released (listeners on "
        "window or document, timers, caches, detached nodes). The page also holds "
        f"{readings[-1]['nodes']} DOM nodes and {readings[-1]['listeners']} event listeners at the end "
        f"(at the start: {readings[0]['nodes']} and {readings[0]['listeners']}).",
        url=url, page=page, fingerprint=f"memory|{url_key(url)}",
        details={"mode": mode, "heap_mb": ctx.memory_readings[path_key]["heap_mb"],
                 "dom_nodes": ctx.memory_readings[path_key]["dom_nodes"],
                 "event_listeners": ctx.memory_readings[path_key]["event_listeners"], "growth_bytes": verdict["growth"]},
    )
