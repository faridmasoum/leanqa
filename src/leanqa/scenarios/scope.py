"""Testing one part of a project, and only that part: some pages, some checks, one component.

An agent asks for it with ``paths`` (pages, ``/admin`` also covers what is under it, ``/orders/:id`` one level),
``checks`` (which kinds of test), ``selector`` (one component on those pages) and ``follow_links`` (also the pages
those pages link to, inside the same paths). The run then opens nothing outside the paths, runs exactly the checks
asked for, and reports for each page and check whether it ran or why not (get_coverage).
"""

from __future__ import annotations

from typing import Any

from .model import Scenario, statuses

PAGE_AUDITS = ("a11y", "perf", "layout", "images", "links", "seo", "security", "i18n", "visual", "network", "html")
# check name -> what it covers. Console errors and failed requests are always watched on every opened page.
CHECKS: dict[str, str] = {
    "a11y": "accessibility (axe-core): contrast, labels, roles, headings, landmarks",
    "perf": "load timings: LCP, CLS, TTFB, page weight",
    "layout": "sideways overflow, tiny tap targets, broken layout",
    "images": "broken, stretched, oversized and blurry images",
    "links": "broken links and redirects that lead nowhere",
    "seo": "title, description, viewport, headings, canonical, indexing, Open Graph, hreflang, JSON-LD, robots.txt, "
           "sitemap",
    "security": "security headers, cookies, mixed content, password over http",
    "i18n": "right-to-left text, garbled encoding, unrendered placeholders",
    "visual": "pixel difference from the accepted baseline",
    "network": "what makes a page slow or heavy on the wire: uncompressed text, files without caching, slow answers, "
               "redirect chains, repeated requests, heavy images, third-party weight, HTTP/1.1",
    "html": "mistakes in the served markup: duplicate ids, no doctype, lang or charset, misnested or unclosed tags, "
            "deprecated elements",
    "clicks": "every button, tab, menu and dialog is clicked and its effect checked (dialog accessibility too)",
    "forms": "empty, invalid, hostile (XSS) and double submissions; field rules; a valid submission. Needs consent",
    "keyboard": "Tab order, focus traps, visible focus",
    "slow_network": "the page on a slow mobile connection",
    "offline": "the page with the connection cut: opened offline, then an in-page action that fetches. Opt-in",
    "unused_code": "JavaScript and CSS the page loads but never runs, own files and third-party apart "
                   "(Chromium). Opt-in",
    "memory": "the JavaScript heap after each of several visits: does it keep growing? (Chromium). Opt-in",
    "nav_resilience": "back, forward and reload in the middle of the journey",
    "not_found": "how the site answers an address that does not exist",
    "api": "the app's own API calls: errors, leaked stack traces or secrets, answers without sign-in",
    "api_access": "every REST route called as each identity below its owner (signed out, other roles, no or a "
                  "wrong nonce): an access matrix. On by default for WordPress plugins (audits.api_access)",
    "mobile": "the same pages and checks again at phone size",
    "tablet": "the same pages and checks again at tablet size",
    "console": "console errors, uncaught exceptions and failed requests on each page opened (always watched; named "
               "alone it opens the pages in scope and runs no other check)",
    "flicker": "content (a heading, a status line) that goes blank while a click's requests are in flight, then "
               "comes back: opt-in, for scenario clicks",
}
# Names people use for a check, and the check they mean.
CHECK_HINTS = {
    "errors": "console", "js": "console", "javascript": "console", "console_errors": "console",
    "network_errors": "console", "js_errors": "console", "caching": "network", "compression": "network",
    "requests": "network", "accessibility": "a11y", "axe": "a11y", "contrast": "a11y", "responsive": "layout",
    "performance": "perf", "speed": "perf", "lighthouse": "perf", "tab": "keyboard", "focus": "keyboard",
    "headers": "security", "security_headers": "security", "broken_links": "links", "404": "not_found",
    "pwa": "offline", "service_worker": "offline", "no_connection": "offline", "leak": "memory",
    "memory_leak": "memory", "heap": "memory", "dead_code": "unused_code", "bundle_size": "unused_code",
    "code_coverage": "unused_code", "markup": "html", "doctype": "html", "duplicate_ids": "html",
    "html_validation": "html", "robots": "seo", "sitemap": "seo", "canonical": "seo",
}
DEFAULT_CHECKS = (*PAGE_AUDITS, "clicks", "forms", "keyboard", "api")
# checks=["scenarios"] / ["none"] / [] (explicitly empty): run only the given scenarios, no audits. Stored as NONE.
NONE = "none"
SCENARIOS_ONLY = ("none", "scenarios", "scenarios_only", "scenarios-only", "only_scenarios")


