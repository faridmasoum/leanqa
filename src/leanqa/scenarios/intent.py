"""What a plain-language goal says it does NOT want: one place that reads it, so every goal regex sees only what the
caller asked for. "Do NOT submit any form or fuzz inputs. Skip sign-in." names forms and sign-in, and means the
opposite of what a keyword search for them reads (round 18: it planned the forms pack and asked for an account)."""

from __future__ import annotations

import re
from typing import Any

# A clause ends at a full stop, colon, semicolon, "!" or "?" followed by white space (or the end), or a new line: so
# "http://host" and "/chat/x.html" stay whole.
CLAUSE_END = re.compile(r"[.:;!?](?=\s|$)|\n")
# The words that negate the rest of their clause. "not found" is a kind of page, not a negation.
NEGATION = re.compile(r"\b(?:skip|no|not(?!\s+found\b)|never|without|do\s+not|don[’']?t|avoid)\b", re.I)
SIGNIN_WORD = re.compile(r"\b(?:sign|log)[\s-]*in\b", re.I)
FORMS_WORD = re.compile(r"\bforms?\b|\bfuzz|\bsubmit|\bfill|\binputs?\b", re.I)
READ_ONLY = re.compile(r"\bread[\s-]?only\b", re.I)
PUBLIC_ONLY = re.compile(r"\bpublic\b[^.:;!?\n]*?\bonly\b", re.I)


def _clauses(goal: str) -> list[str]:
    """The goal cut into clauses, end marks left out."""
    return [part.strip() for part in CLAUSE_END.split(goal or "") if part.strip()]


def _split(goal: str) -> tuple[list[str], list[str]]:
    """(what each clause says before a negation, the negated rest of each clause)."""
    kept: list[str] = []
    negated: list[str] = []
    for clause in _clauses(goal):
        found = NEGATION.search(clause)
        if found is None:
            kept.append(clause)
            continue
        if clause[:found.start()].strip():
            kept.append(clause[:found.start()].strip())
        negated.append(clause[found.start():])  # a comma or "or"/"and" list after it stays inside the negation
    return kept, negated


def without_negated(goal: str) -> str:
    """The goal without its negated clauses ("Do NOT submit, create, edit or delete anything" is gone), for every
    regex that looks for what the goal asks to test."""
    return ". ".join(_split(goal)[0])


def read_goal(goal: str) -> dict[str, Any]:
    """What the goal says about sign-in and forms: ``signin`` is "skip" when it says to leave sign-in out (or to
    test public pages only), ``forms`` is False when it says to submit and fuzz nothing (or is read-only), else
    None; ``read_only`` is true when ``forms`` is False."""
    _, negated = _split(goal)
    skip_signin = any(SIGNIN_WORD.search(part) for part in negated) or bool(PUBLIC_ONLY.search(goal or ""))
    no_forms = any(FORMS_WORD.search(part) for part in negated) or bool(READ_ONLY.search(goal or ""))
    return {"signin": "skip" if skip_signin else None, "forms": False if no_forms else None,
            "read_only": no_forms}
