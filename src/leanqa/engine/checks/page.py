"""Per-page audits. All of them run locally; a model is consulted only where noted."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import shutil
import statistics
from collections.abc import Awaitable, Callable
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from PIL import Image, ImageChops, ImageFilter, ImageStat
from playwright.async_api import Page

from ...ai import ocr
from ...ai.router import parse_json
from .. import hostload, js
from ..context import RunContext, route_key, url_key
from ..safety import unsafe_url
from . import budgets as budget_rules
from . import exposure
from . import network_rules as net
from .html import audit_html

AXE_PATH = Path(__file__).resolve().parent.parent.parent / "vendor" / "axe.min.js"
AXE_SEVERITY = {"critical": "high", "serious": "medium", "moderate": "low", "minor": "info"}
MAX_LINKS_PER_RUN = 300
MAX_VISION_CALLS = {"minimal": 3, "full": 15}
BLUR_THRESHOLD = 14.0
# axe rules that fail because of the shared page template: one finding for the whole site, listing the pages.
TEMPLATE_RULES = {"meta-viewport", "meta-viewport-large", "landmark-one-main", "page-has-heading-one", "region",
                  "html-has-lang", "html-lang-valid", "document-title", "bypass", "landmark-no-duplicate-main"}
HTML_TYPES = ("text/html", "application/xhtml+xml")
MAX_ELEMENTS = 50  # affected elements kept per accessibility issue
BLANK_JS = ("() => !document.body || ((document.body.innerText || '').trim().length === 0 "
            "&& document.querySelectorAll('img,svg,canvas,video,iframe,input,button').length === 0 "
            # a page drawn by web components: their open shadow roots hold the content
            "&& !(window.__leanqa && window.__leanqa.roots().some((r) => (r.textContent || '').trim() "
            "|| r.querySelector('img,svg,canvas,video,iframe,input,button'))))")


@lru_cache
def _axe_source() -> str:
    return AXE_PATH.read_text(encoding="utf-8")


def _local(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "host.docker.internal", "::1") or host.endswith(".local")


# --- accessibility ---------------------------------------------------------
# Wait for the animations and transitions that are running to end (a message fading in is measured as pale grey
# on white halfway through). Ones that never end (a spinner) are not waited for; new ones that start as others end
# (messages appearing one after another) are, up to the limit. Returns how many were waited for.
ANIMATIONS_JS = """async (max) => {
  if (!document.getAnimations) return 0;
  const deadline = performance.now() + max;
  let waited = 0;
  for (let round = 0; round < 5; round++) {
    const running = document.getAnimations().filter((a) => {
      if (a.playState !== 'running' && a.playState !== 'pending') return false;
      const t = a.effect && a.effect.getComputedTiming ? a.effect.getComputedTiming() : null;
      return !!t && isFinite(t.endTime);
    });
    const left = deadline - performance.now();
    if (!running.length || left <= 0) break;
    waited += running.length;
    await Promise.race([Promise.allSettled(running.map((a) => a.finished)), new Promise((r) => setTimeout(r, left))]);
  }
  return waited;
}"""


async def settle_animations(page: Page, max_ms: int = 1500) -> int:
    """Let what is fading or sliding in finish, so colours and positions are the ones a person ends up seeing."""
    try:
        return int(await page.evaluate(ANIMATIONS_JS, max_ms) or 0)
    except Exception:
        return 0


async def audit_a11y(page: Page, ctx: RunContext, scope: str | None = None, where: str = "") -> None:
    """axe on the page, or only inside ``scope`` (a dialog a click opened; ``where`` names it in fingerprints)."""
    await settle_animations(page)
    if not await page.evaluate("() => !!window.axe"):
        await page.evaluate(_axe_source())
    result = await page.evaluate(
        "(scope) => axe.run(scope ? { include: [[scope]], exclude: [['[data-leanqa-hud]']] } "
        ": { exclude: [['[data-leanqa-hud]']] }, { resultTypes: ['violations'] }).then((r) => r.violations)",
        scope,
    )
    for violation in result or []:
        all_nodes = violation.get("nodes", [])
        page_nodes, layout = await _split_layout(page, violation["id"], all_nodes) if not scope else (all_nodes, {})
        for part, nodes in layout.items():
            await _layout_issue(page, ctx, violation, part, nodes)
        for origin, nodes in await _split_nodes(page, ctx, violation["id"], page_nodes) if page_nodes else []:
            selectors = [" ".join(map(str, n["target"])) for n in nodes[:5] if n.get("target")]
            summary = (nodes[0].get("failureSummary") or "") if nodes else ""
            details = {"rule": violation["id"], "impact": violation.get("impact"), "elements": selectors,
                       "html": [n.get("html", "")[:300] for n in nodes[:3]], "wcag": violation.get("tags", []),
                       # every affected element, so the next run can say which were fixed and which remain
                       "all_elements": [" ".join(map(str, n["target"])) for n in nodes[:MAX_ELEMENTS]
                                        if n.get("target")],
                       "element_count": len(nodes)}
            if origin:
                details["origin"] = origin
            await ctx.add_issue(
                "a11y", AXE_SEVERITY.get(violation.get("impact") or "minor", "low"),
                f"Accessibility: {violation['help']}",
                f"{violation['description']}\n\nAffected elements: {len(nodes)}\n{summary}\n\nMore: {violation['helpUrl']}",
                page=page, highlight=_simple_selector(selectors), details=details,
                fingerprint=f"a11y|{violation['id']}|"
                            + (_site(page.url) if violation["id"] in TEMPLATE_RULES else url_key(page.url)) + where
                            + (f"|{origin}" if origin and origin != "own" else ""),
            )


# Where a node sits when it is part of the layout every page shares: the site's header, navigation, sidebar or
# footer (not one inside the page's own content). "" for the page's content.
LAYOUT_OF = r"""
(selectors) => selectors.map((sel) => {
  let el = null;
  try { el = document.querySelector(sel); } catch (e) { return ''; }
  if (!el) return '';
  const part = el.closest('footer, [role=contentinfo], nav, [role=navigation], header, [role=banner], aside, [role=complementary]');
  if (!part || part.closest('main, [role=main], article')) return '';
  if (part.matches('footer, [role=contentinfo]')) return 'footer';
  if (part.matches('nav, [role=navigation]')) return 'navigation';
  if (part.matches('header, [role=banner]')) return 'header';
  return 'sidebar';
})
"""


async def _split_layout(page: Page, rule: str, nodes: list[dict[str, Any]]
                        ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """The nodes in the page's own content, and those in the shared layout by part (footer, navigation, ...)."""
    if rule in TEMPLATE_RULES or not nodes:
        return nodes, {}
    selectors = [" ".join(map(str, n["target"])) if n.get("target") and ">>>" not in str(n["target"]) else ""
                 for n in nodes]
    try:
        parts = await page.evaluate(LAYOUT_OF, selectors)
    except Exception:
        return nodes, {}
    own: list[dict[str, Any]] = []
    layout: dict[str, list[dict[str, Any]]] = {}
    for node, part in zip(nodes, parts, strict=False):
        (layout.setdefault(part, []) if part else own).append(node)
    return own, layout


async def _layout_issue(page: Page, ctx: RunContext, violation: dict[str, Any], part: str,
                        nodes: list[dict[str, Any]]) -> None:
    """A finding in the layout every page shares: one issue for the site, listing the pages it was seen on."""
    selectors = [" ".join(map(str, n["target"])) for n in nodes if n.get("target")]
    ctx.log(f"a11y {violation['id']}: {len(nodes)} element(s) in the shared {part}, reported once for the site")
    await ctx.add_issue(
        "a11y", AXE_SEVERITY.get(violation.get("impact") or "minor", "low"),
        f"Accessibility: {violation['help']} (shared {part})",
        f"{violation['description']}\n\nIn the site's {part}, which every page shares, so it is reported once "
        f"rather than per page. Affected elements: {len(nodes)}\n"
        f"{(nodes[0].get('failureSummary') or '') if nodes else ''}\n\nMore: {violation['helpUrl']}",
        page=page, highlight=_simple_selector(selectors),
        details={"rule": violation["id"], "impact": violation.get("impact"), "elements": selectors[:5],
                 "html": [n.get("html", "")[:300] for n in nodes[:3]], "wcag": violation.get("tags", []),
                 "all_elements": selectors[:MAX_ELEMENTS], "element_count": len(nodes), "layout": part},
        fingerprint=f"a11y|{violation['id']}|{_site(page.url)}|layout|{part}",
        rule=f"a11y:{violation['id']}:layout",
    )


async def _split_nodes(page: Page, ctx: RunContext, rule: str, nodes: list[dict[str, Any]]
                       ) -> list[tuple[str, list[dict[str, Any]]]]:
    """With ``scope.selectors``: the nodes inside them (the project's own) and the rest (the theme's, other
    plugins'), as separate findings. Without: all nodes, origin left to ``add_issue``."""
    from ..context import PAGE_A11Y_RULES, inside_scope

    if not ctx.scope_selectors or rule in PAGE_A11Y_RULES or not nodes:
        return [("", nodes)]
    selectors = [str(n["target"][-1]) if n.get("target") else "" for n in nodes]
    inside = await inside_scope(page, selectors, ctx.scope_selectors)
    own = [n for n, flag in zip(nodes, inside, strict=False) if flag]
    other = [n for n, flag in zip(nodes, inside, strict=False) if not flag]
    return [(origin, group) for origin, group in (("own", own), ("third_party", other)) if group]


def _site(url: str) -> str:
    return urlsplit(url).netloc


def _simple_selector(selectors: list[str]) -> str | None:
    """axe selectors that cross shadow roots or frames cannot be used with querySelector."""
    for selector in selectors:
        if selector and ">>>" not in selector and "iframe" not in selector:
            return selector
    return None


# --- performance -----------------------------------------------------------
# What a development server's answers look like: its timings say nothing about production.
DEV_SERVERS = (("php -S (PHP's built-in server)", lambda h: "php" in h.get("x-powered-by", "").lower()
                and not h.get("server")),
               ("Werkzeug", lambda h: "werkzeug" in h.get("server", "").lower()),
               ("Python's http.server", lambda h: re.search(r"simplehttp|basehttp|wsgiserver", h.get("server", ""), re.I)),
               ("uvicorn", lambda h: "uvicorn" in h.get("server", "").lower()),
               ("the Vite dev server", lambda h: "vite" in (h.get("server", "") + h.get("x-powered-by", "")).lower()),
               ("webpack-dev-server", lambda h: "webpack" in h.get("x-powered-by", "").lower()),
               ("Express (development)", lambda h: "express" in h.get("x-powered-by", "").lower()))


def dev_server(ctx: RunContext, url: str) -> str:
    """The development server a local page is served by ("" when not local or not recognised)."""
    if not _local(url):
        return ""
    headers = ctx.main_headers.get(url) or next(
        (h for u, h in ctx.main_headers.items() if url_key(u) == url_key(url)), None) or {}
    return next((name for name, test in DEV_SERVERS if test(headers)), "")


# What a busy machine or a one-off stall changes; page weight is not a timing.
TIMINGS = ("lcp", "cls", "ttfb", "fcp", "tbt", "inp")
# INP cannot be measured again: it needs a click or a key press, and a fresh load has none. Its one measure stands.
REMEASURABLE = tuple(t for t in TIMINGS if t != "inp")
DEV_TIMINGS = ("ttfb", "lcp", "fcp", "tbt", "inp")  # what a development server's slowness and bundles change
REMEASURE = 2  # how many more times a page is loaded when its first timings look bad


def _perf_problems(m: dict[str, Any], limits: budget_rules.Limits | None = None
                   ) -> list[tuple[str, str, str, str, Any]]:
    """(severity, title, metric, measured, description) for each measure over its limit. A metric the project set a
    budget for (``limits``) is judged against the budget only: the built-in threshold is not applied to it."""
    limits = limits or {}
    problems: list[tuple[str, str, str, str, Any]] = []
    if m["lcp"] > 4000:
        problems.append(("medium", "Slow largest contentful paint", "lcp", f"{m['lcp'] / 1000:.1f}s",
                         "The main content took over 4 seconds to appear. Good is under 2.5s."))
    elif m["lcp"] > 2500:
        problems.append(("low", "Largest contentful paint needs improvement", "lcp", f"{m['lcp'] / 1000:.1f}s",
                         "The main content took over 2.5 seconds to appear."))
    if m["cls"] > 0.25:
        problems.append(("medium", "Layout jumps while loading", "cls", f"CLS {m['cls']}",
                         "Content shifts noticeably during load. Good is under 0.1. Reserve space for images, "
                         "ads and late-loading content."))
    elif m["cls"] > 0.1:
        problems.append(("low", "Some layout shift while loading", "cls", f"CLS {m['cls']}", "Good is under 0.1."))
    if m["ttfb"] > 1800:
        problems.append(("medium", "Slow server response", "ttfb", f"{m['ttfb']}ms to first byte",
                         "Good is under 800ms."))
    elif m["ttfb"] > 800:
        problems.append(("low", "Server response could be faster", "ttfb", f"{m['ttfb']}ms to first byte",
                         "Good is under 800ms."))
    if m["transfer_kb"] > 5000:
        problems.append(("medium", "Very heavy page", "transfer_kb", f"{m['transfer_kb'] / 1024:.1f} MB transferred",
                         _heavy(m)))
    elif m["transfer_kb"] > 2500:
        problems.append(("low", "Heavy page", "transfer_kb", f"{m['transfer_kb'] / 1024:.1f} MB transferred",
                         _heavy(m)))
    fcp, tbt, inp = m.get("fcp"), m.get("tbt"), m.get("inp")
    if fcp is not None and fcp > 3000:
        problems.append(("medium", "Slow first contentful paint", "fcp", f"{fcp / 1000:.1f}s",
                         "The first text or image took over 3 seconds to appear. Good is under 1.8s."))
    elif fcp is not None and fcp > 1800:
        problems.append(("low", "First contentful paint needs improvement", "fcp", f"{fcp / 1000:.1f}s",
                         "The first text or image took over 1.8 seconds to appear."))
    if tbt is not None and tbt > 600:
        problems.append(("medium", "Page blocked by long scripts", "tbt", f"{tbt}ms blocked",
                         "Scripts kept the page from answering for over 600ms in total after its first paint. "
                         "Good is under 200ms."))
    elif tbt is not None and tbt > 200:
        problems.append(("low", "Some blocking time while loading", "tbt", f"{tbt}ms blocked",
                         "Scripts kept the page from answering for over 200ms in total after its first paint."))
    if inp is not None and inp > 500:
        problems.append(("medium", "Slow response to a click or key press", "inp", f"INP {inp}ms",
                         "The page took over 500ms to show the result of an interaction. Good is under 200ms."))
    elif inp is not None and inp > 200:
        problems.append(("low", "Response to an interaction could be faster", "inp", f"INP {inp}ms",
                         "The page took over 200ms to show the result of an interaction."))
    longest = m.get("long_task_max")
    # One cause, one issue: a blocking-time finding (built-in or a budget on it) already covers the long task.
    if longest is not None and longest > 250 and not (tbt is not None and tbt > 200) and "tbt" not in limits:
        problems.append(("low", "A long task blocks the page", "long_task_max", f"{longest}ms longest task",
                         f"One script task ran for {longest}ms without letting the page answer. Split long work "
                         "into smaller pieces."))
    heap = m.get("js_heap_mb")
    if heap is not None and heap > 100:
        problems.append(("info", "High JavaScript memory use", "js_heap_mb", f"{heap:g} MB of JavaScript heap",
                         "The page's scripts hold over 100 MB of memory. A fact to look at, not a defect by itself."))
    return [p for p in problems if p[2] not in limits] + budget_rules.findings(m, limits)