class ScopeError(ValueError):
    pass


def suggest(name: str) -> str:
    """The check someone most likely meant by an unknown name, or ""."""
    import difflib

    key = name.strip().lower().replace("-", "_").replace(" ", "_")
    if key in CHECK_HINTS:
        return CHECK_HINTS[key]
    close = difflib.get_close_matches(key, list(CHECKS), n=1, cutoff=0.6)
    return close[0] if close else ""


def unknown_text(unknown: list[str]) -> str:
    """“console” (did you mean …?), one per unknown name."""
    return ", ".join(f"“{n}”" + (f" (did you mean {s}?)" if (s := suggest(n)) else "") for n in unknown)


def split_checks(checks: Any) -> tuple[list[str], list[str]]:
    """The check names asked for, and the unknown ones (left out). None or "": every default check. "scenarios"
    or "none": no check at all, only the given scenarios run (console errors and failed requests are still
    watched). Raises ScopeError only when no name at all is known: a typo in one name does not stop the others."""
    if checks in (None, "", []):
        return list(DEFAULT_CHECKS), []
    if isinstance(checks, str):
        checks = [c.strip() for c in checks.replace(";", ",").split(",")]
    names = [str(c).strip().lower() for c in checks if str(c).strip()]
    if names and all(n in SCENARIOS_ONLY for n in names):
        return [NONE], []
    names = [n for n in names if n not in SCENARIOS_ONLY]
    unknown = [n for n in names if n not in CHECKS]
    known = list(dict.fromkeys(n for n in names if n in CHECKS))
    if unknown and not known:
        raise ScopeError(f"unknown checks: {unknown_text(unknown)}. Known: {', '.join(CHECKS)}; or \"scenarios\" "
                         "(also \"none\" or an empty list) to run only the given scenarios, without audits")
    return known, unknown


def split_skipped(skip: Any) -> tuple[list[str], list[str]]:
    """The checks a caller asked to leave out (same names as ``checks``), and the unknown names. Nothing asked:
    nothing left out. Raises ScopeError when no name is known: a typo must not start a run that still has the
    check the caller wanted skipped."""
    if skip in (None, "", []):
        return [], []
    known, unknown = split_checks(skip)
    return [c for c in known if c != NONE], unknown


def signin_choice(signin: Any, goal: str = "") -> str:
    """``"skip"`` when the caller asked not to sign in (the ``signin`` argument, or a goal that says so), else "".
    ``"ask"`` is today's behaviour and overrides the goal. Raises ScopeError for another value."""
    from .intent import read_goal

    value = str(signin or "").strip().lower()
    if value not in ("", "skip", "ask"):
        raise ScopeError(f"signin must be \"skip\" (do not sign in) or \"ask\" (ask for an account when a page "
                         f"needs one), or empty; got “{str(signin)[:40]}”")
    if value == "ask":
        return ""
    return "skip" if value == "skip" or read_goal(goal)["signin"] == "skip" else ""


def clean_checks(checks: Any) -> list[str]:
    """The known check names asked for (see split_checks); unknown ones are left out."""
    return split_checks(checks)[0]


def clean_paths(paths: Any) -> list[str]:
    if isinstance(paths, str):
        paths = [p.strip() for p in paths.replace(";", ",").split(",")]
    out = []
    for raw in paths or []:
        path = str(raw).strip()
        if not path:
            continue
        if path.startswith(("http://", "https://")):
            from urllib.parse import urlsplit

            parts = urlsplit(path)
            path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if not path.startswith("/"):
            path = "/" + path
        out.append(path)
    return list(dict.fromkeys(out))


def scenarios_only(checks: Any) -> bool:
    """Was the run asked for its scenarios only, without any audit?"""
    return list(checks or []) == [NONE]


