"""Side effects: what LeanQA may do to the app's data when nobody approved it.

On a run where side effects were not approved (``approve_side_effects`` false, no yes to the forms permission), the
click exploration must change nothing. Two layers keep that: a button whose label says it changes data ("Mark done",
"Dismiss", "Send") is not clicked at all (``writes_label``), and a write request (POST, PUT, PATCH, DELETE) that one of
LeanQA's own exploring clicks started is stopped in the browser (``engine.network``). This module holds the shared
words and the one question both layers ask: ``approved``. It never asks anyone and never touches a browser.
"""

from __future__ import annotations

import re
from typing import Any

# Labels that say "this changes data" in one click. One list, written once, used by Python and (as source text) by
# the browser. Labels that only show things (Refresh, Show, View, Open, Details, Next, Close, Filter, Sort, Search,
# Toggle view, tab names) are not in it, and neither are the words that usually open a dialog or a form first (Add,
# New, Create, Edit, Upload, Import, Invite, Book, Order): clicking those is how LeanQA finds the form behind them
# (R14-5: "Add to cart" opens a dialog whose form is then left alone), and a write one of them sends straight away is
# stopped by the network layer. Cancel, Clear and Reset close a dialog or empty a filter far more often than they
# change data ("Cancel order" is in the destructive list), so they are left to the network layer too.
_WORDS = (
    r"mark(\s+as)?(\s+(done|read|unread|complete|completed|paid|resolved|seen|shipped|sent))?",
    r"done", r"complete", r"finish", r"dismiss", r"approve", r"reject", r"accept", r"decline",
    r"send", r"resend", r"review", r"save", r"publish", r"unpublish", r"archive", r"restore", r"assign", r"move",
    r"confirm", r"apply", r"submit", r"duplicate", r"enable", r"disable", r"activate", r"lock", r"unlock", r"pin",
    r"unpin", r"star", r"like", r"follow", r"vote",
)
WRITE_LABEL_JS = r"\b(?:" + "|".join(_WORDS) + r")\b"
WRITE_LABEL = re.compile(WRITE_LABEL_JS, re.I)

# The wording of the three places that say why a control was not clicked (log, notice, report).
LEFT_ALONE_COUNT = "left alone (it would change data)"
BLOCKED_COUNT = "blocked (it tried to change data)"
NOT_APPROVED = "side effects were not approved"


def writes_label(text: str | None) -> bool:
    """Does this control label say that clicking it changes data?"""
    return bool(text and WRITE_LABEL.search(text))


def approved(ctx: Any) -> bool:
    """Were side effects approved for this run? ``approve_side_effects`` (the ``auto_approve`` option), a yes to the
    forms permission (answered in the run, in the project file or before it started). False in every other case,
    including a question not asked yet: this only reads, it never asks."""
    if ctx.options.get("auto_approve") or ctx.forms_allowed is True:
        return True
    spec = getattr(ctx, "spec", None)
    if spec is not None and spec.decided("submit_forms", ctx.base_url) is True:
        return True
    return ctx.decisions.get("submit_forms") is True
