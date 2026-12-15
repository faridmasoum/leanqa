"""Addresses LeanQA must never request on its own: opening them changes state (sign out, delete, a nonce-signed
action). Shared by the crawler, the link checker and the load tester, so the rule is the same everywhere."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

# A word in the path or query that means "this link does something", not "this link shows something".
ACTION_WORDS = re.compile(
    r"(^|[/_\-.=&?])(log[-_ ]?out|log[-_ ]?off|sign[-_ ]?out|sign[-_ ]?off|delete|remove|destroy|trash|"
    r"unsubscribe|deactivate|revoke|empty[-_]?trash)($|[/_\-.=&?])",
    re.I,
)
_WORDS = (r"log[-_]?out|log[-_]?off|sign[-_]?out|sign[-_]?off|delete|remove|destroy|trash|unsubscribe|deactivate|"
          r"revoke|empty[-_]?trash")
# A path segment that is the action (``/logout``, ``logout.php``, ``wp-logout``, ``delete-account``), not an article
# slug that happens to contain the word (``/how-to-delete-files``).
ACTION_SEGMENT = re.compile(rf"([a-z0-9]+[-_])?({_WORDS})([-_][a-z0-9]+)?", re.I)
# Query parameters that carry a one-time token: the link performs an action the token authorises.
TOKEN_PARAMS = re.compile(r"^(_?wpnonce|_?nonce|.*[_-]nonce|_?token|.*[_-]token|csrf.*|xsrf.*|authenticity_token|_csrf|"
                          r"signature|sig)$", re.I)
ACTION_PARAMS = re.compile(r"^(action|do|op|task|cmd)$", re.I)


def param_name(key: str) -> str:
    """A query parameter's name as meant: ``amp;_wpnonce`` (from an ``href`` escaped twice, ``&amp;amp;``) is
    ``_wpnonce``."""
    return re.sub(r"^(amp;)+", "", key, flags=re.I)


def double_escaped(raw_href: str) -> bool:
    """The ``href`` value itself holds ``&amp;``: the HTML escaped it twice, so its parameters are misnamed."""
    return "&amp;" in raw_href.lower()


def unsafe_url(url: str) -> str:
    """Why requesting ``url`` could change state ("" when it is safe to open). Never raises."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    path = parts.path or "/"
    if any(ACTION_SEGMENT.fullmatch(segment.rsplit(".", 1)[0]) for segment in path.split("/") if segment):
        return "its address names an action (sign out, delete, remove...)"
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        key = param_name(key)
        if TOKEN_PARAMS.match(key):
            return f"it carries a one-time token ({key})"
        if ACTION_PARAMS.match(key) and ACTION_WORDS.search(f"={value}"):
            return f"it performs an action ({key}={value})"
    return ""