def _shown(values: list[Any]) -> str:
    return ", ".join(f"{v:g}" for v in values)


async def _load_again(page: Page, ctx: RunContext) -> dict[str, Any]:
    """One more load of the page's address on a tab of its own, measured the way the first one was. The tab the
    audit runs on is left as it is: the audits after this one still read it."""
    from ..crawler import settle
    from .monitor import PageMonitor

    session = ctx.session
    # The session closes every tab the app opens; this one is LeanQA's own.
    session._opening = True  # type: ignore[union-attr]
    try:
        fresh = await session.context.new_page()  # type: ignore[union-attr]
    finally:
        session._opening = False  # type: ignore[union-attr]
    monitor = PageMonitor(fresh, ctx)
    monitor.muted = True  # what this load fetches is not under test: the first load reported it
    try:
        if page.viewport_size:
            await fresh.set_viewport_size(page.viewport_size)
        await fresh.goto(page.url, wait_until="load", timeout=30_000)
        await settle(fresh)
        return await fresh.evaluate(js.PERF)
    finally:
        monitor.detach()
        try:
            await fresh.close()
        except Exception:
            pass


async def _remeasure(page: Page, ctx: RunContext) -> list[dict[str, Any]]:
    """The measures of ``REMEASURE`` more loads (fewer when one fails, none without a browser session)."""
    from ..context import RunCancelled

    if ctx.session is None:
        ctx.log(f"perf: {page.url} cannot be measured again: there is no browser session", "warning")
        return []
    more: list[dict[str, Any]] = []
    for _ in range(REMEASURE):
        await ctx.checkpoint()
        try:
            more.append(await _load_again(page, ctx))
        except RunCancelled:
            raise
        except Exception as exc:
            ctx.log(f"perf: measuring {page.url} again failed ({str(exc).splitlines()[0][:160]}); keeping the "
                    f"{len(more) + 1} measure(s) obtained", "warning")
            break
    return more


def _median(values: list[Any]) -> Any:
    """The median of the measures the browser gave (None when it gave none)."""
    given = [v for v in values if v is not None]
    return statistics.median_low(given) if given else None


async def _script_kb(page: Page, ctx: RunContext) -> float | None:
    """Bytes of script this page loaded on the wire, from the run's request log; None (said once) without a log."""
    log = getattr(ctx, "netlog", None)
    if log is None:
        if "budget-js-kb" not in ctx.notices:
            ctx.log("perf: the js_kb budget cannot be judged: capture_network is off, so there is no request log")
            ctx.notice("budget-js-kb", "The js_kb budget was not judged",
                       "It reads the run's request log, which is not kept while capture_network is off.",
                       url=page.url, level="info")
        return None
    await log.settle()  # sizes of requests that finished a moment ago are read in the background
    mine = page_requests(log.entries, urlsplit(page.url).path or "/")
    return round(sum(e["response_bytes"] or 0 for e in mine if e["resource_type"] == "script") / 1024, 1)


async def audit_perf(page: Page, ctx: RunContext) -> None:
    m: dict[str, Any] = await page.evaluate(js.PERF)
    dev = dev_server(ctx, page.url)
    declared = getattr(getattr(ctx, "spec", None), "budgets", None)
    limits = budget_rules.limits_for(declared.model_dump() if declared is not None else None,
                                     urlsplit(page.url).path or "/")
    if limits:
        ctx.log(f"perf: {page.url} has budgets: " + ", ".join(f"{k} {v[0]:g} ({v[1]})" for k, v in limits.items()))
        if "js_kb" in limits:
            kb = await _script_kb(page, ctx)
            if kb is not None:
                m["js_kb"] = kb
    entry = ctx.sitemap.get(url_key(page.url))
    if entry is not None:
        entry["perf"] = m
    ctx.perf_measures[url_key(page.url)] = m  # the image audit names the measured layout shift
    # One load is one sample: a busy machine or a stall shifts a timing that is fine on the next load. A timing that
    # looks bad is measured again, and what is judged is the median (page weight is no timing: one sample is enough).
    suspect = [p[2] for p in _perf_problems(m, limits) if p[2] in REMEASURABLE]
    samples = [m]
    conditions = getattr(ctx, "conditions", None)  # a throttle step slowed the network or the CPU on purpose
    if suspect and conditions:
        # The extra loads run on a tab of their own, which the throttle does not reach: their timings would not be
        # comparable, so a throttled page is judged on its one load.
        ctx.log(f"perf: {page.url} measured under throttling ({_conditions_text(conditions)}): judged on this load "
                "only, not measured again on an unthrottled tab")
    elif suspect:
        ctx.log(f"perf: {page.url} {', '.join(suspect)} looked bad on the first load; measuring it {REMEASURE} "
                "more times before filing")
        samples += await _remeasure(page, ctx)
    judged = ({**m, **{k: _median([s[k] for s in samples]) for k in REMEASURABLE}} if len(samples) > 1 else m)
    host = hostload.note(ctx)  # how loaded this machine was while the page was measured
    # The title says what is wrong and stays the same from page to page and run to run (exports group by it); the
    # measured value is in the description and in details.value.
    problems = _perf_problems(judged, limits)
    filed = {p[2] for p in problems}
    for metric in suspect:
        if metric not in filed:
            ctx.log(f"perf: {page.url} {metric} was {m[metric]:g} on the first load and "
                    f"{_shown([s[metric] for s in samples[1:] if s.get(metric) is not None])} when measured again: "
                    "not filed")
    for metric, (limit, source) in limits.items():
        value = judged.get(metric)
        if value is None:
            if metric != "js_kb":  # js_kb said why once
                ctx.log(f"perf: {page.url} {metric} is not known (the browser gave none, or nothing was clicked): "
                        f"not judged against its budget of {limit:g}")
        elif metric in filed:
            ctx.log(f"perf: {page.url} {metric} {value:g} is over its budget of {limit:g} ({source})")
        elif not (metric == "lcp" and not value):
            ctx.log(f"perf: {page.url} {metric} {value:g} is within its budget of {limit:g} ({source})")
    for severity, title, metric, measured, description in problems:
        extra: dict[str, Any] = {}
        if metric in limits and title == budget_rules.TITLES[metric]:
            extra["budget"], extra["budget_source"] = limits[metric]
        if metric in TIMINGS:
            values = [s[metric] for s in samples if s.get(metric) is not None]
            extra["samples"] = values
            if len(values) > 1:
                description += f" Median of {len(values)} loads ({_shown(values)})."
            if host is not None and host["busy"]:
                # The machine, not the app, may be what made it slow: information only.
                severity, extra["busy_host"] = "info", True
                description += hostload.busy_sentence(host)
                ctx.log(f"perf: {page.url} {metric} filed as info: this machine was busy (load {host['load1']:g} on "
                        f"{host['cpus']} CPUs)")
                hostload.busy_notice(ctx)
            else:
                ctx.log(f"perf: {page.url} {metric} filed at {severity}: samples {_shown(values)}")
        if dev and metric in DEV_TIMINGS:
            # A development server answers slowly by design (php -S serves one request at a time): information only.
            severity, extra["dev_server"] = "info", dev
            description += (f" Measured on a development server ({dev}), which does not show how fast the app is in "
                            "production; run it behind a real web server to measure this.")
            if "dev-server" not in ctx.notices:
                ctx.log(f"perf: {page.url} is served by {dev}: server timings reported as info")
                ctx.notice("dev-server", f"Speed measured on a development server ({dev})",
                           "Server response and page-load timings are reported as info only: a development server "
                           "is not what production runs.", level="info")
        if metric in ("transfer_kb", "requests") and title == budget_rules.TITLES[metric]:
            description += "\n" + _heavy(m)
        if host is not None:
            extra["host_load"] = host
        if conditions:
            extra["conditions"] = dict(conditions)
            description += f" Measured under throttling ({_conditions_text(conditions)}), as the scenario asked."
        # A throttled measurement is its own finding: it must not be compared with, or close, the normal one.
        under = f"|{_conditions_text(conditions)}" if conditions else ""
        await ctx.add_issue("perf", severity, title, f"Measured: {measured}. {description}", page=page,
                            details={"metrics": m, "metric": metric, "value": judged[metric], "measured": measured,
                                     **extra},
                            fingerprint=f"perf|{title}|{url_key(page.url)}|{ctx.viewport}{under}")


def _conditions_text(conditions: dict[str, Any]) -> str:
    """"network slow-3g, CPU 4x slower" for a throttle step's conditions."""
    parts = []
    network = conditions.get("network")
    if network:
        parts.append(f"network {network}" if isinstance(network, str) else "custom network")
    if (conditions.get("cpu") or 1) > 1:
        parts.append(f"CPU {conditions['cpu']:g}x slower")
    return ", ".join(parts) or "throttled"


def _heavy(m: dict[str, Any]) -> str:
    lines = [f"- {item['kb']} KB  {item['url']}" for item in m.get("heavy", [])]
    return f"{m['requests']} requests. Largest resources:\n" + "\n".join(lines) if lines else f"{m['requests']} requests."


# --- layout ----------------------------------------------------------------
async def audit_layout(page: Page, ctx: RunContext) -> None:
    data: dict[str, Any] = await page.evaluate(js.LAYOUT)
    if data["overflow"] > 2:
        offenders = data["offenders"]
        listing = "\n".join(f"- {o['selector']} (sticks out {o['over']}px)" for o in offenders)
        await ctx.add_issue(
            "layout", "medium", f"Page scrolls sideways on {ctx.viewport}",
            f"Content is {data['overflow']}px wider than the {data['viewport']}px viewport, so users must scroll "
            "horizontally."
            + (f"\n\nElements causing it:\n{listing}" if listing else ""),
            page=page, highlight=offenders[0]["selector"] if offenders else None, details=data,
            fingerprint=f"layout|overflow|{url_key(page.url)}|{ctx.viewport}",
            elements=[o["selector"] for o in offenders],
        )
    if data["small_count"] >= 3:
        groups: list[tuple[str, list[dict[str, Any]]]] = [("", data["small"])]
        if ctx.scope_selectors:
            from ..context import inside_scope

            inside = await inside_scope(page, [s["selector"] for s in data["small"]], ctx.scope_selectors)
            groups = [(origin, group) for origin, group in (
                ("own", [s for s, f in zip(data["small"], inside, strict=False) if f]),
                ("third_party", [s for s, f in zip(data["small"], inside, strict=False) if not f])) if group]
        for origin, small in groups:
            count = data["small_count"] if not origin else len(small)
            if origin == "own" and count < 3 and len(groups) > 1:
                continue
            listing = "\n".join(f"- {s['selector']} {s['size']} “{s['text']}”" for s in small)
            await ctx.add_issue(
                "layout", "low", "Tap targets are smaller than 24×24px on mobile",
                f"{count} small controls are hard to hit with a finger.\n\n{listing}",
                page=page, highlight=small[0]["selector"],
                details={**data, "small": small, **({"origin": origin} if origin else {}), "count": count},
                fingerprint=f"layout|tap|{url_key(page.url)}" + (f"|{origin}" if origin and origin != "own" else ""),
                elements=[s["selector"] for s in small],
            )


# --- images ----------------------------------------------------------------
def blur_score(data: bytes) -> float | None:
    """Variance of a Laplacian-style edge filter. Low values mean few sharp edges, i.e. a blurry image."""
    try:
        image = Image.open(io.BytesIO(data)).convert("L")
        if min(image.size) < 64:
            return None
        image.thumbnail((512, 512))
        edges = image.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128))
        box = (2, 2, edges.width - 2, edges.height - 2)
        return float(ImageStat.Stat(edges.crop(box)).var[0])
    except Exception:
        return None


async def audit_images(page: Page, ctx: RunContext) -> None:
    images: list[dict[str, Any]] = await page.evaluate(js.IMAGES)
    suspects: list[dict[str, Any]] = []
    for img in images:
        if img.get("hidden"):
            continue  # in a closed modal or a collapsed panel: nobody sees it, whatever it holds
        if not img["visible"] and not (img["complete"] and img["nw"] == 0):
            continue
        name = img["src"].split("?")[0].rsplit("/", 1)[-1][:60] or "image"
        if img["complete"] and img["nw"] == 0 and not img["src"].startswith("data:"):
            await ctx.add_issue(
                "image", "medium", f"Broken image: {name}", f"The image did not load.\n\nSource: {img['src']}",
                page=page, highlight=img["selector"], details=img, fingerprint=f"image|{img['src']}",
            )
            continue
        if img["svg"] or not img["nw"] or img["w"] < 40:
            continue
        if img["w"] > img["nw"] * 1.6 and img["w"] - img["nw"] > 80:
            await ctx.add_issue(
                "image", "low", f"Low-resolution image stretched: {name}",
                f"The file is {img['nw']}×{img['nh']}px but is displayed at {img['w']}×{img['h']}px, so it looks soft.",
                page=page, highlight=img["selector"], details=img, fingerprint=f"image|upscaled|{img['src']}",
            )
        natural, shown = img["nw"] / max(img["nh"], 1), img["w"] / max(img["h"], 1)
        if img["fit"] == "fill" and abs(natural - shown) / natural > 0.12:
            await ctx.add_issue(
                "image", "medium", f"Distorted image: {name}",
                f"The image is squashed or stretched: its real ratio is {natural:.2f} but it is shown at {shown:.2f}.",
                page=page, highlight=img["selector"], details=img, fingerprint=f"image|distorted|{img['src']}",
            )
        if img["nw"] > 1600 and img["nw"] * img["nh"] > 6 * max(img["w"] * img["h"], 1):
            await ctx.add_issue(
                "image", "low", f"Oversized image: {name}",
                f"A {img['nw']}×{img['nh']}px file is shown at only {img['w']}×{img['h']}px. Serving a smaller "
                "file would load faster.",
                page=page, highlight=img["selector"], details=img, fingerprint=f"image|oversized|{img['src']}",
            )
        if img["w"] >= 200 and img["h"] >= 120 and img["src"].startswith("http") and ctx.allowed(img["src"]):
            suspects.append(img)

    for img in suspects[:8]:  # sharpness needs the bytes; keep the number of downloads small
        cache_key = f"blur|{img['src']}"
        if cache_key in ctx.checked_links:
            continue
        ctx.checked_links[cache_key] = 1
        try:
            response = await page.context.request.get(img["src"], timeout=8000)
            body = await response.body() if response.ok else b""
        except Exception:
            continue
        score = blur_score(body) if body else None
        if score is None or score >= BLUR_THRESHOLD:
            continue
        verdict = await _vision_image_verdict(ctx, body, img)
        if verdict is False:
            continue  # the model looked and found it fine
        name = img["src"].split("?")[0].rsplit("/", 1)[-1][:60]
        note = "A vision model confirmed it." if verdict else "Detected locally from edge sharpness."
        await ctx.add_issue(
            "image", "medium" if verdict else "low", f"Image looks blurry: {name}",
            f"The image has very little fine detail (sharpness score {score:.1f}, expected above {BLUR_THRESHOLD:.0f}). "
            f"{note}",
            page=page, highlight=img["selector"], details={**img, "sharpness": round(score, 1), "confirmed_by_ai": bool(verdict)},
            fingerprint=f"image|blurry|{img['src']}",
        )
    shown = [img for img in images if not img.get("hidden") and img["visible"] and img["complete"] and img["nw"]]
    await _image_weight(page, ctx, shown)
    await _image_text(page, ctx)


