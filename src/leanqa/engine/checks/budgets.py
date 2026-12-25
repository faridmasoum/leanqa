"""Performance budgets from leanqa.yml: the limits a team set for itself, judged against a page's measures.

Pure functions (no browser, no run): the perf audit reads the measures and the project's ``budgets`` block and asks
this module what is over its limit. A budget for a metric replaces LeanQA's built-in threshold for that metric on that
page, so one metric never files twice.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
from typing import Any

# budgets key -> the metric of the perf audit it limits
METRICS = {"lcp_ms": "lcp", "fcp_ms": "fcp", "inp_ms": "inp", "tbt_ms": "tbt", "cls": "cls", "ttfb_ms": "ttfb",
           "transfer_kb": "transfer_kb", "requests": "requests", "js_kb": "js_kb"}
# One title per metric, the same on every page and every run (exports group by it).
TITLES = {"lcp": "Over the LCP budget", "fcp": "Over the FCP budget", "inp": "Over the INP budget",
          "tbt": "Over the TBT budget", "cls": "Over the layout shift budget",
          "ttfb": "Over the server response budget", "transfer_kb": "Over the page weight budget",
          "requests": "Over the request count budget", "js_kb": "Over the JavaScript size budget"}
GENERAL = "leanqa.yml budgets"

Limits = dict[str, tuple[float, str]]  # metric -> (limit, where it comes from)


def _matches(pattern: str, path: str) -> bool:
    """A glob on the path of a page; a trailing slash does not matter."""
    stripped = pattern.rstrip("/") or "/"
    return fnmatchcase(path, pattern) or fnmatchcase(path.rstrip("/") or "/", stripped)


def limits_for(budgets: dict[str, Any] | None, path: str) -> Limits:
    """The budgets that apply to the page at ``path``: the general values, each replaced by the ``paths`` pattern
    that matches the page (the later pattern wins when several match). Empty without budgets."""
    if not budgets:
        return {}
    out: Limits = {}
    for key, metric in METRICS.items():
        if budgets.get(key) is not None:
            out[metric] = (float(budgets[key]), GENERAL)
    for pattern, values in (budgets.get("paths") or {}).items():
        if not _matches(str(pattern), path):
            continue
        for key, metric in METRICS.items():
            if (values or {}).get(key) is not None:
                out[metric] = (float(values[key]), f'{GENERAL}.paths "{pattern}"')
    return out


def show(metric: str, value: float) -> str:
    """A value the way the issue says it."""
    if metric == "cls":
        return f"CLS {value:g}"
    if metric in ("lcp", "fcp", "inp", "tbt", "ttfb"):
        return f"{value:g}ms"
    if metric == "requests":
        return f"{value:g} requests"
    return f"{value:g} KB"


def findings(m: dict[str, Any], limits: Limits) -> list[tuple[str, str, str, str, str]]:
    """(severity, title, metric, measured, description) for each measure over its budget. A measure the browser did
    not give (None) is not judged; neither is an unknown LCP (0)."""
    out = []
    for metric, (limit, source) in limits.items():
        value = m.get(metric)
        if value is None or (metric == "lcp" and not value) or value <= limit:
            continue
        out.append(("medium", TITLES[metric], metric, show(metric, value),
                    f"The budget is {show(metric, limit)} ({source})."))
    return out
