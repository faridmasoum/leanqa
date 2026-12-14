"""Run reports: a self-contained HTML page, JUnit XML for CI, and JSON."""

from __future__ import annotations

import base64
import datetime as dt
import html
import io
import json
from typing import TYPE_CHECKING, Any
from xml.sax.saxutils import escape, quoteattr

from PIL import Image

if TYPE_CHECKING:
    from ..core import LeanQA

SEVERITY_COLORS = {"critical": "#b91c1c", "high": "#dc2626", "medium": "#d97706", "low": "#2563eb", "info": "#6b7280"}


def render_report(core: LeanQA, run_id: str, fmt: str) -> tuple[bytes, str]:
    """Every format shows the project's own issues as its issues. Issues of other plugins, the theme or trackers
    (``third_party: true``) and of the site as a whole (``origin: site``) are kept apart, out of pass/fail."""
    run = core.run_detail(run_id)
    if fmt == "json":
        everything = run["issues"]
        run = {**run, "issues": [i for i in everything if i["origin"] == "own"],
               "other_issues": [i for i in everything if i["origin"] != "own"]}
        return json.dumps(run, ensure_ascii=False, indent=2).encode(), "application/json"
    if fmt in ("xml", "junit", "junit.xml"):
        return junit(run).encode(), "application/xml"
    if fmt == "html":
        return html_report(core, run).encode(), "text/html; charset=utf-8"
    raise ValueError("report format must be html, json or xml")


def junit(run: dict[str, Any]) -> str:
    """One <testcase> per scenario, plus one per blocking issue so CI surfaces them."""
    results, issues = run["results"], [i for i in run["issues"] if i.get("origin", "own") == "own"]
    blocking = [i for i in issues if i["severity"] in ("critical", "high") and i["kind"] != "assertion"]
    failures = sum(r["status"] == "failed" for r in results) + len(blocking)
    seconds = (run.get("summary") or {}).get("duration_ms", 0) / 1000
    name = (run.get("project") or {}).get("name", "leanqa")
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuite name={quoteattr("LeanQA: " + name)} tests="{len(results) + len(blocking)}" '
           f'failures="{failures}" time="{seconds:.2f}">']
    for result in results:
        out.append(f'  <testcase classname="scenario" name={quoteattr(result["name"])} time="{result["duration_ms"] / 1000:.2f}">')
        if result["status"] == "failed":
            out.append(f"    <failure message={quoteattr(result['error'][:200])}>{escape(result['error'])}</failure>")
        elif result["status"] == "cancelled":
            out.append("    <skipped/>")
        out.append("  </testcase>")
    for issue in blocking:
        out.append(f'  <testcase classname={quoteattr("issue." + issue["kind"])} name={quoteattr(issue["title"])}>')
        out.append(f"    <failure message={quoteattr(issue['severity'] + ': ' + issue['url'])}>{escape(issue['description'])}</failure>")
        out.append("  </testcase>")
    out.append("</testsuite>")
    return "\n".join(out)


def _thumb(core: LeanQA, relative: str) -> str:
    """Screenshots are embedded so the report is one file that can be mailed or attached to a ticket."""
    if not relative:
        return ""
    path = core.settings.artifacts_dir / relative
    try:
        image = Image.open(path).convert("RGB")
        image.thumbnail((1100, 1100))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=60)
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
    except Exception:
        return ""