# --- image weight, loading and text inside images ----------------------------------------------------------------
# Each rule files one issue per page that lists the images (the same file used twice is one entry). The network audit
# already files a file of IMAGE_LOW_BYTES or more on the wire, whatever it is shown at, so the rule on weight for the
# shown size leaves those out and only judges the files below that line.
HEAVY_MIN_BYTES = 50 * 1024  # a smaller file costs little whatever it is shown at
HEAVY_BYTES_PER_PIXEL = 2.0  # a photo is well under 1 byte per shown pixel; 2 or more is a file made for a larger box
OLD_FORMAT_MIN_BYTES = 100 * 1024  # WebP/AVIF save a quarter to a half: under this that is a few KB, not worth a note
GIF_VIDEO_MIN_BYTES = 200 * 1024  # an animated GIF is many times the size of the same clip as MP4 or WebM
MAX_GIF_PROBES = 4  # GIFs fetched per page to tell a still from an animation
SHIFT_MIN_PX = 48  # smaller pictures (icons, avatars) move the page too little to matter
LAZY_MIN_BYTES = 30 * 1024  # a picture lighter than this loads at once without costing the first screen anything
FAR_BELOW_VIEWPORTS = 2.0  # more than one viewport height under the fold: its top is past two screen heights
MAX_IMAGES_LISTED = 8
TEXT_MIN_SIZE = (120, 40)  # a smaller picture is an icon or a logo mark: its text is not a sentence to read
TEXT_MIN_WORDS = 3  # words of 2 letters or more ...
TEXT_MIN_LETTERS = 12  # ... or this many letters: below both, the reading is a logo name or noise
TEXT_MIN_SCORE = 0.8  # mean confidence of the lines read; textures and photos read as letters score lower
TEXT_PER_PAGE = 6  # pictures read per page and per run: one is about half a second of work on a modest machine
TEXT_PER_RUN = 40
TEXT_SHOWN = 80  # characters of what was read that an issue quotes per picture
RASTER_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF"}
RASTER_EXTENSIONS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".gif": "GIF"}


def _image_format(src: str, content_type: str) -> str:
    """PNG, JPEG, GIF for the old raster formats, else the empty string (WebP, AVIF, SVG and unknown are fine)."""
    kind = RASTER_FORMATS.get((content_type or "").split(";")[0].strip().lower())
    if kind:
        return kind
    path = urlsplit(src).path.lower()
    return next((name for ext, name in RASTER_EXTENSIONS.items() if path.endswith(ext)), "")


def _image_name(src: str) -> str:
    return src.split("?")[0].rsplit("/", 1)[-1][:60] or "image"


def _listing(items: list[dict[str, Any]], render: Callable[[dict[str, Any]], str]) -> str:
    lines = [f"- {render(item)}" for item in items[:MAX_IMAGES_LISTED]]
    if len(items) > MAX_IMAGES_LISTED:
        lines.append(f"- and {len(items) - MAX_IMAGES_LISTED} more")
    return "\n".join(lines)


async def _file_images(page: Page, ctx: RunContext, rule: str, severity: str, title: str, description: str,
                       items: list[dict[str, Any]], **extra: Any) -> None:
    await ctx.add_issue(
        "image", severity, title, description, page=page, highlight=items[0].get("selector") or None,
        elements=[i["selector"] for i in items[:MAX_IMAGES_LISTED] if i.get("selector")],
        details={"rule": rule, "total": len(items), "images": items[:MAX_IMAGES_LISTED], **extra},
        fingerprint=f"image|{rule}|{url_key(page.url)}")
    ctx.log(f"images: {page.url} {rule}: {len(items)} image(s) filed at {severity}")