def scenarios_for_scope(paths: list[str], checks: list[str], *, follow_links: bool = False,
                        selector: str = "", start: str = "") -> list[Scenario]:
    """The scenarios that test exactly ``paths`` with exactly ``checks``. No paths: the whole site, only those
    checks, from ``start`` (the page the caller pointed at) when one is given."""
    whole = not paths
    openable = [p for p in paths if ":" not in p and "*" not in p] or ([start, "/"] if start and whole else ["/"])
    audits = [c for c in checks if c in PAGE_AUDITS]
    crawl: dict[str, Any] = {
        "start": openable, "depth": 3 if whole else (2 if follow_links else 0), "use_routes": whole,
        "max_pages": 25 if whole or follow_links else len(openable), "audits": audits, "interact": "clicks" in checks,
    }
    steps: list[dict[str, Any]] = [{"crawl": crawl}]
    if "forms" in checks:
        steps.append({"fuzz_forms": {"max_forms": 8 if follow_links else max(4, 2 * len(openable))}})
    steps += _step_checks(openable, checks)
    label = _label(openable, whole)
    where = f" ({selector})" if selector else ""
    scenarios = [Scenario.from_dict({"name": f"Requested: {label}{where}", "tags": ["scope"], "steps": steps})]
    for viewport in ("mobile", "tablet"):
        if viewport in checks:
            small = {**crawl, "interact": False,
                     "audits": [a for a in audits if a in ("a11y", "layout", "images", "visual")] or ["layout"]}
            scenarios.append(Scenario.from_dict({"name": f"Requested: {label}{where} on a {viewport}",
                                                 "viewport": viewport, "tags": ["scope"],
                                                 "steps": [{"crawl": small}]}))
    return scenarios


# Checks that only run as a step of their own (a crawl's page audits never run them).
STEP_CHECKS = ("keyboard", "slow_network", "nav_resilience", "not_found", "offline", "unused_code", "memory")


def _label(openable: list[str], whole: bool) -> str:
    return "the whole site" if whole else \
        ", ".join(openable[:3]) + (f" and {len(openable) - 3} more" if len(openable) > 3 else "")


def _path_key(path: str) -> str:
    base, _, query = str(path).partition("?")
    return (base.rstrip("/") or "/") + (f"?{query}" if query else "")


def expected_statuses(scenarios: list[Scenario]) -> dict[str, list[int]]:
    """The HTTP status the given scenarios expect of each page they open with goto {path, expect_status}, so a
    visit LeanQA adds to the same page expects the same answer (round 16: a keyboard pass on a page the caller
    said answers 410 failed on that 410). A page also opened plainly somewhere may answer 200 too."""
    found: dict[str, set[int]] = {}
    plain: set[str] = set()
    for scenario in scenarios:
        for step in [*scenario.setup, *scenario.steps, *scenario.teardown]:
            if step.action != "goto":
                continue
            value = step.value
            path = value.get("path") or value.get("url") if isinstance(value, dict) else value
            if not path:
                continue
            key = _path_key(str(path))
            if isinstance(value, dict) and "expect_status" in value:
                try:
                    found.setdefault(key, set()).update(statuses(value["expect_status"]))
                except ValueError:
                    continue
            else:
                plain.add(key)
    return {key: sorted(codes | ({200} if key in plain else set())) for key, codes in found.items()}


def _visit(path: str, expected: dict[str, list[int]] | None) -> dict[str, Any]:
    codes = (expected or {}).get(_path_key(path))
    if not codes:
        return {"goto": path}
    return {"goto": {"path": path, "expect_status": codes[0] if len(codes) == 1 else codes}}


def _step_checks(openable: list[str], checks: list[str],
                 expected: dict[str, list[int]] | None = None) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for path in openable:
        if "keyboard" in checks:
            steps += [_visit(path, expected), {"keyboard_nav": None}]
        if "slow_network" in checks:
            steps += [_visit(path, expected), {"slow_network": None}]
    # These open the pages themselves (offline and memory reload or leave them, unused_code needs the load).
    if "offline" in checks:
        steps.append({"offline": list(openable)})
    if "unused_code" in checks:
        steps.append({"unused_code": list(openable)})
    if "memory" in checks:
        steps += [{"memory": {"path": path}} for path in openable]
    if "nav_resilience" in checks:
        steps += [_visit(openable[0], expected), {"nav_resilience": None}]
    if "not_found" in checks:
        steps.append({"not_found": None})
    return steps