def html_report(core: LeanQA, run: dict[str, Any]) -> str:
    e = html.escape
    summary = run.get("summary") or {}
    project = run.get("project") or {}
    results = run["results"]
    issues = [i for i in run["issues"] if i.get("origin", "own") == "own"]
    others = [i for i in run["issues"] if i.get("origin", "own") != "own"]
    when = dt.datetime.fromtimestamp(run["created_at"]).strftime("%Y-%m-%d %H:%M")
    ai = summary.get("ai", {})
    counts = (summary.get("issues") or {}).get("by_severity", {})
    chips = "".join(
        f'<span class="chip" style="background:{SEVERITY_COLORS[s]}">{counts[s]} {s}</span>'
        for s in SEVERITY_COLORS if counts.get(s)
    ) or '<span class="chip" style="background:#16a34a">no issues</span>'
    rows = "".join(
        f"<tr><td>{'✓' if r['status'] == 'passed' else '✗' if r['status'] == 'failed' else '–'}</td>"
        f"<td>{e(r['name'])}</td><td>{e(r['source'])}</td><td>{r['duration_ms'] / 1000:.1f}s</td>"
        f"<td>{e(r['error'])}</td></tr>" for r in results
    )
    cards = []
    for issue in issues:
        shot = _thumb(core, issue["screenshot"])
        image = f'<img src="{shot}" alt="screenshot" loading="lazy">' if shot else ""
        cards.append(
            f'<article><header><span class="chip" style="background:{SEVERITY_COLORS[issue["severity"]]}">'
            f'{issue["severity"]}</span> <span class="kind">{e(issue["kind"])}</span> <h3>{e(issue["title"])}</h3></header>'
            f'<p class="url">{e(issue["url"])}</p><pre>{e(issue["description"])}</pre>{image}</article>'
        )
    other_rows = "".join(
        f"<tr><td>{e(i['origin'].replace('_', '-'))}</td><td>{e(i['severity'])}</td><td>{e(i['title'])}</td>"
        f"<td>{e((i.get('details') or {}).get('source_root') or i['url'])}</td></tr>" for i in others)
    others_block = (f"<details><summary>Not the project's: {len(others)} issues of other plugins, the theme, "
                    "trackers or the site itself (out of pass/fail)</summary><table><tr><th>Origin</th><th>Severity"
                    f"</th><th>Issue</th><th>Source</th></tr>{other_rows}</table></details>") if others else ""
    notes = "".join(
        f'<article class="note"><h3>{e(n["title"])}</h3>'
        + (' <span class="chip" style="background:#0284c7">needs a ' + e(n["needs_model"]) + ' model</span>' if n.get("needs_model") else "")
        + f'<p class="url">{e(n.get("url") or "")}</p><pre>{e(n["detail"])}</pre></article>'
        for n in summary.get("notices") or []
    )
    notes_block = f"<h2>Needs your attention</h2>{notes}" if notes else ""
    status = run["status"]
    color = {"passed": "#16a34a", "failed": "#dc2626"}.get(status, "#6b7280")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>LeanQA report: {e(project.get('name', ''))}</title>
<style>
body{{font:15px/1.5 system-ui,sans-serif;margin:0;background:#f8fafc;color:#0f172a}}
main{{max-width:1000px;margin:0 auto;padding:24px}}
h1{{margin:0 0 4px}} .muted{{color:#64748b}}
.status{{display:inline-block;padding:2px 10px;border-radius:999px;color:#fff;background:{color};font-weight:600}}
.chip{{display:inline-block;padding:1px 8px;border-radius:999px;color:#fff;font-size:12px;margin-right:4px}}
table{{width:100%;border-collapse:collapse;background:#fff;border-radius:8px;overflow:hidden;margin:12px 0}}
td,th{{padding:8px 10px;border-bottom:1px solid #e2e8f0;text-align:left;vertical-align:top}}
article{{background:#fff;border:1px solid #e2e8f0;border-radius:8px;padding:14px;margin:12px 0}}
article h3{{display:inline;font-size:16px;margin:0}} .kind{{color:#64748b;font-size:12px;text-transform:uppercase}}
.url{{color:#2563eb;margin:4px 0;word-break:break-all}} pre{{white-space:pre-wrap;font:13px/1.5 ui-monospace,monospace;margin:8px 0}}
.note{{border-color:#f59e0b;background:#fffbeb}}
img{{max-width:100%;border:1px solid #e2e8f0;border-radius:6px}}
</style></head><body><main>
<h1>{e(project.get('name', 'Project'))}</h1>
<p class="muted">{e(project.get('base_url', ''))} · {when} · run {e(run['id'])}</p>
<p><span class="status">{e(status)}</span> &nbsp; {chips}</p>
<p class="muted">{summary.get('pages', 0)} pages · {(summary.get('scenarios') or {}).get('passed', 0)}/{(summary.get('scenarios') or {}).get('total', 0)} scenarios passed
· {summary.get('duration_ms', 0) / 1000:.0f}s · AI: {ai.get('calls', 0)} calls ({ai.get('cached', 0)} cached), ${ai.get('cost_usd', 0):.4f}</p>
{notes_block}
<h2>Scenarios</h2><table><tr><th></th><th>Scenario</th><th>Source</th><th>Time</th><th>Error</th></tr>{rows}</table>
<h2>Issues ({len(issues)})</h2>{''.join(cards) or '<p>No issues found.</p>'}
{others_block}
<p class="muted">Generated by LeanQA</p></main></body></html>"""