def _unique(images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per file: a logo used six times is one finding, not six."""
    seen: dict[str, dict[str, Any]] = {}
    for img in images:
        seen.setdefault(img["src"], img)
    return list(seen.values())


async def _animated(page: Page, ctx: RunContext, img: dict[str, Any]) -> bool | None:
    """Is this GIF an animation? One GET of the file on the project's own hosts; None when it cannot be told."""
    key = f"gif|{img['src']}"
    if key not in ctx.checked_links:
        ctx.checked_links[key] = 0
        if not (img["src"].startswith("http") and ctx.allowed(img["src"])):
            return None
        try:
            response = await page.context.request.get(img["src"], timeout=8000)
            body = await response.body() if response.ok else b""
            frames = getattr(Image.open(io.BytesIO(body)), "n_frames", 1) if body else 0
        except Exception:
            return None
        ctx.checked_links[key] = 2 if frames > 1 else 1
    return {0: None, 1: False, 2: True}[ctx.checked_links[key]]


async def _image_weight(page: Page, ctx: RunContext, images: list[dict[str, Any]]) -> None:
    """Weight, format, reserved space and loading of the pictures the page shows."""
    log = getattr(ctx, "netlog", None)
    kinds = {e["url"]: e.get("content_type") or "" for e in (log.entries if log is not None else [])}
    files = _unique([i for i in images if not i["svg"] and not i["src"].startswith("data:")])
    for img in files:
        img["format"] = _image_format(img["src"], kinds.get(img["src"], ""))
    old = [i for i in files if i["format"] in ("PNG", "JPEG", "GIF") and (i.get("bytes") or 0) >= OLD_FORMAT_MIN_BYTES
           and not i["in_picture"]]
    animated: list[dict[str, Any]] = []
    for img in [i for i in old if i["format"] == "GIF"][:MAX_GIF_PROBES]:
        if img["bytes"] >= GIF_VIDEO_MIN_BYTES and await _animated(page, ctx, img):
            animated.append(img)
    heavy = []
    for img in files:
        size, area = img.get("bytes"), img["w"] * img["h"] * img["dpr"] ** 2
        if img in animated:
            ctx.log(f"images: {_image_name(img['src'])} is an animation: its weight is its frames, left to the "
                    "animated-gif rule")
            continue
        if not size or area <= 0 or not HEAVY_MIN_BYTES <= size < net.IMAGE_LOW_BYTES:
            continue  # unknown is never judged; a file from IMAGE_LOW_BYTES up is the network audit's finding
        if img["nw"] > 1600 and img["nw"] * img["nh"] > 6 * img["w"] * img["h"]:
            continue  # "Oversized image" already says this file is far larger than its box
        density = size / area
        if density > HEAVY_BYTES_PER_PIXEL:
            heavy.append({**img, "bytes_per_pixel": round(density, 1)})
    if heavy:
        heavy.sort(key=lambda i: -i["bytes_per_pixel"])
        await _file_images(
            page, ctx, "heavy-for-size", "low", "Images weigh more than their size on the page needs",
            f"{len(heavy)} image(s) cost more than {HEAVY_BYTES_PER_PIXEL:g} bytes for every pixel they are shown "
            "at (a photo is usually well under 1), so the file holds detail the page never shows. Serve a file made "
            "for the displayed size (and a larger one for high-density screens through srcset).\n\n"
            + _listing(heavy, lambda i: f"{net.kb(i['bytes'])} shown at {i['w']}x{i['h']}px "
                       f"({i['bytes_per_pixel']:g} bytes per pixel): {_image_name(i['src'])}"), heavy)
    else:
        ctx.log(f"images: {page.url} weight for the shown size: nothing over {HEAVY_BYTES_PER_PIXEL:g} bytes per "
                f"pixel ({len([i for i in files if i.get('bytes')])} file(s) of known weight)")

    if animated:
        old = [i for i in old if i not in animated]
        await _file_images(
            page, ctx, "animated-gif", "low", "Animated GIFs where a video would be far smaller",
            f"{len(animated)} animated GIF(s) of {net.kb(GIF_VIDEO_MIN_BYTES)} or more. The same clip as an MP4 or WebM "
            "video is a fraction of the size and can be paused by the visitor.\n\n"
            + _listing(animated, lambda i: f"{net.kb(i['bytes'])}: {_image_name(i['src'])}"), animated)
    if old:
        old.sort(key=lambda i: -i["bytes"])
        total = sum(i["bytes"] for i in old)
        await _file_images(
            page, ctx, "old-format", "info", "Images in an old format where WebP or AVIF would be smaller",
            f"{len(old)} PNG, JPEG or GIF file(s) of {net.kb(OLD_FORMAT_MIN_BYTES)} or more ({net.kb(total)} in all). "
            "Every current browser reads WebP and AVIF, which are typically a quarter to a half smaller for the same "
            "picture.\n\n" + _listing(old, lambda i: f"{net.kb(i['bytes'])} {i['format']}: {_image_name(i['src'])}"),
            old, total_bytes=total)

    unreserved = [i for i in files if not i["reserved"] and i["w"] >= SHIFT_MIN_PX and i["h"] >= SHIFT_MIN_PX]
    if unreserved:
        perf = ctx.perf_measures.get(url_key(page.url)) or (ctx.sitemap.get(url_key(page.url)) or {}).get("perf") or {}
        cls = perf.get("cls")
        ctx.log(f"images: {page.url} no-dimensions: " + (f"the speed audit measured a layout shift of {cls:g}"
                if cls is not None else "no layout shift measured (the speed audit did not run on this page)"))
        measured = f" The speed audit measured a layout shift of {cls:g} on this page." if cls is not None else ""
        await _file_images(
            page, ctx, "no-dimensions", "low", "Images without a width and height shift the page as they load",
            f"{len(unreserved)} image(s) have no width and height attributes, no aspect-ratio and no box of a fixed "
            "size, so the page does not know how much room to keep until each file arrives and the text below jumps."
            f"{measured}\n\n" + _listing(unreserved, lambda i: f"{_image_name(i['src'])} ({i['w']}x{i['h']}px)"),
            unreserved, cls=cls)

    first_lazy = await _first_screen_lazy(page, files)
    if first_lazy:
        await _file_images(
            page, ctx, "lazy-first-screen", "low", "Images in the first screen are loaded lazily",
            f"{len(first_lazy)} image(s) in the first screen carry loading=\"lazy\". The browser then waits to "
            "start them, which delays the largest paint; leave the first screen's pictures eager (the largest one "
            "can also use fetchpriority=\"high\").\n\n"
            + _listing(first_lazy, lambda i: f"{_image_name(i['src'])}" + (" (the largest paint)" if i["lcp"] else "")),
            first_lazy)
    far = [i for i in files if i["loading"] != "lazy" and (i.get("bytes") or 0) >= LAZY_MIN_BYTES
           and i["top"] > i["vh"] * FAR_BELOW_VIEWPORTS]
    if far:
        total = sum(i["bytes"] for i in far)
        await _file_images(
            page, ctx, "eager-below-fold", "info", "Images far below the first screen load at once",
            f"{len(far)} image(s) start more than one screen height below the fold without loading=\"lazy\" "
            f"({net.kb(total)} in all), so they compete with what the visitor sees first.\n\n"
            + _listing(far, lambda i: f"{net.kb(i['bytes'])} at {i['top']}px from the top: {_image_name(i['src'])}"),
            far, total_bytes=total)


async def _first_screen_lazy(page: Page, files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lazy pictures that start in the first screen, or that the browser chose as the largest paint."""
    try:
        lcp = await page.evaluate(js.IMAGE_LCP)
    except Exception:
        lcp = ""
    return [{**i, "lcp": bool(lcp) and i["selector"] == lcp} for i in files
            if i["loading"] == "lazy" and (i["top"] < i["vh"] or (lcp and i["selector"] == lcp))]


def text_in_image(lines: list[dict[str, Any]]) -> tuple[str, int, int, float] | None:
    """(text, words, letters, mean score) when the lines read are real text, else None. Words are runs of two or
    more letters, so a lone letter or digit read out of a texture is not one."""
    text = " ".join(str(line["text"]).strip() for line in lines if str(line.get("text", "")).strip())
    words = len(re.findall(r"[^\W\d_]{2,}", text))
    letters = sum(char.isalpha() for char in text)
    scores = [float(line.get("score") or 0) for line in lines]
    mean = sum(scores) / len(scores) if scores else 0.0
    if (words >= TEXT_MIN_WORDS or letters >= TEXT_MIN_LETTERS) and mean >= TEXT_MIN_SCORE:
        return text, words, letters, mean
    return None


async def _image_text(page: Page, ctx: RunContext) -> None:
    """Pictures that hold text and give a screen reader nothing: read with the local OCR (free, no model asked)."""
    candidates = _unique(await page.evaluate(js.IMAGE_TEXT))
    if not candidates:
        ctx.cover(page.url, "image-text", "done", "no picture with text and no alternative to read")
        return
    if not ocr.local_available():
        why = "the local OCR is not installed (pip install 'leanqa[ocr]')"
        ctx.cover(page.url, "image-text", "skipped", why)
        if not getattr(ctx, "image_text_noted", False):
            ctx.image_text_noted = True  # type: ignore[attr-defined]
            ctx.log(f"images: text inside {len(candidates)} picture(s) without a text alternative was not read: "
                    f"{why}; a model is never asked for this check")
        return
    seen: dict[str, Any] = getattr(ctx, "image_text_seen", None) or {}
    ctx.image_text_seen = seen  # type: ignore[attr-defined]
    candidates.sort(key=lambda c: (not c["control"], -(c["w"] * c["h"])))
    scroll = await page.evaluate("() => [window.scrollX, window.scrollY]")
    read, found, skipped = 0, [], 0
    for item in candidates:
        key = f"{item['kind']}|{item['src']}"
        if key not in seen:
            used = getattr(ctx, "image_text_used", 0)
            if read >= TEXT_PER_PAGE or used >= TEXT_PER_RUN:
                skipped += 1
                continue
            read += 1
            ctx.image_text_used = used + 1  # type: ignore[attr-defined]
            try:
                shot = await page.locator(item["selector"]).first.screenshot(timeout=3000)
            except Exception as exc:
                seen[key] = None
                ctx.log(f"images: {item['selector']} could not be captured for reading ({type(exc).__name__})")
                continue
            result = await ocr.read_text(shot, ctx.ai, run_id=ctx.run_id, project_id=ctx.project["id"],
                                         purpose="image_text", models=False)
            seen[key] = text_in_image(result.lines) if result.read else None
            ctx.log(f"images: {item['selector']} read: "
                    + (f"{len(result.lines)} line(s)" if result.read else result.note or "not read"))
        if seen[key] is not None:
            found.append({**item, "text": seen[key][0][:TEXT_SHOWN], "score": round(seen[key][3], 2)})
    await page.evaluate("([x, y]) => window.scrollTo(x, y)", scroll)
    ctx.cover(page.url, "image-text", "done")
    if skipped:
        ctx.log(f"images: {page.url} {skipped} picture(s) not read: the limit is {TEXT_PER_PAGE} a page and "
                f"{TEXT_PER_RUN} a run")
    if not found:
        return
    severity = "medium" if any(i["control"] for i in found) else "low"
    await _file_images(
        page, ctx, "text-in-image", severity, "Text inside an image has no text alternative",
        f"{len(found)} image(s) hold text that a screen reader cannot read: they have no alt text, aria-label or "
        "caption. The accessibility audit says an alternative is missing; this says what the image reads, so it "
        "can be written. Images that are the only content of a link or button leave that control without a name."
        "\n\n" + _listing(found, lambda i: f"{_image_name(i['src'])}"
                          + (f" (inside a {i['control']})" if i["control"] else "") + f": \"{i['text']}\""),
        found)


async def _vision_image_verdict(ctx: RunContext, body: bytes, img: dict[str, Any]) -> bool | None:
    """True = model agrees it is bad, False = model says fine, None = model not consulted."""
    if ctx.ai is None or not ctx.ai.vision_enabled:
        return None
    if ctx.vision_calls >= MAX_VISION_CALLS.get(ctx.ai.mode, 0):
        return None
    ctx.vision_calls += 1
    answer = await ctx.ai.ask_vision(
        "image_quality",
        'Is this website image blurry, pixelated or otherwise low quality to a normal visitor? '
        'Soft backgrounds and intentional gradients are fine. Answer with JSON only: {"bad": true|false, "why": "..."}',
        body, run_id=ctx.run_id, project_id=ctx.project["id"], json_mode=True, max_tokens=800,
    )
    parsed = parse_json(answer) if answer else None
    if not isinstance(parsed, dict) or "bad" not in parsed:
        return None
    return bool(parsed["bad"])


# --- links -----------------------------------------------------------------
def links_spec(ctx: RunContext) -> Any:
    """The project's ``audits.links`` (enabled, exclude), or the default."""
    from ...projectfile import LinksAudit

    return ctx.spec.audits.links_spec() if ctx.spec is not None else LinksAudit()


async def audit_links(page: Page, ctx: RunContext) -> None:
    """Probe the page's links. Never with a link that changes state (sign out, delete, a nonce-signed action), and
    first without the session's cookies: a link checker must not be able to end the session it runs in."""
    spec = links_spec(ctx)
    if not spec.enabled:
        ctx.cover(page.url, "links", "skipped", "turned off in leanqa.yml (audits.links: false)")
        return
    links: list[str] = await page.evaluate(js.LINKS)
    try:
        extra = await page.evaluate(js.LINK_DETAILS)
    except Exception:
        extra = {"escaped": [], "downloads": []}
    escaped = {item["url"]: item for item in extra.get("escaped") or []}
    for item in escaped.values():
        await _report_double_escaped(page, ctx, item)
    downloads = {url_key(u) for u in extra.get("downloads") or []} if ctx.signed_in else set()
    links = [*links, *[u for u in extra.get("downloads") or [] if ctx.signed_in]]
    check_external = bool(ctx.project_settings.get("check_external_links"))
    todo = []
    for link in links:
        if link in escaped:
            ctx.checked_links[url_key(link)] = 0  # reported as escaped twice; its address is not the meant one
            continue
        key = url_key(link)
        if key in ctx.checked_links or len(ctx.checked_links) >= MAX_LINKS_PER_RUN:
            continue
        internal = ctx.same_origin(link)
        if not internal and (not check_external or not ctx.allowed(link)):
            continue
        if unsafe_url(link) or ctx.excluded(link, spec.exclude):
            ctx.checked_links[key] = 0  # never requested, by any page of this run
            continue
        ctx.checked_links[key] = 0
        todo.append((link, key, internal))
    if not todo:
        return
    # Fewer requests at once when the project asks for a gentle pace or the app has rate-limited the test.
    gate = asyncio.Semaphore(8 if ctx.page_delay_ms < 1000 else 2)
    anonymous = await _anonymous_requests(page, ctx)

    identities: dict[str, str] = {}
    signed_as = f"signed in as {ctx.role}" if ctx.role else "signed in"

    async def fetch(link: str, method: str, *, signed: bool = False, **kwargs: Any) -> Any:
        client = page.context.request if signed else anonymous
        identities[link] = signed_as if signed else "signed out"
        return await getattr(client, method)(link, timeout=8000, **kwargs)

    async def probe(link: str, key: str, internal: bool) -> tuple[str, int, bool]:
        # A download link on a signed-in page is only meant for the signed-in account: checked with its session.
        signed = key in downloads
        async with gate:
            status = -1
            try:
                response = await fetch(link, "head", signed=signed, max_redirects=5)
                status = response.status
            except Exception:
                pass  # some servers mishandle HEAD; GET decides
            if status in (-1, 400, 403, 404, 405, 501) or status >= 500:
                try:
                    response = await fetch(link, "get", signed=signed, max_redirects=5)
                    status = response.status
                    if status >= 500 and internal:
                        from ..crawler import _body_excerpt

                        bodies[link] = _body_excerpt(await response.text())
                except Exception:
                    status = -1
            if internal and ctx.signed_in and status in (401, 403, 404) and not signed:
                # Refused without the session: some apps hide pages from visitors with a 404. Ask again as the
                # signed-in account; the link is known to be safe to open (checked above).
                try:
                    status = (await fetch(link, "get", signed=True, max_redirects=5)).status
                except Exception:
                    pass
            ctx.checked_links[key] = status
            if status == -1 and internal:  # did the app's own address redirect to somewhere dead?
                try:
                    first = await fetch(link, "get", max_redirects=0)
                    if 300 <= first.status < 400 and first.headers.get("location"):
                        moved[link] = urljoin(link, first.headers["location"])
                except Exception:
                    pass
            return link, status, internal

    moved: dict[str, str] = {}
    bodies: dict[str, str] = {}  # the start of a crashing internal page's answer
    try:
        results = await asyncio.gather(*(probe(*item) for item in todo))
    finally:
        if anonymous is not None:
            try:
                await anonymous.dispose()
            except Exception:
                pass
    for link, status, internal in results:
        if 0 < status < 400 or status in (401, 403, 429):
            continue
        where = "internal" if internal else "external"
        if status == -1 and link in moved:
            await ctx.add_issue(
                "link", "medium", f"A redirect leads to an address that does not answer: {link[:100]}",
                f"{link} redirects to {moved[link]}, where nothing answers. The redirect probably uses the wrong "
                "host or drops the port (for nginx: `absolute_redirect off;`, or `port_in_redirect` behind a "
                f"proxy).\n\nFound on: {page.url}",
                page=page, highlight=f'a[href="{_attr(link, page.url)}"]',
                details={"link": link, "redirect_to": moved[link], "status": status},
                fingerprint=f"badredirect|{link.split('?')[0]}",
            )
            continue
        if status >= 500 and internal:
            # The same defect the crawler reports when it opens the page: one issue, whoever finds it first.
            path = urlsplit(link).path or "/"
            excerpt = bodies.get(link, "")
            await ctx.add_issue(
                "network", "high", f"Page crashes with HTTP {status}: {path}",
                f"Opening {link} answers HTTP {status}: the server failed while building the page. It is linked "
                f"from {page.url}." + (f"\n\nFirst lines of the answer:\n{excerpt}" if excerpt else ""),
                url=link, page=page, highlight=f'a[href="{_attr(link, page.url)}"]',
                details={"link": link, "status": status, "body": excerpt, "found_on": page.url},
                fingerprint=f"server-error|{url_key(link)}",
            )
            continue
        if status == -1:
            severity, what = ("medium" if internal else "low"), "could not be reached"
        elif status >= 500:
            severity, what = ("high" if internal else "low"), f"returns a server error ({status})"
        else:
            severity, what = ("medium" if internal else "low"), f"is broken ({status})"
        who = identities.get(link, "signed out")
        await ctx.add_issue(
            "link", severity, f"Link {what}: {link[:110]}",
            f"An {where} link on this page {what} (checked {who}).\n\nLink: {link}\nFound on: {page.url}",
            page=page, highlight=f'a[href="{_attr(link, page.url)}"]',
            details={"link": link, "status": status, "checked_as": who},
            fingerprint=f"link|{url_key(link)}",
        )


async def _report_double_escaped(page: Page, ctx: RunContext, item: dict[str, Any]) -> None:
    """``href="/export?a=1&amp;amp;token=x"``: the browser reads a parameter named ``amp;token``, so the link
    does not do what it should, for every visitor. Reported; never requested (it may carry a token)."""
    names = [k for k in urlsplit(item["url"]).query.split("&") if k.lower().startswith("amp;")]
    await ctx.add_issue(
        "link", "medium", "Link address is HTML-escaped twice (&amp; inside the href)",
        f"The link «{item.get('text') or item['url']}» has href=\"{item['raw'][:200]}\": the HTML holds "
        "\"&amp;amp;\", so the address the browser uses has a literal \"&amp;\" and parameters named "
        f"{', '.join(n.split('=')[0] for n in names[:4]) or 'amp;…'}. The server does not see the parameters it "
        "expects (a nonce, an action), so the link fails. Escape the address once: esc_url() already escapes, so "
        "do not pass its result through esc_attr()/htmlspecialchars() again.\n\nFound on: " + page.url,
        page=page, highlight=item["selector"],
        details={"link": item["url"], "href": item["raw"][:300], "rule": "double-escaped-link"},
        fingerprint=f"link|double-escaped|{url_key(page.url)}|{item['raw'][:120]}", elements=[item["selector"]],
    )


async def _anonymous_requests(page: Page, ctx: RunContext) -> Any:
    """A request client that shares nothing with the browser (no cookies, no storage). Playwright's own when it can
    be made, else a plain HTTP client: links are never checked with the session's cookies by accident."""
    manager = getattr(ctx.session, "manager", None)
    try:
        playwright = await manager._pw() if manager is not None else None
    except Exception:
        playwright = None
    try:
        user_agent = await page.evaluate("() => navigator.userAgent")
    except Exception:
        user_agent = None
    if playwright is not None:
        try:
            return await playwright.request.new_context(ignore_https_errors=True, user_agent=user_agent)
        except Exception:
            pass
    return _PlainRequests(user_agent)


class _PlainResponse:
    def __init__(self, response: Any):
        self.status, self.headers, self._text = response.status_code, dict(response.headers), response.text

    async def text(self) -> str:
        return self._text


class _PlainRequests:
    """The few calls the link checker makes, over httpx, without cookies."""

    def __init__(self, user_agent: str | None):
        import httpx

        self._client = httpx.AsyncClient(verify=False, headers={"user-agent": user_agent} if user_agent else None)

    async def _send(self, method: str, link: str, timeout: float, max_redirects: int) -> _PlainResponse:
        response = await self._client.request(method, link, timeout=timeout / 1000,
                                              follow_redirects=max_redirects > 0)
        return _PlainResponse(response)

    async def head(self, link: str, *, timeout: float = 8000, max_redirects: int = 5) -> _PlainResponse:
        return await self._send("HEAD", link, timeout, max_redirects)

    async def get(self, link: str, *, timeout: float = 8000, max_redirects: int = 5) -> _PlainResponse:
        return await self._send("GET", link, timeout, max_redirects)

    async def dispose(self) -> None:
        await self._client.aclose()


def _attr(link: str, page_url: str) -> str:
    """Best effort at the raw href so the element can be highlighted."""
    parts, here = urlsplit(link), urlsplit(page_url)
    raw = link
    if parts.netloc == here.netloc:
        raw = parts.path + (f"?{parts.query}" if parts.query else "")
    return raw.replace('"', '\\"')


# --- SEO / document basics --------------------------------------------------
SEARCH_ONLY = {"Page has no meta description", "Page has no main heading (h1)"}


SIGNED_IN_PAGE_JS = """() => {
  const q = window.__leanqa;
  const words = /^(log|sign)[ -]?out$|^logout$|^sign off$/i;
  for (const el of document.querySelectorAll('a[href], button, [role=button], [role=menuitem], input[type=submit]')) {
    const text = ((el.innerText || el.value || el.getAttribute('aria-label') || '').trim()).slice(0, 40);
    if (words.test(text) || /(^|\\/)(logout|signout|sign-out|log-out)(\\/|$|\\?)/i.test(el.getAttribute('href') || '')) return true;
  }
  const form = document.querySelector('form[action*="logout" i], form[action*="signout" i], form[action*="sign-out" i]');
  return !!form;
}"""


async def _private_page(page: Page, ctx: RunContext) -> bool:
    """A sign-in screen, or a page seen signed in (by LeanQA or by the scenario): not one a search engine indexes."""
    from ..auth import SIGNIN_PATH

    if ctx.signed_in or ctx.scenario_signed_in or SIGNIN_PATH.search(urlsplit(page.url).path):
        return True
    if route_key(page.url) in ctx.private_paths:  # it sent a signed-out visitor to the sign-in page earlier
        return True
    try:
        if await page.locator("input[type=password]:visible").count():
            return True
        # Someone is signed in on this page (a session kept from an earlier run, a role's cookies): it offers to
        # sign out. A public page offers to sign in.
        return bool(await page.evaluate(SIGNED_IN_PAGE_JS))
    except Exception:
        return False


async def audit_seo(page: Page, ctx: RunContext) -> None:
    data: dict[str, Any] = await page.evaluate(js.SEO)
    data["viewport_meta"] = data.pop("viewport")  # "viewport" in issue details means the screen size tested
    entry = ctx.sitemap.get(url_key(page.url))
    if entry is not None:
        entry["title"] = data["title"]
    findings: list[tuple[str, str, str]] = []
    if not data["title"].strip():
        findings.append(("medium", "Page has no title", "The <title> is empty, so browser tabs, bookmarks and "
                         "search results show the raw address."))
    if not data["description"].strip():
        findings.append(("low", "Page has no meta description", "Search engines will invent a snippet for this page."))
    axe_ran = any(m[0] == url_key(page.url) and m[2] == "a11y" for m in ctx.audited)
    if not data["viewport_meta"]:
        findings.append(("medium", "No viewport meta tag", "Without <meta name=\"viewport\"> phones render the page "
                         "zoomed out like a desktop site."))
    if data["h1"] == 0 and not axe_ran:  # axe reports it as “Page should contain a level-one heading”
        findings.append(("low", "Page has no main heading (h1)", "Headings help screen readers and search engines."))
    elif data["h1"] > 1:
        findings.append(("info", f"Page has {data['h1']} h1 headings", "One main heading per page is the convention."))
    if findings and not ctx.project_settings.get("seo_behind_signin") and await _private_page(page, ctx):
        # Search engines never see a sign-in screen or what is behind it: snippets and headings for them are noise
        # there. A missing title or viewport still matters to the people using the page, so those stay.
        findings = [f for f in findings if f[1] not in SEARCH_ONLY and not f[1].endswith("h1 headings")]
    for severity, title, description in findings:
        # Missing title, description, viewport or h1 is usually the shared template: report it once, list pages.
        scope = _site(page.url)
        await ctx.add_issue("seo", severity, title, description, page=page, details=data,
                            fingerprint=f"seo|{title.split('(')[0][:30]}|{scope}")
    await _seo_depth(page, ctx)


# --- SEO depth: canonical, indexing, social cards, language alternates, structured data, robots.txt, sitemap ---
# A local address is never indexed, so what only matters to search engines is information there (the same way
# missing security headers are); a malformed structured-data block or hreflang value is a bug wherever it is.
SEO_MEDIUM, SEO_LOW, SEO_INFO = "medium", "low", "info"
HREFLANG = re.compile(r"^(x-default|[a-z]{2,3}(-[a-z]{4})?(-([a-z]{2}|\d{3}))?)$", re.I)  # shape: ll, ll-CC, ll-Script-CC
OG_TAGS = ("og:title", "og:description", "og:image")
MAX_JSON_LD = 20  # blocks parsed per page
MAX_SITE_FILE = 2_000_000  # characters of robots.txt or a sitemap that are read
SITE_FILE_TIMEOUT_MS = 8000
SEO_DEPTH_JS = r"""() => {
  const abs = (v) => { try { return new URL(v, document.baseURI).href; } catch (e) { return ''; } };
  const hrefOf = (el) => ((el.getAttribute('href') || '').trim() ? abs(el.getAttribute('href').trim()) : '');
  const meta = (attr, name) => (document.querySelector('meta[' + attr + '="' + name + '" i]') || {}).content || '';
  const nav = new Set();
  document.querySelectorAll('nav a[href], header a[href], [role="navigation"] a[href]').forEach((a) => {
    const href = hrefOf(a);
    if (/^https?:/.test(href)) nav.add(href.split('#')[0]);
  });
  const og = {};
  ['og:title', 'og:description', 'og:image'].forEach((p) => { og[p] = meta('property', p).trim(); });
  return {
    robots: (meta('name', 'robots') + ',' + meta('name', 'googlebot')).toLowerCase(),
    canonicals: Array.from(document.querySelectorAll('link[rel~="canonical" i]')).map(hrefOf).filter(Boolean),
    og,
    alternates: Array.from(document.querySelectorAll('link[rel~="alternate" i][hreflang]'))
      .map((l) => ({lang: (l.getAttribute('hreflang') || '').trim(), href: hrefOf(l)})),
    json_ld: Array.from(document.querySelectorAll('script[type="application/ld+json" i]'))
      .slice(0, 20).map((s) => (s.textContent || '').slice(0, 200000)),
    nav: Array.from(nav).slice(0, 300),
  };
}"""


def _seo_severity(url: str, severity: str) -> str:
    return SEO_INFO if _local(url) else severity


def robots_rules(text: str) -> tuple[bool, list[str]]:
    """(does the group for every crawler forbid the whole site, the sitemap addresses declared). Per the robots
    exclusion standard a group lists its agents first, then its rules; a matching ``Allow: /`` wins over the
    ``Disallow: /`` of the same group."""
    groups: dict[str, set[tuple[str, str]]] = {}
    agents: list[str] = []
    in_rules = False
    sitemaps: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if not line or not _:
            continue
        if key == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(value.lower())
            groups.setdefault(value.lower(), set())
        elif key in ("allow", "disallow"):
            in_rules = True
            for agent in agents:
                groups[agent].add((key, value))
        elif key == "sitemap" and value:
            sitemaps.append(value)
    everyone = groups.get("*", set())
    return ("disallow", "/") in everyone and ("allow", "/") not in everyone, sitemaps


def sitemap_problem(text: str, content_type: str = "") -> str:
    """Why ``text`` is not a sitemap ("" when it is one): XML whose root is a urlset or a sitemapindex."""
    body = text.lstrip("\ufeff \t\r\n")
    if "html" in content_type.lower() or re.match(r"<(!doctype html|html)\b", body[:200], re.I):
        return "it is not XML (it is an HTML page)"
    if body[:1] != "<":
        return "it is not XML"
    if "<!doctype" in body[:2000].lower() or "<!entity" in body[:4000].lower():
        return "it declares a document type or entities, which a sitemap does not need"
    try:
        root = ElementTree.fromstring(body[:MAX_SITE_FILE])
    except (ElementTree.ParseError, ValueError) as exc:
        return f"it is not well-formed XML ({str(exc)[:80]})"
    name = root.tag.rpartition("}")[2]
    if name not in ("urlset", "sitemapindex"):
        return f"its root element is <{name}>, not <urlset> or <sitemapindex>"
    return ""


def _seo_state(ctx: RunContext) -> dict[str, Any]:
    """What the pages audited so far showed: who links to whom from the navigation, and which pages are noindex."""
    state = getattr(ctx, "_seo_state", None)
    if state is None:
        state = {"linked": {}, "noindex": {}}
        ctx._seo_state = state  # type: ignore[attr-defined]
    return state


async def _file_noindex_linked(ctx: RunContext, key: str, page: Page) -> None:
    """A page that asks not to be indexed but is part of the site's navigation: probably a mistake. Filed once the
    navigation of a different page is seen to link to it (that page may be audited before or after it)."""
    state = _seo_state(ctx)
    url = state["noindex"].get(key)
    sources = state["linked"].get(key, set()) - {key}
    if url is None or not sources:
        return
    ctx.say_once(f"seo-noindex:{key}", f"seo: {url} is marked noindex and the navigation of {len(sources)} other "
                 "page(s) links to it")
    await ctx.add_issue(
        "seo", SEO_INFO, "Page linked from the navigation is marked noindex",
        "The page's robots meta tag keeps it out of search results, yet the site's own navigation links to it. "
        "That is right for a page like a cart or an account area; if it is meant to be found, remove noindex.",
        url=url, page=page, details={"linked_from": sorted(sources)[:10]},
        fingerprint=f"seo|noindex-linked|{key}")


def _not_filed_locally(ctx: RunContext, url: str, scope: str, rule: str) -> None:
    """A rule that only matters to search engines once the site is public: a local address never files it. The run
    log says it was seen and the coverage says it was skipped, so a clean report is not read as "checked and fine"."""
    ctx.say_once(f"seo-local:{rule}:{scope}", f"seo: {scope}: {rule}; not filed on a local address, checked once "
                 "the site is deployed")
    check = "seo-" + re.sub(r"[^a-z0-9]+", "-", rule.lower()).strip("-")
    ctx.cover(url, check, "deferred", "a local address is not indexed; checked once the site is deployed")


async def _site_files(page: Page, ctx: RunContext) -> None:
    """robots.txt and the sitemap of this origin, read once per run with a GET that carries no cookies."""
    parts = urlsplit(page.url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if not ctx.same_origin(page.url) or not ctx.allowed(origin):
        return
    if not ctx.say_once(f"seo-files:{origin}", f"seo: reading robots.txt and the sitemap of {origin} (once per run)"):
        return
    client = await _anonymous_requests(page, ctx)

    async def read(path: str) -> tuple[int, str, str]:
        try:
            response = await client.get(urljoin(origin, path), timeout=SITE_FILE_TIMEOUT_MS, max_redirects=5)
            kind = response.headers.get("content-type", "")
            text = (await response.text())[:MAX_SITE_FILE] if response.status < 300 else ""
            return response.status, text, kind
        except Exception as exc:
            ctx.log(f"seo: {origin}{path} could not be fetched ({str(exc).splitlines()[0][:100] if str(exc) else ''})")
            return 0, "", ""

    try:
        status, text, kind = await read("/robots.txt")
        # A single-page app answers every path with its front page: that is no robots file.
        is_file = 200 <= status < 300 and "html" not in kind.lower() and text.lstrip()[:1] != "<"
        declared: list[str] = []
        if not is_file:
            ctx.log(f"seo: {origin}/robots.txt is missing (status {status})")
            if _local(origin):
                _not_filed_locally(ctx, page.url, origin, "robots.txt is missing")
            else:
                await ctx.add_issue(
                    "seo", SEO_INFO, "robots.txt is missing",
                    "Without /robots.txt crawlers assume everything may be fetched, and there is nowhere to point "
                    "them at the sitemap.", url=origin + "/robots.txt", page=page, details={"status": status},
                    fingerprint=f"seo|robots-missing|{origin}")
        else:
            blocks_all, declared = robots_rules(text)
            ctx.log(f"seo: {origin}/robots.txt read: blocks every crawler: {blocks_all}, "
                    f"{len(declared)} sitemap(s) declared")
            if blocks_all:
                await ctx.add_issue(
                    "seo", _seo_severity(origin, SEO_MEDIUM), "robots.txt blocks the whole site",
                    "The rules for every crawler (User-agent: *) say Disallow: /, so search engines are told not to "
                    "fetch any page. That is right for a staging copy; on the live site it removes it from search "
                    "results.", url=origin + "/robots.txt", page=page, details={"excerpt": text[:400]},
                    fingerprint=f"seo|robots-blocks-all|{origin}")
        own: list[str] = []
        for entry in declared:
            address = urljoin(origin, entry)
            if urlsplit(address).netloc.lower() == parts.netloc.lower():
                own.append(address)
            else:
                ctx.log(f"seo: sitemap {address} is on another host: not requested")
        problems: list[str] = []
        for address in own[:3]:
            status, text, kind = await read(address)
            if not 200 <= status < 300:
                why = f"the server answered {status}" if status else "the server did not answer"
            else:  # a compressed sitemap is not unpacked here: an answer is taken as good
                why = "" if address.split("?")[0].endswith(".gz") else sitemap_problem(text, kind)
            ctx.log(f"seo: declared sitemap {address}: " + (why or "readable"))
            if why:
                problems.append(f"{address}: {why}")
        if problems:
            await ctx.add_issue(
                "seo", _seo_severity(origin, SEO_LOW), "The declared sitemap cannot be read",
                "robots.txt names a sitemap that crawlers cannot use:\n" + "\n".join(f"- {p}" for p in problems),
                url=origin + "/robots.txt", page=page, details={"problems": problems},
                fingerprint=f"seo|sitemap-broken|{origin}")
        elif not own:
            status, text, kind = await read("/sitemap.xml")
            why = sitemap_problem(text, kind) if 200 <= status < 300 else f"the server answered {status}"
            ctx.log(f"seo: {origin}/sitemap.xml (not declared in robots.txt): " + (why or "readable"))
            if why and _local(origin):
                _not_filed_locally(ctx, page.url, origin, "sitemap.xml is missing")
            elif why:
                await ctx.add_issue(
                    "seo", SEO_INFO, "sitemap.xml is missing",
                    "No sitemap is declared in robots.txt and /sitemap.xml is not one (" + why + "). A sitemap helps "
                    "search engines find every page.", url=origin + "/sitemap.xml", page=page,
                    details={"reason": why}, fingerprint=f"seo|sitemap-missing|{origin}")
    finally:
        try:
            await client.dispose()
        except Exception:
            pass


async def _seo_depth(page: Page, ctx: RunContext) -> None:
    url = page.url
    key = url_key(url)
    site = _site(url)
    try:
        await _site_files(page, ctx)
    except Exception as exc:  # the site files are a bonus: a failure here must not hide the page's own findings
        ctx.log(f"seo: robots.txt and sitemap were not checked ({str(exc).splitlines()[0][:100] if str(exc) else ''})",
                "warning")
    data: dict[str, Any] = await page.evaluate(SEO_DEPTH_JS)
    private = not ctx.project_settings.get("seo_behind_signin") and await _private_page(page, ctx)
    if private:
        ctx.log(f"seo: {url} is a sign-in screen or sits behind one: canonical, social cards, language alternates and "
                "indexing are not judged (search engines never see it)")
    else:
        state = _seo_state(ctx)
        for target in data["nav"]:
            state["linked"].setdefault(url_key(target), set()).add(key)
        noindex = "noindex" in data["robots"] or bool(re.search(r"(^|,)\s*none\s*(,|$)", data["robots"]))
        if noindex:
            state["noindex"][key] = url
        await _file_noindex_linked(ctx, key, page)
        for target in data["nav"]:
            if url_key(target) in state["noindex"]:
                await _file_noindex_linked(ctx, url_key(target), page)

        canonicals: list[str] = data["canonicals"]
        if len(canonicals) > 1:
            await ctx.add_issue(
                "seo", SEO_LOW, "Page has more than one canonical link",
                "Search engines ignore every canonical when they disagree:\n" + "\n".join(f"- {c}" for c in canonicals),
                page=page, details={"canonicals": canonicals}, fingerprint=f"seo|canonical-many|{key}")
        elif not canonicals and not noindex:
            if _local(url):
                _not_filed_locally(ctx, url, site, "Page has no canonical link")
            else:
                await ctx.add_issue(
                    "seo", SEO_LOW, "Page has no canonical link",
                    "Without <link rel=\"canonical\"> the same page reached through other addresses (tracking "
                    "parameters, www or not, a trailing slash) can compete with itself in search results.",
                    page=page, details={"canonicals": []}, fingerprint=f"seo|canonical-missing|{site}")
        elif canonicals:
            host = (urlsplit(canonicals[0]).hostname or "").lower()
            if host and host != (urlsplit(url).hostname or "").lower():
                await ctx.add_issue(
                    "seo", _seo_severity(url, SEO_MEDIUM), "Canonical link points to another host",
                    f"The canonical address is on {host}, not on this site, so search engines are asked to index "
                    f"that copy instead of this page: {canonicals[0]}. A copied production or template address is the "
                    "usual cause.", page=page, details={"canonical": canonicals[0], "canonical_host": host},
                    fingerprint=f"seo|canonical-host|{key}")
        if not noindex:
            absent = [tag for tag in OG_TAGS if not data["og"].get(tag)]
            if absent and _local(url):
                _not_filed_locally(ctx, url, site, "Open Graph tags are missing")
            elif absent:
                await ctx.add_issue(
                    "seo", SEO_LOW, "Open Graph tags are missing",
                    "Links to this page shared in chats and social networks show no proper card without: "
                    + ", ".join(absent) + ".", page=page, details={"missing": absent},
                    fingerprint=f"seo|og|{site}")
        alternates: list[dict[str, str]] = data["alternates"]
        if alternates:
            bad = sorted({a["lang"] for a in alternates if not HREFLANG.match(a["lang"])})
            if bad:
                await ctx.add_issue(
                    "seo", SEO_LOW, "hreflang values are not valid language tags",
                    "Search engines ignore alternates whose language is not a language code (en, en-GB, zh-Hant, "
                    "x-default): " + ", ".join(f"“{b}”" for b in bad[:6]) + ".", page=page,
                    details={"invalid": bad}, fingerprint=f"seo|hreflang-invalid|{site}")
            own = {key} | {url_key(c) for c in canonicals}
            if not any(a["href"] and url_key(a["href"]) in own for a in alternates):
                await ctx.add_issue(
                    "seo", SEO_LOW, "hreflang list does not include the page itself",
                    "Each language version must list all versions, itself included; without the self reference "
                    "search engines may ignore the whole set.", page=page,
                    details={"alternates": alternates[:10]}, fingerprint=f"seo|hreflang-self|{key}")
    broken: list[str] = []
    for block in data["json_ld"][:MAX_JSON_LD]:
        try:
            json.loads(block)
        except ValueError as exc:
            broken.append(str(exc)[:100])
    if broken:
        await ctx.add_issue(
            "seo", SEO_LOW, "Structured data (JSON-LD) is not valid JSON",
            f"{len(broken)} of {len(data['json_ld'])} JSON-LD block(s) do not parse, so search engines read no "
            "structured data from them:\n" + "\n".join(f"- {b}" for b in broken[:5]),
            page=page, details={"errors": broken[:5]}, fingerprint=f"seo|json-ld|{key}")
    ctx.log(f"seo: {url}: canonical {len(data['canonicals'])}, hreflang {len(data['alternates'])}, "
            f"JSON-LD {len(data['json_ld'])} block(s) ({len(broken)} invalid), robots meta “{data['robots'].strip(',')}”")


# --- security ---------------------------------------------------------------
# --- security: headers, cookies, CSP, CORS, third-party tags (round 22) ------------------------------------------
# Severities. A hardening header the browser has a safe default for is info; a value that switches a protection off,
# or a cookie flag on a session, is low; a policy that lets any page run script, or a server that lets any site read
# with the visitor's credentials, is medium.
SEV_HEADER_MISSING = "info"
SEV_REFERRER_LEAK = "low"
SEV_COOP_ON_SIGNIN = "low"
SEV_SAMESITE_SESSION, SEV_SAMESITE_OTHER = "low", "info"  # browsers treat a missing SameSite as Lax
SEV_NONE_OPEN_SESSION, SEV_NONE_OPEN_OTHER = "medium", "low"  # browsers drop it: login or tracking breaks silently
SEV_CSP_INLINE = "medium"  # unsafe-inline without a nonce or hash lets injected script run
SEV_CSP_LOOSE = "low"
SEV_CSP_GAP = "info"
SEV_CORS_REFLECT = "medium"  # any site can read the visitor's logged-in answers
SEV_CORS_WILDCARD = "low"  # browsers refuse "*" with credentials: a wrong setting, not yet a hole
SEV_SRI = "low"
SEV_BLANK = "low"  # modern browsers already treat target=_blank as noopener
_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3}
SESSION_WORDS = ("sess", "token", "auth", "sid", "jwt")  # the words the cookie-flag rule above also looks for
# Vendors whose files change without notice and say so: pinning a hash would break the site, so they are not asked.
NO_SRI_HOSTS = ("googletagmanager.com", "google-analytics.com", "connect.facebook.net", "js.stripe.com",
                "www.google.com/recaptcha", "www.gstatic.com/recaptcha", "static.cloudflareinsights.com",
                "js.hs-scripts.com", "js.hsforms.net", "widget.intercom.io", "cdn.segment.com")

SECURITY_EXTRA_JS = r"""
() => {
  const here = location.origin;
  const other = (value) => {
    try {
      const u = new URL(value, document.baseURI);
      return /^https?:$/.test(u.protocol) && u.origin !== here ? u : null;
    } catch (e) { return null; }
  };
  const no_integrity = [];
  for (const el of document.querySelectorAll('script[src], link[rel~="stylesheet"][href]')) {
    const u = other(el.getAttribute(el.tagName === 'SCRIPT' ? 'src' : 'href'));
    if (u && !el.getAttribute('integrity')) no_integrity.push({tag: el.tagName.toLowerCase(), url: u.href.slice(0, 200)});
  }
  const blank = [];
  for (const a of document.querySelectorAll('a[href]')) {
    if ((a.getAttribute('target') || '').toLowerCase() !== '_blank') continue;
    const u = other(a.getAttribute('href'));
    const rel = (a.getAttribute('rel') || '').toLowerCase().split(/\s+/);
    if (u && !rel.includes('noopener') && !rel.includes('noreferrer'))
      blank.push({href: u.href.slice(0, 200), text: (a.textContent || '').trim().slice(0, 40)});
  }
  const meta = document.querySelector('meta[name="referrer" i]');
  const signin = Array.from(document.forms).some((f) => f.querySelector('input[type=password]')
    || /log-?in|sign-?in/i.test((f.getAttribute('action') || '') + ' ' + f.id)) || !!document.querySelector('input[type=password]');
  return {no_integrity: no_integrity.slice(0, 20), blank: blank.slice(0, 20), referrer_meta: meta ? meta.content : '', signin};
}
"""


def _worst(severities: list[str]) -> str:
    return max(severities, key=lambda s: _RANK[s])


def csp_problems(csp: str) -> list[tuple[str, str]]:
    """(severity, text) for each weak part of a Content-Security-Policy. A policy that is missing is another rule."""
    directives: dict[str, list[str]] = {}
    for part in csp.split(";"):
        words = part.split()
        if words:
            directives.setdefault(words[0].lower(), words[1:])
    script = directives.get("script-src")
    base = directives.get("default-src")
    effective = script if script is not None else base
    out: list[tuple[str, str]] = []
    if effective is None:
        out.append((SEV_CSP_LOOSE, "no script-src or default-src: scripts may come from anywhere"))
    else:
        low = [w.lower() for w in effective]
        guarded = any(w.startswith(("'nonce-", "'sha256-", "'sha384-", "'sha512-")) or w == "'strict-dynamic'" for w in low)
        where = "script-src" if script is not None else "default-src"
        if "'unsafe-inline'" in low and not guarded:
            out.append((SEV_CSP_INLINE, f"{where} allows 'unsafe-inline' without a nonce or hash: injected inline "
                        "script runs"))
        if "'unsafe-eval'" in low:
            out.append((SEV_CSP_LOOSE, f"{where} allows 'unsafe-eval': strings can be run as code"))
    for name, words in (("script-src", script), ("default-src", base)):
        loose = [w for w in words or [] if w == "*" or w.lower() in ("http:", "https:", "data:")]
        if loose:
            out.append((SEV_CSP_LOOSE, f"{name} allows {', '.join(loose)}: any host (or any data: address) may serve script"
                        if name == "script-src" else f"{name} allows {', '.join(loose)}: any host may serve content"))
    if "object-src" not in directives and base is None:
        out.append((SEV_CSP_GAP, "no object-src (and no default-src): plugins may load from anywhere"))
    if "base-uri" not in directives:
        out.append((SEV_CSP_GAP, "no base-uri: an injected <base> tag can redirect every relative address"))
    return out


def _parse_cookie(line: str) -> tuple[str, dict[str, str]] | None:
    """(name, lower-case attributes) of a Set-Cookie line, or None when it removes the cookie."""
    parts = [p.strip() for p in line.split(";")]
    name, _, value = parts[0].partition("=")
    attrs = {k.strip().lower(): v.strip() for k, _, v in (p.partition("=") for p in parts[1:])}
    gone = attrs.get("max-age", "1").startswith(("0", "-")) or "1970" in attrs.get("expires", "")
    return None if not name.strip() or not value.strip() or gone else (name.strip(), attrs)


def cookie_problems(set_cookies: list[str]) -> dict[str, list[tuple[str, bool]]]:
    """Cookies without SameSite, and SameSite=None without Secure, as (name, looks like a session cookie)."""
    found: dict[str, list[tuple[str, bool]]] = {"no_samesite": [], "none_insecure": []}
    for line in set_cookies:
        parsed = _parse_cookie(line)
        if parsed is None:
            continue
        name, attrs = parsed
        session = any(word in name.lower() for word in SESSION_WORDS)
        same = attrs.get("samesite", "").lower()
        if not same:
            found["no_samesite"].append((name, session))
        elif same == "none" and "secure" not in attrs:
            found["none_insecure"].append((name, session))
    return found


def cors_problems(headers: dict[str, str], sent_origin: str = "") -> dict[str, str]:
    """kind -> text. 'wildcard': "*" with credentials. 'reflect': the Origin that was sent comes back with credentials."""
    allowed = headers.get("access-control-allow-origin", "").strip()
    if headers.get("access-control-allow-credentials", "").strip().lower() != "true" or not allowed:
        return {}
    if allowed == "*":
        return {"wildcard": "Access-Control-Allow-Origin is * and Access-Control-Allow-Credentials is true"}
    if sent_origin and allowed == sent_origin:
        return {"reflect": f"the Origin {sent_origin} (a site that does not exist) was answered with "
                           f"Access-Control-Allow-Origin: {allowed} and Access-Control-Allow-Credentials: true"}
    return {}


def _no_sri_vendor(url: str) -> bool:
    parts = urlsplit(url)
    host, path = (parts.hostname or "").lower(), parts.path.lstrip("/")
    for vendor in NO_SRI_HOSTS:
        vhost, _, vpath = vendor.partition("/")
        if (host == vhost or host.endswith("." + vhost)) and path.startswith(vpath):
            return True
    return False


async def _security_more(page: Page, ctx: RunContext, headers: dict[str, str] | None, local: bool) -> None:
    """The round 22 rules of the security audit: more headers, SameSite, weak CSP, CORS, SRI and new-tab links."""
    url = page.url.split("#")[0]
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    try:
        extra: dict[str, Any] = await page.evaluate(SECURITY_EXTRA_JS)
    except Exception as exc:
        ctx.log(f"security: {url} could not be read for scripts, links and sign-in forms: {str(exc)[:100]}")
        extra = {"no_integrity": [], "blank": [], "referrer_meta": "", "signin": False}
    found: list[str] = []

    async def file(severity: str, title: str, description: str, key: str, details: dict[str, Any]) -> None:
        await ctx.add_issue("security", severity, title, description, page=page, details=details,
                            fingerprint=f"security|{key}|{origin}")
        found.append(title)

    if headers is not None:
        recommended: list[tuple[str, str]] = []  # (header, why it is recommended)
        referrer = (headers.get("referrer-policy") or extra.get("referrer_meta") or "").strip().lower()
        policy = [p.strip() for p in referrer.split(",") if p.strip()][-1:] or [""]
        if not referrer:
            recommended.append(("Referrer-Policy", "without it the browser's default decides how much of this address "
                                "other sites are told; set strict-origin-when-cross-origin or stricter"))
        elif policy[0] == "unsafe-url":
            await file(SEV_REFERRER_LEAK, "Referrer-Policy sends the full address to other sites",
                       "Referrer-Policy is unsafe-url: the whole address, query string included, goes to every site "
                       "a visitor follows a link to, and over plain http. Addresses often carry tokens, ids or "
                       "search terms. Use strict-origin-when-cross-origin or stricter.", "referrer-leak",
                       {"header": "Referrer-Policy", "value": referrer})
        if "permissions-policy" not in headers and "feature-policy" not in headers:
            recommended.append(("Permissions-Policy", "without it camera, microphone, geolocation and payment stay "
                                "available to embedded frames; list the ones the site uses and turn the rest off"))
        coop = bool(extra.get("signin")) and "cross-origin-opener-policy" not in headers
        if coop:
            recommended.append(("Cross-Origin-Opener-Policy", "this page has a sign-in form, and without it a window "
                                "it opens (or one that opened it) can keep a reference to it; use same-origin"))
        if "cross-origin-resource-policy" not in headers:
            recommended.append(("Cross-Origin-Resource-Policy", "without it other sites may embed this document; "
                                "same-site or same-origin stops that for pages not meant to be embedded"))
        names = [name for name, _ in recommended]
        if recommended and local:
            # A local address is not deployed: these headers are the production server's job, checked once deployed.
            ctx.log(f"security: {origin} does not set {', '.join(names)}; recommended headers are checked once the "
                    "site is deployed")
            ctx.cover(url, "security-recommended", "deferred",
                      "recommended headers are checked once the site is deployed (this is a local address)")
        elif recommended:
            await file(SEV_COOP_ON_SIGNIN if coop else SEV_HEADER_MISSING, "Recommended security headers are not set",
                       "The server sends none of these hardening headers; the browser's defaults apply:\n"
                       + "\n".join(f"- {name}: {why}" for name, why in recommended),
                       "recommended", {"missing": names})
        problems = csp_problems(headers.get("content-security-policy", "")) if headers.get("content-security-policy") else []
        if problems:
            await file(_worst([s for s, _ in problems]), "Content-Security-Policy has weak values",
                       "The policy is set, but parts of it let injected script through:\n"
                       + "\n".join(f"- {text}" for _, text in problems),
                       "csp-weak", {"problems": [text for _, text in problems], "header": "Content-Security-Policy"})
        cors = cors_problems(headers)
    else:
        cors = {}

    # One more GET of this page's own address with a foreign Origin, once per origin and run: what a stranger is
    # answered (CORS) and which cookies the server sets on a first visit (the browser hides Set-Cookie from the page).
    cookies: dict[str, list[tuple[str, bool]]] = {"no_samesite": [], "none_insecure": []}
    prober = await exposure.Prober.open(page, ctx)
    if prober is not None:
        try:
            ctx.log(f"security: asking {url} once more with the header Origin: {exposure.PROBE_ORIGIN} (GET, no cookies)")
            answer = await prober.get(url, {"Origin": exposure.PROBE_ORIGIN})
            if answer is None:
                ctx.log("security: cookies and CORS were not judged: the extra GET failed")
            else:
                cors = {**cors_problems(answer.headers, exposure.PROBE_ORIGIN), **cors}
                cookies = cookie_problems(answer.set_cookies)
                ctx.log(f"security: the extra GET answered {answer.status}; {len(answer.set_cookies)} cookie(s) set")
            await prober.forget_cookies()
            await exposure.look_for_files(prober, ctx, page)
        except Exception as exc:
            ctx.log(f"security: the probes of {origin} stopped: {str(exc)[:120]}", "warning")
        finally:
            await prober.close()
    if cors.get("reflect"):
        await file(SEV_CORS_REFLECT, "CORS accepts any origin with credentials",
                   f"{cors['reflect']}. Any website can then make the visitor's browser send their cookies and read "
                   "the answer. Allow only the origins you know.", "cors-reflect", {"problem": cors["reflect"]})
    if cors.get("wildcard"):
        await file(SEV_CORS_WILDCARD, "CORS allows every origin together with credentials",
                   f"{cors['wildcard']}. Browsers refuse that combination, so it does not work as intended, and "
                   "a server that is changed to echo the Origin back turns it into an open door.", "cors-wildcard",
                   {"problem": cors["wildcard"]})
    for key, title, why, severities in (
        ("no_samesite", "Cookies do not set SameSite",
         "Without SameSite the browser applies Lax; setting it says what is meant and keeps older browsers safe.",
         (SEV_SAMESITE_SESSION, SEV_SAMESITE_OTHER)),
        ("none_insecure", "Cookies use SameSite=None without Secure",
         "Browsers drop a SameSite=None cookie that is not Secure, so it is never stored.",
         (SEV_NONE_OPEN_SESSION, SEV_NONE_OPEN_OTHER)),
    ):
        listed = cookies[key]
        if listed:
            sessions = [name for name, session in listed if session]
            await file(severities[0] if sessions else severities[1], title,
                       f"{why}\n" + "\n".join(f"- {name}{' (looks like a session cookie)' if s else ''}" for name, s in listed),
                       key.replace("_", "-"), {"cookies": [name for name, _ in listed], "session_cookies": sessions})
    gaps = [g for g in extra.get("no_integrity", []) if not _no_sri_vendor(g["url"])]
    if gaps:
        scripts = [g for g in gaps if g["tag"] == "script"]
        await file(SEV_SRI if scripts else SEV_HEADER_MISSING, "Scripts or stylesheets from another origin have no integrity hash",
                   "If that host is compromised, the file changes and runs in this page unchecked. Add an integrity "
                   "attribute (and crossorigin) with the file's hash:\n" + "\n".join(f"- {g['tag']} {g['url']}" for g in gaps[:8]),
                   "sri", {"files": gaps[:20]})
    blank = extra.get("blank", [])
    if blank:
        await file(SEV_BLANK, "Links that open a new tab do not set rel=noopener",
                   "These links open another site in a new tab without rel=noopener or noreferrer. Modern browsers "
                   "already treat target=_blank as noopener, so this matters only for old browsers: low.\n"
                   + "\n".join(f"- {b['href']}" for b in blank[:8]), "blank", {"links": blank[:20]})
    ctx.log(f"security: {url}: {len(found)} finding(s) from the round 22 rules" + (f" ({'; '.join(found)})" if found else ""))


async def audit_security(page: Page, ctx: RunContext) -> None:
    url = page.url
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    local = _local(url)
    headers = ctx.main_headers.get(url) or next(
        (h for u, h in ctx.main_headers.items() if url_key(u) == url_key(url)), None
    )
    if headers is None:
        ctx.cover(url, "security-headers", "skipped", "no server response for this page (it was opened by a "
                  "client-side route change); response headers are checked on pages loaded from the server")
    else:
        ctx.cover(url, "security-headers")
    if headers is not None:
        missing = []
        csp = headers.get("content-security-policy", "")
        if not csp:
            missing.append("Content-Security-Policy (limits what injected scripts can do)")
        if "x-frame-options" not in headers and "frame-ancestors" not in csp:
            missing.append("X-Frame-Options or CSP frame-ancestors (prevents clickjacking)")
        if headers.get("x-content-type-options", "").lower() != "nosniff":
            missing.append("X-Content-Type-Options: nosniff")
        if parts.scheme == "https" and "strict-transport-security" not in headers:
            missing.append("Strict-Transport-Security (forces HTTPS)")
        if missing:
            await ctx.add_issue(
                "security", "info" if local else "low", f"{len(missing)} security headers are missing",
                "The server response does not set:\n" + "\n".join(f"- {m}" for m in missing)
                + ("\n\nThis is a local address; make sure the production server sets them." if local else ""),
                page=page, details={"missing": missing}, fingerprint=f"security|headers|{origin}",
            )
        exposed = [f"{k}: {headers[k]}" for k in ("x-powered-by", "server") if any(c.isdigit() for c in headers.get(k, ""))]
        if exposed and not local:
            await ctx.add_issue(
                "security", "info", "Server software version is exposed",
                "Response headers reveal exact versions, which helps attackers pick exploits:\n" + "\n".join(exposed),
                page=page, details={"headers": exposed}, fingerprint=f"security|version|{origin}",
            )
    dom: dict[str, Any] = await page.evaluate(js.SECURITY_DOM)
    if dom["mixed"]:
        await ctx.add_issue(
            "security", "medium", "Insecure (http) resources on a secure page",
            "Browsers block or warn about these:\n" + "\n".join(f"- {m}" for m in dom["mixed"]),
            page=page, details=dom, fingerprint=f"security|mixed|{url_key(url)}",
        )
    if dom["password_fields"] and parts.scheme == "http" and not local:
        await ctx.add_issue(
            "security", "high", "Password field on a page without HTTPS",
            "Passwords typed here travel over the network unencrypted.", page=page,
            highlight="input[type=password]", fingerprint=f"security|http-password|{url_key(url)}",
        )
    if parts.scheme == "https":
        weak = []
        for cookie in await page.context.cookies(url):
            name = cookie.get("name", "")
            if any(tag in name.lower() for tag in ("sess", "token", "auth", "sid", "jwt")):
                flags = [f for f, ok in (("Secure", cookie.get("secure")), ("HttpOnly", cookie.get("httpOnly"))) if not ok]
                if flags:
                    weak.append(f"{name}: missing {', '.join(flags)}")
        if weak:
            await ctx.add_issue(
                "security", "medium", "Session cookies are missing protection flags",
                "\n".join(f"- {w}" for w in weak), page=page, details={"cookies": weak},
                fingerprint=f"security|cookies|{origin}",
            )

    try:
        debug = await page.evaluate(js.DEBUG_CONTROLS, sorted(ctx.data_names)[:800])
    except Exception:
        debug = []
    debug = [d if isinstance(d, dict) else {"text": str(d), "match": "", "element": ""} for d in debug or []]
    if debug:
        def describe(d: dict[str, Any]) -> str:
            where = d.get("element") or ""
            if d.get("href"):
                where += f" → {d['href'][:80]}"
            if d.get("section"):
                where += f" in “{d['section']}”"
            if d.get("kind") == "widget":
                return f"- {d['text']} {where} (a developer tool that debug mode leaves in the page)".replace("  ", " ")
            why = f"its text contains “{d['match']}”" if d.get("match") else "its text reads like a developer control"
            return f"- «{d['text']}» {where} ({why})".replace("  ", " ")

        listing = "\n".join(describe(d) for d in debug[:6])
        first = debug[0]
        await ctx.add_issue(
            "security", "low" if local else "medium",
            f"Development or debug control visible: «{first['text'][:60]}»"
            + (f" and {len(debug) - 1} more" if len(debug) > 1 else ""),
            "These controls are shown to everyone on this page, and their labels read like developer tools "
            "(the matched words are named below). If this build is deployed they let any visitor skip steps "
            "(sign-in, waiting, payment) or reach states real users cannot. Show them only in development builds; "
            f"if a control is meant for users, its label is what triggered this.\n\n{listing}",
            page=page, highlight=first.get("selector") or None,
            details={"controls": [d["text"] for d in debug], "elements": debug[:6]},
            fingerprint=f"security|debug-controls|{origin}|{first['text'][:40]}",
        )
    await _security_more(page, ctx, headers, local)

# --- network ---------------------------------------------------------------
NETWORK_OFF = "capture_network is off"  # the request log the audit reads is not kept


def _network_log(ctx: RunContext, url: str) -> Any:
    """The run's request log, or None (with a line in the run log) when capture_network is off."""
    log = getattr(ctx, "netlog", None)
    if log is None:
        ctx.log(f"network: {url} could not be audited: {NETWORK_OFF}, so there is no request log to read")
    return log


def page_requests(entries: list[dict[str, Any]], path: str) -> list[dict[str, Any]]:
    """The log entries of the page at ``path`` (its document and what it loaded). When the log holds a navigation to
    this path, only what started with the last one counts: an earlier visit of the same path is not this page's load.
    The log does not tell visits of one path apart by query, so a path opened with two queries counts the later one
    onward."""
    mine = [e for e in entries if e["page_path"] == path]
    documents = [e for e in mine if e["resource_type"] == "document" and (urlsplit(e["url"]).path or "/") == path]
    if documents:
        began = documents[-1]["started_ms"]
        mine = [e for e in mine if e["started_ms"] >= began]
    return mine


async def audit_network(page: Page, ctx: RunContext) -> None:
    """What makes the page slow or heavy on the wire, read from the request log (no request of its own)."""
    log = _network_log(ctx, page.url)
    if log is None:
        ctx.cover(page.url, "network", "skipped", NETWORK_OFF)
        return
    await log.settle()  # sizes of requests that finished a moment ago are read in the background
    path = urlsplit(page.url).path or "/"
    mine = page_requests(log.entries, path)
    dev = dev_server(ctx, page.url)
    host = hostload.note(ctx)
    busy = bool(host is not None and host["busy"])
    # A local address or a development server speaks whatever protocol it speaks: only a public https page is judged.
    https = urlsplit(page.url).scheme == "https" and not _local(page.url) and not dev
    # A slow answer from another plugin's REST route (WooCommerce's cart on a site where one plugin is under test)
    # is not the project's: it is filed apart, as the site's, and stays out of pass/fail.
    foreign_rest = getattr(ctx, "foreign_rest", None) or (lambda url: "")
    elsewhere = [e for e in mine if foreign_rest(str(e.get("url") or ""))]
    theirs = net.slow_requests(elsewhere) if elsewhere else None
    if elsewhere:
        mine_only = [e for e in mine if not any(e is other for other in elsewhere)]
        ctx.log(f"network: {page.url}: {len(elsewhere)} request(s) to REST routes of other plugins ("
                + ", ".join(sorted({foreign_rest(str(e.get('url') or '')) for e in elsewhere})[:5])
                + "): judged apart from the project's own")
    else:
        mine_only = mine
    found = [f for f in (
        net.uncompressed_text(mine), net.uncached_static(mine), net.slow_requests(mine_only), theirs,
        net.redirect_chains(mine, log.entries), net.repeated_requests(mine), net.heavy_images(mine),
        net.third_party_weight(mine), net.old_protocol(mine, https=https)) if f is not None]
    ctx.log(f"network: {page.url}: {len(mine)} request(s) looked at, {len(found)} finding(s)"
            + (f" ({', '.join(f.rule for f in found)})" if found else ""))
    for finding in found:
        severity, detail, extra = finding.severity, finding.detail, {}
        if dev and finding.dev_sensitive:
            # A development server does not compress, cache or multiplex on purpose: information only.
            severity, extra["dev_server"] = "info", dev
            detail += (f"\n\nMeasured on a development server ({dev}), which leaves this to the production setup; "
                       "check it on the server that will run the app.")
        if busy and finding.timing:
            severity, extra["busy_host"] = "info", True
            detail += hostload.busy_sentence(host)  # type: ignore[arg-type]
            ctx.log(f"network: {page.url} {finding.rule} filed as info: this machine was busy "
                    f"(load {host['load1']:g} on {host['cpus']} CPUs)")  # type: ignore[index]
            hostload.busy_notice(ctx)
        if host is not None and finding.timing:
            extra["host_load"] = host
        if finding.site_wide and ctx.scoped:
            extra["origin"] = "site"  # the server's or the site's setup, as perf and the security headers are
        if finding is theirs:
            names = sorted({foreign_rest(str(e.get("url") or "")) for e in elsewhere})
            extra.update(origin="site", rest_namespaces=names)
            detail += ("\n\nThese are REST routes of other plugins (" + ", ".join(names[:5]) + "), not of the "
                       "project under test: reported as the site's, outside pass/fail.")
        await ctx.add_issue(
            "network", severity, finding.title, detail, page=page,
            details={"rule": finding.rule, "total": finding.total, "requests": finding.requests,
                     "more": max(finding.total - len(finding.requests), 0), "page_requests": len(mine),
                     **finding.numbers, **extra},
            fingerprint=f"network|{finding.rule}{'|other-plugins' if finding is theirs else ''}|{url_key(page.url)}")


# --- language / text quality -------------------------------------------------
async def audit_i18n(page: Page, ctx: RunContext) -> None:
    data: dict[str, Any] = await page.evaluate(js.I18N)
    letters = data["rtl"] + data["ltr"]
    if letters > 40 and data["rtl"] / letters > 0.6 and data["dir"] != "rtl":
        await ctx.add_issue(
            "i18n", "medium", "Right-to-left text is laid out left-to-right",
            "Most of the text on this page is in a right-to-left script, but the page direction is LTR. "
            "Set dir=\"rtl\" on <html> so alignment, punctuation and layout mirror correctly.",
            page=page, details=data, fingerprint=f"i18n|dir|{url_key(page.url)}",
        )
    if data["mojibake"]:
        await ctx.add_issue(
            "i18n", "medium", "Garbled characters (encoding problem)",
            "Text that was saved or served with the wrong character encoding is visible:\n"
            + "\n".join(f"- {m}" for m in data["mojibake"]) + "\n\nServe and store everything as UTF-8.",
            page=page, details=data, fingerprint=f"i18n|mojibake|{url_key(page.url)}",
        )
    raw = data["placeholders"] + data["literals"]
    if raw:
        await ctx.add_issue(
            "i18n", "medium", f"Unrendered placeholder visible to users: {raw[0][:40]}",
            "The page shows text that looks like a template variable or a missing value:\n"
            + "\n".join(f"- {m}" for m in raw),
            page=page, details=data, fingerprint=f"i18n|placeholder|{url_key(page.url)}",
        )


# --- visual regression --------------------------------------------------------
def image_diff_ratio(before: Image.Image, after: Image.Image) -> tuple[float, Image.Image]:
    """Share of pixels that changed noticeably, plus a picture with the changes marked in red."""
    before, after = before.convert("RGB"), after.convert("RGB")
    if before.size != after.size:
        after = after.resize(before.size)
    mask = ImageChops.difference(before, after).convert("L").point(lambda v: 255 if v > 32 else 0)
    changed = sum(mask.histogram()[255:])
    ratio = changed / float(before.width * before.height)
    marked = Image.composite(Image.new("RGB", before.size, (239, 68, 68)), after, mask)
    return ratio, Image.blend(after, marked, 0.65)


def accepted_marker(reference: Path) -> Path:
    """Next to a page's reference screenshot: present once a person accepted that look."""
    return reference.with_suffix(".accepted")


def accept_looks(folder: Path, files: list[Path] | None = None) -> int:
    """Mark reference screenshots as accepted (all of a project's, or the given ones)."""
    count = 0
    for reference in files if files is not None else sorted(folder.glob("*.png")):
        if reference.is_file():
            accepted_marker(reference).touch()
            count += 1
    return count


VISUAL_TEXT_SAID = 6  # changed lines a description names per side; details keep more
VISUAL_TEXT_KEPT = 20
# Both pictures are read for free and unasked, so a line counts only when the reader is sure of it: a line that
# flips between 0.5 and 0.7 from one reading to the next would be reported as a text change that never happened.
VISUAL_TEXT_MIN_SCORE = 0.7
VISUAL_TEXT_MIN_CHARS = 3


async def _text_changes(ctx: RunContext, before: bytes, after: bytes) -> dict[str, list[str]] | None:
    """The lines of text that left or came into a page between two screenshots, read with local OCR only (free; a
    run without the extra, or a picture it cannot read, explains nothing and files the issue as before)."""
    from ...ai import ocr

    if not ocr.local_available():
        ctx.log("visual: what text changed is not read (no local OCR; pip install 'leanqa[ocr]')")
        return None
    try:
        read = [await ocr.read_text(png, ctx.ai, run_id=ctx.run_id, project_id=ctx.project["id"],
                                    purpose="visual_text", min_score=VISUAL_TEXT_MIN_SCORE, models=False,
                                    agent=False) for png in (before, after)]
    except Exception as exc:  # explaining a difference must never change whether it is filed
        ctx.log(f"visual: the text of the two pictures was not read ({type(exc).__name__})", "warning")
        return None
    if not all(result.read for result in read):
        ctx.log("visual: the text of the two pictures was not read: " + "; ".join(r.note[:80] for r in read if r.note))
        return None

    def lines(result: Any) -> dict[str, str]:
        found: dict[str, str] = {}
        for line in result.lines:
            key = " ".join(str(line["text"]).lower().split())
            if sum(ch.isalnum() for ch in key) >= VISUAL_TEXT_MIN_CHARS:
                found.setdefault(key, str(line["text"]).strip())
        return found

    old, new = lines(read[0]), lines(read[1])
    removed = [text for key, text in old.items() if key not in new][:VISUAL_TEXT_KEPT]
    added = [text for key, text in new.items() if key not in old][:VISUAL_TEXT_KEPT]
    ctx.log(f"visual: text read from both pictures ({len(old)} and {len(new)} lines): {len(removed)} removed, "
            f"{len(added)} added")
    return {"removed": removed, "added": added} if removed or added else None


def _text_changed_sentence(changes: dict[str, list[str]]) -> str:
    """"Text that changed: removed “a”, “b”; added “c”." (each side cut after a few lines)."""
    parts = []
    for side in ("removed", "added"):
        lines = changes[side]
        if lines:
            shown = ", ".join(f"“{line[:100]}”" for line in lines[:VISUAL_TEXT_SAID])
            more = f" and {len(lines) - VISUAL_TEXT_SAID} more" if len(lines) > VISUAL_TEXT_SAID else ""
            parts.append(f"{side} {shown}{more}")
    return "\n\nText that changed: " + "; ".join(parts) + "."


async def audit_visual(page: Page, ctx: RunContext) -> None:
    threshold = float(ctx.project_settings.get("visual_threshold", 0.03))
    from .. import overlays

    if await overlays.probe(page):
        return  # a dialog covers the page: neither a fair baseline nor a fair comparison
    # Signed in and signed out are different pages: never compare one with the other.
    state = "in" if ctx.signed_in else "out"
    digest = hashlib.sha1(f"{url_key(page.url)}|{ctx.viewport}|{state}".encode()).hexdigest()[:20]
    base_dir = ctx.settings.home / "baselines" / ctx.project["id"]
    base_dir.mkdir(parents=True, exist_ok=True)
    baseline = base_dir / f"{digest}.png"
    try:
        current = await page.screenshot(type="png", animations="disabled", caret="hide", timeout=10000,
                                        style=js.HIDE_OVERLAY)
    except Exception:
        return
    if not baseline.exists():
        baseline.write_bytes(current)
        return
    # Accepted: a person accepted this look (or the run it came from). Until then the reference is simply the
    # previous run's screenshot, and a change is information, not a regression.
    accepted = accepted_marker(baseline).exists()
    ratio, marked = image_diff_ratio(Image.open(baseline), Image.open(io.BytesIO(current)))
    if ratio <= threshold:
        if not accepted:
            baseline.write_bytes(current)
        return
    names = {}
    for label, source in (("baseline", baseline), ("current", current), ("diff", marked)):
        target = ctx.run_dir / f"visual-{digest}-{label}.png"
        if isinstance(source, Path):
            shutil.copyfile(source, target)
        elif isinstance(source, bytes):
            target.write_bytes(source)
        else:
            source.save(target)
        names[label] = f"{ctx.run_id}/{target.name}"
    # What the words did, read from the copies in the run's folder (the baseline file is replaced just below).
    changes = await _text_changes(ctx, (ctx.run_dir / Path(names["baseline"]).name).read_bytes(), current)
    said = _text_changed_sentence(changes) if changes else ""
    found = {"text_changed": changes} if changes else {}
    if not accepted:
        baseline.write_bytes(current)  # the next run compares with this one
        await ctx.add_issue(
            "visual", "info", f"Page differs from the previous run ({ratio:.0%} changed)",
            "No look of this page has been accepted yet, so its screenshot is compared with the previous run's. "
            "Accept this run (accept_baseline, or “Accept new look” in the panel) to make it the reference; later "
            "changes are then reported as regressions." + said,
            page=page, screenshot=names["diff"],
            details={"ratio": round(ratio, 4), "baseline": names["baseline"], "current": names["current"],
                     "diff": names["diff"], "baseline_file": str(baseline), **found},
            fingerprint=f"visual|{digest}",
        )
        return
    await ctx.add_issue(
        "visual", "medium" if ratio > 0.25 else "low", f"Page looks different from the last accepted version ({ratio:.0%} changed)",
        "The screenshot differs from the accepted reference. If the change is intended, accept the new look "
        "in the panel to make it the reference." + said,
        page=page, screenshot=names["diff"],
        details={"ratio": round(ratio, 4), "baseline": names["baseline"], "current": names["current"],
                 "diff": names["diff"], "baseline_file": str(baseline), **found},
        fingerprint=f"visual|{digest}",
    )


async def vision_review(page: Page, ctx: RunContext) -> None:
    """Full AI mode only: one cheap look at the rendered page for problems code cannot measure."""
    if ctx.ai is None or ctx.ai.mode != "full" or not ctx.ai.vision_enabled:
        return
    if ctx.vision_calls >= MAX_VISION_CALLS["full"]:
        return
    ctx.vision_calls += 1
    try:
        shot = await page.screenshot(type="jpeg", quality=70, timeout=10000, style=js.HIDE_OVERLAY)
    except Exception:
        return
    answer = await ctx.ai.ask_vision(
        "page_review",
        "You are reviewing a screenshot of a web page for visible defects only: overlapping or cut-off text, "
        "broken layout, unreadable contrast, placeholder or lorem-ipsum content, obviously wrong images. "
        'Ignore design taste. Answer with JSON only: {"problems": [{"title": "...", "detail": "...", '
        '"severity": "low|medium|high"}]}. Use an empty list when the page looks fine.',
        shot, run_id=ctx.run_id, project_id=ctx.project["id"], json_mode=True, max_tokens=1200,
    )
    parsed = parse_json(answer) if answer else None
    for problem in (parsed or {}).get("problems", [])[:4] if isinstance(parsed, dict) else []:
        if not isinstance(problem, dict) or not problem.get("title"):
            continue
        severity = problem.get("severity") if problem.get("severity") in ("low", "medium", "high") else "low"
        await ctx.add_issue(
            "visual", severity, f"Visual review: {str(problem['title'])[:120]}",
            str(problem.get("detail", "")) + "\n\nReported by the vision model from a screenshot; verify by eye.",
            page=page, details={"source": "vision"},
            fingerprint=f"vision|{problem['title']}|{url_key(page.url)}|{ctx.viewport}",
        )


def _not_measurable(ctx: RunContext, url: str, name: str) -> str:
    """Why ``name`` cannot be measured on this page ("" when it can). A page reached by a client-side route change
    (a link click in a single-page app) has no load of its own: load timings would be those of the first page."""
    if name == "perf" and ctx.nav_kind.get(url_key(url)) == "click (client-side)":
        return ("load timings need a full page load; this page was opened by a client-side route change, so its "
                "timings would be the first page's (they are measured where the app loads)")
    if name == "network" and _network_log(ctx, url) is None:
        return NETWORK_OFF
    if name == "html" and ctx.nav_kind.get(url_key(url)) == "click (client-side)":
        return ("the page was opened by a client-side route change, so the server sent no document of its own for "
                "it (the markup is checked where the app loads)")
    return ""


async def _blank(page: Page, wait_ms: int = 1500) -> bool:
    """The page shows nothing, after ``wait_ms`` for it to fill in (only an empty page waits)."""
    try:
        await page.wait_for_function(f"() => !({BLANK_JS})()", timeout=wait_ms)
        return False
    except Exception:
        try:
            return bool(await page.evaluate(BLANK_JS))
        except Exception:
            return False


MOUNT_WAIT_MS = 10_000  # how long an empty page may take to fill in before it is reported as rendering nothing
Audit = Callable[[Page, RunContext], Awaitable[None]]
AUDIT_FUNCS: dict[str, Audit] = {
    "a11y": audit_a11y, "perf": audit_perf, "layout": audit_layout, "images": audit_images,
    "links": audit_links, "seo": audit_seo, "security": audit_security, "i18n": audit_i18n,
    "visual": audit_visual, "network": audit_network, "html": audit_html,
}
# Audits whose result depends on the viewport are repeated per viewport; the rest run once per URL.
PER_VIEWPORT = {"a11y", "layout", "visual", "images"}


async def audit_page(page: Page, ctx: RunContext, audits: list[str] | None = None) -> None:
    """Run the requested audits on the current page, each at most once per URL (and viewport)."""
    if not page.url.startswith("http"):
        return
    # ``[]`` means "no audits" (just visit); ``None`` means "the project's default set".
    chosen = ctx.project_settings.get("audits")
    names = audits if audits is not None else (list(AUDIT_FUNCS) if chosen is None else list(chosen))
    names = [n for n in names if ctx.wants(n)]  # an agent that asked for some checks gets exactly those
    if not ctx.in_scope(page.url):
        return
    names = sorted(names, key=lambda n: n != "a11y")  # SEO skips what axe already reported
    key = url_key(page.url)
    if not names:
        return
    try:
        content_type = await page.evaluate("() => document.contentType")
    except Exception:
        content_type = "text/html"
    if not str(content_type).startswith(HTML_TYPES):
        ctx.log(f"not auditing {page.url}: it is {content_type}, not a web page")
        for name in names:
            ctx.cover(page.url, name, "skipped", f"not a web page ({content_type})")
        return
    if await _blank(page, MOUNT_WAIT_MS):  # a client-side app may mount seconds after the page loaded
        for name in names:
            ctx.cover(page.url, name, "skipped", "the page renders nothing (reported as an issue)")
        # Heading, landmark or contrast findings on an empty page are noise: report the real problem once.
        if (key, "*", "blank") not in ctx.audited:
            ctx.audited.add((key, "*", "blank"))
            await ctx.add_issue(
                "layout", "high", "Page renders nothing",
                "The page loaded but shows no content, so it was not audited. Usually its scripts failed to "
                "load (see the network issues of this run) or threw an error while starting.",
                page=page, fingerprint=f"blank|{_site(page.url)}",
            )
        return
    for name in names:
        func = AUDIT_FUNCS.get(name)
        if func is None:
            continue
        marker = (key, ctx.viewport if name in PER_VIEWPORT else "*", name)
        if marker in ctx.audited:
            continue
        ctx.audited.add(marker)
        await ctx.checkpoint()
        label = f"{name}@{ctx.viewport}" if name in PER_VIEWPORT else name
        why_not = _not_measurable(ctx, page.url, name)
        if why_not:
            ctx.cover(page.url, label, "skipped", why_not)
            continue
        try:
            selector = ctx.scope.get("selector")
            if name == "a11y" and selector:
                await audit_a11y(page, ctx, scope=selector, where=selector)
            else:
                await func(page, ctx)
            ctx.cover(page.url, label if not selector or name == "a11y" else f"{label} (whole page)")
        except Exception as exc:  # one failing audit must not stop the others
            if "RunCancelled" in type(exc).__name__:
                raise
            reason = str(exc).splitlines()[0][:160]
            ctx.cover(page.url, label, "skipped", f"the check failed: {reason}")
            ctx.log(f"audit {name} skipped on {page.url}: {reason}", "warning")
    marker = (key, ctx.viewport, "vision")
    if "visual" in names and marker not in ctx.audited:  # how the page looks: part of the visual audit
        ctx.audited.add(marker)
        try:
            await vision_review(page, ctx)
        except Exception:
            pass
