"""The app's other hosts (``also_hosts`` in leanqa.yml): the pages the run opened are opened signed out on each host
too, and the buttons and links a visitor sees are compared. A difference is reported, since the same code and
database should show the same actions (a license registered to one host hides paid menu items on another). A host
that does not answer fails the run: it was declared, so it was meant to be tested."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ..context import RunContext

MAX_PAGES = 8
# The labels of the buttons and links a person can see, in the page and its open shadow roots.
VISIBLE_ACTIONS = r"""
() => {
  const q = window.__leanqa;
  const out = new Set();
  for (const el of q.deepAll('a[href], button, [role=button], [role=menuitem], [role=tab], input[type=submit], input[type=button]')) {
    if (el.closest('[data-leanqa-hud]') || !q.rendered(el)) continue;
    const label = ((el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim()).slice(0, 60);
    if (label) out.add(label);
  }
  return Array.from(out).slice(0, 300);
}
"""


async def compare(ctx: RunContext, session: Any) -> None:
    """Open the pages the run opened (signed out) on the base URL and on each of ``also_hosts``, and report actions
    shown on one host only. Every host and page compared is logged."""
    base = ctx.base_url.rstrip("/")
    paths = sorted(ctx.opened or {"/"})[:MAX_PAGES]
    origin = f"{urlsplit(base).scheme}://{urlsplit(base).netloc}"
    if ctx.signed_in:
        await session.forget_state(origin)  # a visitor's view on both hosts: the same identity on each
    page = await session.acquire_page()
    try:
        for other in ctx.spec.also_hosts if ctx.spec is not None else []:
            other_host = urlsplit(other).netloc
            if not await _answers(page, other):
                ctx.log(f"also_hosts: {other} did not answer: reported as a blocking issue", "warning")
                await ctx.add_issue(
                    "host-difference", "high", f"A declared host does not answer: {other_host}",
                    f"leanqa.yml lists {other} under also_hosts, but it did not answer, so the app was tested on "
                    f"{urlsplit(base).netloc} only. Start it (or the tunnel) and run again, or remove it from "
                    "also_hosts.", url=other, fingerprint=f"host-down|{other_host}")
                continue
            for path in paths:
                here = await _actions(page, base + path)
                there = await _actions(page, other + path)
                if here is None or there is None:
                    continue
                only_here = sorted(set(here) - set(there))
                only_there = sorted(set(there) - set(here))
                ctx.log(f"also_hosts: {path} on {urlsplit(base).netloc} and {other_host}: {len(here)} / "
                        f"{len(there)} actions, {len(only_here) + len(only_there)} differ")
                if not only_here and not only_there:
                    continue
                lines = ([f"Only on {urlsplit(base).netloc}: " + ", ".join(f"«{a}»" for a in only_here[:20])]
                         if only_here else []) + ([f"Only on {other_host}: " + ", ".join(
                             f"«{a}»" for a in only_there[:20])] if only_there else [])
                await ctx.add_issue(
                    "host-difference", "medium", f"Visible actions differ between hosts on {path}",
                    f"{path} shows a visitor different buttons and links on {urlsplit(base).netloc} and on "
                    f"{other_host} (declared in also_hosts).\n\n" + "\n".join(lines)
                    + "\n\nThe same app should offer the same actions on each of its addresses; a license, plan or "
                    "setting tied to one host is the usual cause.", url=other + path,
                    details={"path": path, "hosts": [urlsplit(base).netloc, other_host], "only_base": only_here,
                             "only_other": only_there},
                    fingerprint=f"host-difference|{other_host}|{path}")
    finally:
        await session.release_page(page)


async def _answers(page: Any, url: str) -> bool:
    try:
        response = await page.goto(url, wait_until="domcontentloaded", timeout=15000)
    except Exception:
        return False
    return response is None or response.status < 500


async def _actions(page: Any, url: str) -> list[str] | None:
    from ..crawler import settle

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        await settle(page, quiet_ms=800)
        return list(await page.evaluate(VISIBLE_ACTIONS))
    except Exception:
        return None