def checks_beside_scenarios(paths: list[str], checks: list[str], *, start: str = "",
                            scenarios: list[Scenario] | None = None) -> list[Scenario]:
    """Given scenarios run as they are, and the page audits asked for run on the pages they open. A check that
    only runs as its own step (keyboard, slow_network, nav_resilience, not_found) would never run there: one
    added scenario runs those on the requested pages (or the start page). A page the given ``scenarios`` open
    with an expected status is opened expecting the same status."""
    wanted = [c for c in checks if c in STEP_CHECKS]
    if not wanted:
        return []
    openable = [p for p in paths if ":" not in p and "*" not in p] or [start or "/"]
    return [Scenario.from_dict({"name": f"Requested checks ({', '.join(wanted)}): {_label(openable, False)}",
                                "tags": ["scope"],
                                "steps": _step_checks(openable, wanted, expected_statuses(scenarios or []))})]


def coverage_verdict(summary: dict[str, Any], how: str = "") -> dict[str, Any] | None:
    """Did every requested check run on every page? The same answer for every report (MCP text, CLI, HTML,
    JUnit, JSON). ``how``: where to read which check did not run, added to an incomplete verdict."""
    coverage = summary.get("coverage") or {}
    pages = coverage.get("pages") or []
    if not pages:
        return None
    count = int(coverage.get("count") or len(pages))
    gaps = int(coverage.get("gaps") or 0)
    if scenarios_only((summary.get("scope") or {}).get("checks")):
        state = "no_checks"
        text = (f"COVERAGE: {count} pages visited by the scenarios; no checks were requested, so only the scenarios' "
                "own steps (and console errors and failed requests) judged them.")
    elif gaps:
        state = "incomplete"
        never = coverage.get("never_ran") or {}
        named = "; ".join(f"{check} did not run on any page ({why})" for check, why in never.items())
        rest = gaps - len(never)
        text = (f"COVERAGE: {count} pages. SCOPE INCOMPLETE: " + "; ".join(filter(None, [
            named, f"{rest} check(s) did not run somewhere" if rest else ""]))
                + (f"; {how} says which and why" if how else "") + ". Do not report those parts as tested.")
    else:
        state = "complete"
        text = f"COVERAGE: {count} pages. SCOPE COMPLETE: every requested check ran on each."
    return {"state": state, "pages": count, "gaps": gaps, "text": text}


def describe(scope: dict[str, Any], visited: list[str] | None = None, audits: list[str] | None = None) -> str:
    """The SCOPE line. ``visited``: the paths the run opened (pages a scenario went to outside the requested
    paths are named, so "only /login" is not claimed of a run that opened more). ``audits``: the project's
    page-audit setting, which narrows the checks listed."""
    from ..projectfile import path_matches

    wanted = scope.get("paths") or []
    paths = ", ".join(wanted)
    line = ("the whole site" if not paths else f"only {paths}") + (" and the pages they link to inside those paths" if scope.get("follow_links") else "")
    outside = [p for p in visited or [] if wanted and not any(path_matches(w.split("?")[0], p) for w in wanted)]
    if outside:
        line = (f"{paths} + pages the scenarios visited ({len(outside)}: {', '.join(outside[:5])}"
                + (f" and {len(outside) - 5} more" if len(outside) > 5 else "")
                + "; watched for errors and failed requests, page audits only inside the requested paths)")
    if scope.get("selector"):
        line += f", inside {scope['selector']}"
    ignored = scope.get("ignored") or []
    tail = f"; not run, unknown: {unknown_text(ignored)}" if ignored else ""
    if scenarios_only(scope.get("checks")):
        return (line + "; checks: none (only the given scenarios ran; console errors and failed requests were "
                "watched)" + tail)
    checks = list(scope.get("checks") or DEFAULT_CHECKS)
    if audits is not None:
        checks = [c for c in checks if c not in PAGE_AUDITS or c in audits]
    own = int(scope.get("scenarios") or 0)
    if own:  # the caller's scenarios ran too: "scenarios" was asked for, or they came with the checks
        checks.insert(0, f"scenarios ({own})")
    return line + f"; checks: {', '.join(checks) or 'none'}" + tail
