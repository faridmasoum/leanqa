"""A load test as a LeanQA run: started, paused, resumed, cancelled and reported with the same tools as any run.

``execute_load`` is what ``core`` calls for a run whose options say ``kind: load``. The live numbers are kept on
the run's context (``ctx.load``), so ``get_load_stats`` and ``adjust_load`` reach the test while it runs.
"""

from __future__ import annotations

import ipaddress
import time
from typing import Any
from urllib.parse import urlsplit

from ..db import new_id
from ..engine.context import RunContext, limiter
from ..engine.safety import unsafe_url
from ..projectfile import host_allowed
from .engine import LoadTest
from .model import KIND_HELP, LoadSpec, Target, describe_plan

MAX_DEFAULT_TARGETS = 8


class LoadRefused(ValueError):
    """The test may not run as asked; the message says what to change."""


def private_host(host: str) -> bool:
    host = (host or "").lower().strip("[]")
    if host in ("localhost", "host.docker.internal") or host.endswith((".localhost", ".local", ".test", ".internal")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local


def check_allowed(base_url: str, spec: LoadSpec, allow_hosts: list[str], *, confirmed: bool,
                  writes_ok: bool) -> None:
    """Load is only sent to this machine and private networks, unless the project names the host in
    load.allow_hosts or the user confirmed it. Writes (POST, PUT...) need the same confirmation."""
    host = urlsplit(base_url).hostname or ""
    if not host:
        raise LoadRefused("the project has no URL to send load to; set its base_url first")
    if not private_host(host) and not host_allowed(host, allow_hosts) and not confirmed:
        raise LoadRefused(
            f"{host} is not on this machine or a private network. A load test sends many requests, which can slow "
            "down or bring down a real site and may count as an attack. Ask the user first; then add the host to "
            "load.allow_hosts in leanqa.yml, or pass user_confirmed=true.")
    for target in spec.targets:
        why = unsafe_url(target.path if target.path.startswith("http") else "http://x/" + target.path.lstrip("/"))
        if why:
            raise LoadRefused(f"{target.method} {target.path} is not a load target: {why}")
        if target.path.startswith("http") and urlsplit(target.path).hostname != host:
            raise LoadRefused(f"{target.path} is on another host than the project ({host})")
    writes = spec.writes()
    if writes and not writes_ok:
        listed = ", ".join(f"{t.method} {t.path}" for t in writes[:4])
        raise LoadRefused(f"{listed} change data on every request. Ask the user first, then pass "
                          "user_confirmed=true (or approve_side_effects=true), against a throwaway database.")


def default_targets(ctx: RunContext) -> list[Target]:
    """The app's own public pages: from the route list (no sign-in, no parameters) and the start page."""
    from ..engine.runner import _static_routes

    paths = ["/"]
    for path in _static_routes(ctx):
        if len(paths) >= MAX_DEFAULT_TARGETS:
            break
        if path not in paths and not unsafe_url(ctx.resolve(path)):
            paths.append(path)
    routes = {r.get("path"): r for r in (ctx.project.get("analysis") or {}).get("routes") or [] if isinstance(r, dict)}
    if not ctx.options.get("load", {}).get("role"):
        paths = [p for p in paths if not (routes.get(p) or {}).get("auth")]
    return [Target(path=p) for p in paths or ["/"]]


async def execute_load(ctx: RunContext, browser: Any) -> dict[str, Any]:
    from ..engine.runner import summarize

    started = time.time()
    raw = dict(ctx.options.get("load") or {})
    spec = LoadSpec.model_validate(raw)
    if not spec.targets:
        spec = spec.model_copy(update={"targets": default_targets(ctx)})
    stages = spec.plan(ctx.settings.load_max_users, ctx.settings.load_max_duration_s)
    ctx.log(f"{spec.kind} test: {KIND_HELP[spec.kind]}")
    ctx.log("plan: " + (describe_plan(stages) if spec.kind != "burst" else
                        f"{min(spec.peak(), ctx.settings.load_max_users)} identical requests at once, "
                        f"{spec.rounds} times"))
    ctx.log("targets: " + ", ".join(f"{t.method} {t.path}" for t in spec.targets))
    ctx.progress.set_phase("scenarios")
    ctx.progress.scenario_started(1)
    cookies = await _signed_in_cookies(ctx, browser, spec.role) if spec.role else []
    total = sum(s.duration_s for s in stages) or 1.0

    sent = {"at": 0.0}

    def on_tick(live: dict[str, Any]) -> None:
        ctx.load_live = live
        planned = max(1.0, float(live.get("planned_s") or total))
        ctx.progress.step_part(min(0.99, live["elapsed_s"] / planned) if spec.kind != "burst" else 0.5)
        ctx.progressed()
        now = time.monotonic()
        if now - sent["at"] >= 1.0:
            # Live only, at most once a second, never stored: the panel loads the history from
            # /api/runs/{id}/load and appends these points.
            sent["at"] = now
            ctx.emit({"type": "load", "run_id": ctx.run_id, "ts": time.time(), "live": live})

    probe = _browser_probe(ctx, browser, spec) if spec.browser_probe else None
    test = LoadTest(spec, ctx.base_url, stages, targets=spec.targets, cookies=cookies,
                    max_users=ctx.settings.load_max_users, is_paused=lambda: ctx.paused is not None,
                    cancelled=ctx.cancelled, on_tick=on_tick, probe=probe)
    address_spec = ctx.spec.network.client_address if ctx.spec is not None else None
    if address_spec is not None:  # one client address per virtual visitor (network.client_address)
        from ..engine.client_address import AddressPool

        test.client_header, test.client_pool = address_spec.header, AddressPool(address_spec.pool, ctx.run_id)
        ctx.log(f"load test: each visitor sends its own {address_spec.header} from {address_spec.pool}")
    ctx.load_test = test
    try:
        result = await test.run()
    finally:
        ctx.load_test = None
    cancelled = result["aborted"] == "stopped"
    for finding in findings(spec, result):
        await ctx.add_issue("load", finding["severity"], finding["title"], finding["description"],
                            url=ctx.base_url, details=finding.get("details") or {},
                            fingerprint=f"load|{spec.kind}|{finding['code']}")
    blocking = [i for i in ctx.issues.values() if i["kind"] == "load" and i["severity"] in ("critical", "high")]
    status = "cancelled" if cancelled else ("failed" if blocking else "passed")
    row = ctx.redact({
        "id": new_id(), "run_id": ctx.run_id, "scenario_id": "",
        "name": f"Load test ({spec.kind})", "source": "load", "status": status,
        "duration_ms": int((time.time() - started) * 1000),
        "steps": [{"index": s["index"], "label": f"stage {s['index']}: {s['users']} visitors",
                   "status": "failed" if result.get("broke") and result["broke"]["stage"] == s["index"] else "passed",
                   "duration_ms": s["seconds"] * 1000,
                   "note": f"{s['rps']} req/s, p95 {s['p95_ms']}ms, {s['error_rate']:.1%} failed"}
                  for s in result["stages"]],
        "error": result.get("aborted") if result.get("aborted") not in ("", "stopped") else "",
    })
    ctx.db.insert("results", row)
    ctx.progress.scenario_ended(1)
    summary = summarize(ctx, [row], started, cancelled)
    summary["load"] = result
    return summary


async def _signed_in_cookies(ctx: RunContext, browser: Any, role: str) -> list[dict[str, Any]]:
    """Sign in as ``role`` in the browser once; every simulated visitor then sends that session's cookies."""
    from ..engine.runner import declared_roles, sign_in_as

    if role not in declared_roles(ctx):
        raise LoadRefused(f"role “{role}” is not declared in leanqa.yml (signin.roles)")
    session = await browser.open(settings=ctx.settings, project_id=ctx.project.get("id", ""),
                                 project_name=ctx.project.get("name", ""), on_wait=ctx.log)
    ctx.session = session
    try:
        problem = await sign_in_as(ctx, session, role)
        if problem:
            raise LoadRefused(f"could not sign in as {role}: {problem}")
        host = (urlsplit(ctx.base_url).hostname or "").lower()
        cookies = [c for c in await session.context.cookies()
                   if host.endswith(str(c.get("domain", "")).lstrip(".").lower())]
        for cookie in cookies:
            ctx.add_secret(cookie.get("value"))
        ctx.log(f"signed in as {role}; every visitor sends that session ({len(cookies)} cookies)")
        return cookies
    finally:
        await session.close()
        ctx.session = None


def _browser_probe(ctx: RunContext, browser: Any, spec: LoadSpec) -> Any:
    """Every few seconds, one real page load in the browser: what a person feels while the app is under load."""
    state: dict[str, Any] = {}
    target = next((t for t in spec.targets if t.method == "GET"), Target(path="/"))

    async def probe() -> dict[str, Any] | None:
        from ..engine import js

        if "page" not in state:
            session = await browser.open(settings=ctx.settings, project_id=ctx.project.get("id", ""),
                                         project_name=ctx.project.get("name", ""), on_wait=ctx.log)
            state["session"], state["page"] = session, await session.acquire_page()
        page = state["page"]
        began = time.perf_counter()
        try:
            await page.goto(ctx.resolve(target.path), wait_until="load", timeout=30000)
            timings = await page.evaluate(js.PERF)
        except Exception as exc:
            return {"url": target.path, "error": str(exc).splitlines()[0][:120]}
        return {"url": target.path, "load_ms": round((time.perf_counter() - began) * 1000),
                "ttfb_ms": (timings or {}).get("ttfb"), "lcp_ms": (timings or {}).get("lcp")}

    return probe


def findings(spec: LoadSpec, result: dict[str, Any]) -> list[dict[str, Any]]:
    """What the numbers mean for a person using the app, as issues."""
    out: list[dict[str, Any]] = []
    limits = spec.thresholds
    total = result["total"]
    if not total["requests"] and spec.kind != "burst":
        return [{"code": "nothing", "severity": "medium", "title": "The load test sent no request",
                 "description": "No simulated visitor got to send a request (stopped or paused at once)."}]
    severity = "medium" if spec.kind == "stress" else "high"
    statuses = total.get("statuses") or {}
    redirects = sum(v for k, v in statuses.items() if k.startswith("3"))
    if total["requests"] and redirects / total["requests"] > 0.5:
        out.append({"code": "redirects", "severity": "info",
                    "title": f"Most answers were redirects ({redirects} of {total['requests']})",
                    "description": "The targets answer with a redirect (often to the sign-in page), so the test "
                                   "measured the redirect, not the page. Set `role` to test signed in, or name the "
                                   "final addresses as targets."})
    if result.get("aborted") and result["aborted"] != "stopped":
        out.append({"code": "aborted", "severity": "high", "title": "The app stopped answering under load",
                    "description": f"The test {result['aborted']}. Errors seen: "
                                   f"{_errors(total)}. Peak visitors: {total['users']}.",
                    "details": {"total": total}})
    broke = result.get("broke")
    if broke:
        level = broke["users"]
        previous = [s for s in result["stages"] if s["index"] < broke["stage"] and s["users"] < level]
        holds = previous[-1]["users"] if previous else 0
        out.append({"code": "breaking-point", "severity": "medium",
                    "title": f"Breaking point: {level} simultaneous visitors ({broke['why']})",
                    "description": f"The app held {holds} simultaneous visitors within the thresholds; at {level} "
                                   f"{broke['why']} ({broke['rps']} requests/s). Compare this with the number of "
                                   "visitors you expect at peak.", "details": broke})
    elif spec.kind == "stress":
        out.append({"code": "no-break", "severity": "info",
                    "title": f"No breaking point up to {total['users']} simultaneous visitors",
                    "description": f"Every step stayed within the thresholds; the most was {total['rps']} "
                                   "requests/s overall. Raise `users` to look further.", "details": total})
    if spec.kind in ("smoke", "load", "soak"):
        if total["error_rate"] > limits.error_rate:
            out.append({"code": "errors", "severity": severity,
                        "title": f"{total['error_rate']:.1%} of requests failed under load",
                        "description": f"Limit: {limits.error_rate:.1%}. Answers: {statuses}. Errors: "
                                       f"{_errors(total)}.", "details": total})
        holds = [s for s in result["stages"] if s["requests"]]
        worst = max(holds, key=lambda s: s["p95_ms"] or 0, default=None)
        if limits.p95_ms and worst and worst["p95_ms"] and worst["p95_ms"] > limits.p95_ms:
            out.append({"code": "slow", "severity": severity,
                        "title": f"Too slow under load: p95 {worst['p95_ms']:.0f}ms with {worst['users']} visitors",
                        "description": f"Limit: p95 {limits.p95_ms:.0f}ms. 95% of requests took up to "
                                       f"{worst['p95_ms']:.0f}ms (median {worst['p50_ms']}ms) in stage "
                                       f"{worst['index']}.", "details": worst})
    if spec.kind == "soak":
        out += _degradation(result)
    if spec.kind == "spike":
        out += _recovery(result)
    limited = result.get("rate_limited")
    if limited:
        proxy, evidence = limiter(limited.get("headers") or {})
        who = f"{proxy} (in front of the app)" if proxy else "the app"
        out.append({"code": "rate-limit", "severity": "info",
                    "title": f"Rate limiting starts at about {limited['rps_before']} requests/s ({who})",
                    "description": f"After {limited['at_s']}s, with {limited['users']} visitors, answers became "
                                   f"HTTP 429, sent by {who}" + (f" ({evidence})" if evidence else "") + ". Requests "
                                   "refused this way are counted apart, not as failures. If the limit belongs to a "
                                   "tunnel or CDN, test against the app directly to measure the app.",
                    "details": limited})
    burst = result.get("burst")
    if burst:
        out += _burst_findings(spec, burst)
    return out


def _errors(window: dict[str, Any]) -> str:
    errors = window.get("errors") or {}
    return "; ".join(f"{k} ×{v}" for k, v in list(errors.items())[:3]) or "HTTP errors only"


def _degradation(result: dict[str, Any]) -> list[dict[str, Any]]:
    timeline = [row for row in result["timeline"] if row["users"] and row["p95_ms"] is not None]
    if len(timeline) < 10:
        return []
    fifth = max(1, len(timeline) // 5)
    early = sorted(r["p95_ms"] for r in timeline[:fifth])[fifth // 2]
    late = sorted(r["p95_ms"] for r in timeline[-fifth:])[fifth // 2]
    if late > early * 1.5 and late - early > 100:
        return [{"code": "degrades", "severity": "medium",
                 "title": f"Slows down over time: p95 from {early:.0f}ms to {late:.0f}ms",
                 "description": "With the same number of visitors, the app answered slower at the end of the test "
                                "than at the start: usually a leak (memory, connections, a growing table or cache).",
                 "details": {"early_p95_ms": early, "late_p95_ms": late}}]
    return []


def _recovery(result: dict[str, Any]) -> list[dict[str, Any]]:
    stages = result["stages"]
    if len(stages) < 5:
        return []
    base = stages[1].get("p95_ms") or 0
    after = stages[4]["start_s"] if len(stages) > 4 else None
    if not base or after is None:
        return []
    for row in result["timeline"]:
        if row["t"] >= after and row["p95_ms"] is not None and row["p95_ms"] <= base * 1.5 + 20:
            return [{"code": "recovery", "severity": "info",
                     "title": f"Recovered {row['t'] - after}s after the spike",
                     "description": f"After the peak, answers were back near the usual speed (p95 {row['p95_ms']}ms, "
                                    f"before the spike {base}ms) within {row['t'] - after}s.",
                     "details": {"seconds": row["t"] - after}}]
    return [{"code": "no-recovery", "severity": "high", "title": "Did not recover after the spike",
             "description": f"After the peak, answers stayed slower than before it (p95 before: {base}ms) until the "
                            "test ended.", "details": {"base_p95_ms": base}}]


def _burst_findings(spec: LoadSpec, burst: dict[str, Any]) -> list[dict[str, Any]]:
    rounds = burst["rounds"]
    if not rounds:
        return []
    write = spec.targets[0].method not in ("GET", "HEAD")
    accepted = max(r["accepted"] for r in rounds)
    sent = rounds[0]["sent"]
    failed = [r for r in rounds if any(k == "0" or k.startswith("5") for k in r["statuses"])]
    out = []
    if failed:
        out.append({"code": "burst-errors", "severity": "high",
                    "title": f"Simultaneous requests fail: {burst['target']}",
                    "description": f"Sending {sent} identical requests at the same instant produced errors: "
                                   f"{[r['statuses'] for r in failed]}. Look for locks, unique constraints and "
                                   "connection limits.", "details": burst})
    if write and accepted > 1:
        out.append({"code": "burst-accepted", "severity": "medium",
                    "title": f"{accepted} identical {burst['target']} accepted at the same instant",
                    "description": f"{accepted} of {sent} identical writes sent at once were all accepted. If this "
                                   "action should happen once (a payment, an order, a vote, a counter), check the "
                                   "data: a missing lock or idempotency key lets a double click or a retry do it "
                                   "twice, and concurrent read-modify-write loses updates.", "details": burst})
    return out
