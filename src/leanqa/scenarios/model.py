"""The scenario DSL: a small YAML format with semantic targets.

Example::

    name: Sign in
    tags: [auth]
    steps:
      - goto: /login
      - fill: {target: {label: Email}, value: user@example.com}
      - click: {role: button, name: Sign in}
      - expect_url: /dashboard
      - expect_text: Welcome back
"""

from __future__ import annotations

import difflib
import math
import re
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

VIEWPORTS: dict[str, dict[str, int]] = {
    "desktop": {"width": 1366, "height": 800},
    "tablet": {"width": 820, "height": 1180},
    "mobile": {"width": 390, "height": 844},
}

AUDITS = ("a11y", "perf", "layout", "images", "links", "seo", "security", "i18n", "visual", "network", "html")

# action -> (takes a target, takes a value)
ACTIONS: dict[str, tuple[bool, bool]] = {
    "goto": (False, True),
    "click": (True, False),
    "dblclick": (True, False),
    "hover": (True, False),
    "fill": (True, True),
    "select": (True, True),
    "check": (True, False),
    "uncheck": (True, False),
    "upload": (True, True),
    "press": (False, True),
    "wait": (False, True),
    "wait_for": (True, False),
    "wait_until": (False, True),
    "back": (False, False),
    "forward": (False, False),
    "reload": (False, False),
    "reload_keeps": (False, True),  # reload, then the named regions show what they showed before
    "viewport": (False, True),
    "screenshot": (False, True),
    "inspect": (False, True),  # save what the page is made of: markup, text, outline, speed, storage, picture
    "expect_text": (False, True),
    "expect_request": (False, True),
    "expect_response": (False, True),
    "expect_no_text": (False, True),
    "expect_url": (False, True),
    "expect_title": (False, True),
    "expect_visible": (True, False),
    "expect_hidden": (True, False),
    "expect_value": (True, True),
    "expect_count": (True, True),
    "expect_status": (False, True),
    "expect_no_failures": (False, True),  # no failed answer (400+, or none) from these addresses so far
    "expect_cookie": (False, True),  # a cookie is set (or not) with these attributes
    "expect_storage": (False, True),  # a localStorage / sessionStorage key holds (or does not hold) a value
    "expect_no_console_errors": (False, True),  # no console error or uncaught exception since the page opened
    "expect_download": (False, True),  # click something, the browser downloads a file: name, size, type
    "mailbox": (False, True),  # read a code or link from a local test mailbox into a ${variable}
    "expect_image_text": (False, True),  # text drawn in pixels (a banner, a canvas, a chart) is read and compared
    # HTTP and payments
    "request": (False, True),
    "stripe_test_pay": (False, True),
    # smart, multi-page actions
    "crawl": (False, True),
    "audit": (False, True),
    "fuzz_forms": (False, True),
    "keyboard_nav": (False, True),
    "not_found": (False, True),
    "slow_network": (False, True),
    "throttle": (False, True),  # slower network and CPU for the rest of the scenario (or offline)
    "offline": (False, True),  # the page with the connection cut: reload, then an in-page action
    "unused_code": (False, True),  # JavaScript and CSS a page loads but never runs (Chromium)
    "memory": (False, True),  # the JavaScript heap after each visit of a page (Chromium)
    "nav_resilience": (False, True),
    "ask_vision": (False, True),
    # handed to the coding agent behind the run (see leanqa.mcp.protocol)
    "ask_agent": (False, True),
    # a shell command on this machine (wp-cli, artisan, a seed script), allowed by commands.allow
    "command": (False, True),
}

MAX_WAIT_MS = 120_000  # wait: a fixed pause
MAX_WAIT_UNTIL_MS = 300_000  # wait_until and request retry_until: polling for something that becomes true later
MAX_STABLE_MS = 10_000  # stable_ms: how long a waited-for state must hold
# Steps that take stable_ms: the state must hold that long, not only be true once (a text the app clears for a
# moment while it loads the next screen is not "gone").
STABLE_STEPS = ("wait_until", "expect_no_text", "expect_hidden")
MAX_COMMAND_MS = 600_000
WAIT_UNTIL_KEYS = ("text", "no_text", "url", "target", "settled")
COMMAND_KEYS = {"run", "expect_exit", "timeout_ms", "save", "cwd"}
RETRY_KEYS = {"status", "json", "timeout_ms", "every_ms", "resend"}

TARGET_KEYS = ("testid", "role", "name", "label", "placeholder", "text", "alt", "title", "css", "xpath")
TARGET_OPTIONS = ("exact", "nth", "frame", "last")
# Text checks that can be scoped to some elements (within: TARGET, last: N), e.g. the newest chat message only.
SCOPED_TEXT = ("expect_text", "expect_no_text")


def did_you_mean(word: str, choices: Any) -> str:
    """' (did you mean css?)' when a close match exists, else ''."""
    close = difflib.get_close_matches(str(word).lower(), [str(c) for c in choices], n=1, cutoff=0.6)
    return f" (did you mean {close[0]}?)" if close else ""


# Step names people write that LeanQA has under another form: checked before the closest-spelling guess, which
# would pick a step that does something else (wait_for_url -> wait_for, which waits for an element).
STEP_HINTS = (
    (re.compile(r"^(assert|check|verify|expect)_?(url|path|location|address)"), "to check the address use expect_url: /part"),
    (re.compile(r"(url|navigation|navigate|location|address|path)"),
     "to wait for an address use wait_until: {url: /part}; to check it, expect_url: /part"),
    (re.compile(r"^wait_?(for_?)?(text|message|reply)"), "to wait for a text use wait_until: {text: ...}"),
    (re.compile(r"^wait_?(for_?)?(no_?text|text_?gone|hidden|gone|disappear)"),
     "to wait for a text to go use wait_until: {no_text: ...}; for an element, expect_hidden: TARGET"),
    (re.compile(r"^wait_?for_?(selector|element|locator|visible)"), "to wait for an element use wait_for: TARGET"),
    (re.compile(r"^(wait_?for_?)?(network_?idle|load_?state|idle)"), "to wait until the page is quiet use wait_until: {settled: true}"),
)


def step_hint(action: str) -> str:
    """' (use wait_until: {url: ...})' for a step name LeanQA has under another form, else ''."""
    name = action.strip().lower()
    for pattern, use in STEP_HINTS:
        if pattern.search(name):
            return f" ({use}; see get_scenario_format)"
    return ""


class ScenarioError(ValueError):
    """Raised when a scenario document is not valid."""


class Target(BaseModel):
    """How to find an element. Semantic keys are preferred over css/xpath."""

    testid: str | None = None
    role: str | None = None
    name: str | None = None
    label: str | None = None
    placeholder: str | None = None
    text: str | None = None
    alt: str | None = None
    title: str | None = None
    css: str | None = None
    xpath: str | None = None
    exact: bool = False
    nth: int | None = None
    frame: str | None = None  # part of an iframe's address or name: look only in that frame
    last: int | None = None  # only in a text check's within: the last N matches (the newest messages)

    @model_validator(mode="before")
    @classmethod
    def _known_keys(cls, raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        raw = dict(raw)
        if "selector" in raw:  # the usual name for it elsewhere
            if raw.get("css"):
                raise ValueError("target has both selector and css; they are the same key, keep one")
            raw["css"] = raw.pop("selector")
        unknown = [key for key in raw if key not in TARGET_KEYS + TARGET_OPTIONS]
        if unknown:
            url_hint = ("; to check the address use expect_url: /part, to wait for it wait_until: {url: /part}"
                        if "url" in unknown else "")
            raise ValueError(f"target key {unknown[0]!r} is not known{did_you_mean(unknown[0], TARGET_KEYS + TARGET_OPTIONS + ('selector',))}; "
                             f"a target takes one of: {', '.join(TARGET_KEYS)} (selector = css), "
                             f"plus {', '.join(TARGET_OPTIONS)}{url_hint}")
        return raw

    @model_validator(mode="after")
    def _has_selector(self) -> Target:
        if not any(getattr(self, key) for key in TARGET_KEYS):
            raise ValueError("target needs one of: " + ", ".join(TARGET_KEYS))
        if self.last is not None and self.last < 1:
            raise ValueError(f"last is how many of the last matches count (1 or more), got {self.last}")
        return self

    @classmethod
    def parse(cls, raw: Any) -> Target:
        if isinstance(raw, Target):
            return raw
        if isinstance(raw, str):
            raw = raw.strip()
            if raw.startswith(("//", "xpath=")):
                return cls(xpath=raw.removeprefix("xpath="))
            if raw.startswith("css="):
                return cls(css=raw[4:])
            if raw.startswith("text="):
                return cls(text=raw[5:])
            if _looks_like_css(raw):
                return cls(css=raw)
            return cls(text=raw)
        if isinstance(raw, dict):
            return cls(**raw)
        raise ValueError(f"cannot understand target: {raw!r}")

    def describe(self) -> str:
        parts = [f"{key}={getattr(self, key)!r}" for key in TARGET_KEYS if getattr(self, key)]
        if self.frame:
            parts.append(f"frame={self.frame!r}")
        if self.last:
            parts.append(f"last={self.last}")
        return ", ".join(parts)

    def words(self) -> str:
        """Human text used for fuzzy matching when the element cannot be found."""
        return " ".join(
            str(v) for v in (self.name, self.label, self.text, self.placeholder, self.alt, self.title, self.testid) if v
        )

    def key(self) -> str:
        return self.model_dump_json(exclude_none=True, exclude_defaults=True)


def _looks_like_css(value: str) -> bool:
    if " " in value and not any(ch in value for ch in "#.[>"):
        return False
    return value.startswith(("#", ".", "[")) or any(tok in value for tok in ("[", ">", "::", ":nth"))


class Step(BaseModel):
    action: str
    target: Target | None = None
    value: Any = None
    note: str | None = None
    stable_ms: int | None = None  # expect_no_text / expect_hidden: the state must hold this long (wait_until: value)

    @classmethod
    def parse(cls, raw: Any) -> Step:
        if isinstance(raw, str):
            raw = {raw: None}
        if not isinstance(raw, dict) or not raw:
            raise ValueError(f"step must be a mapping, got {raw!r}")
        raw = dict(raw)
        note = raw.pop("note", None)
        if "action" in raw:  # long form: {action: click, target: ..., value: ...}
            action = raw.pop("action")
            body: Any = raw
        elif len(raw) == 1:
            action, body = next(iter(raw.items()))
        else:
            raise ValueError(f"step has more than one action: {list(raw)}")
        stable = None
        if action in ("expect_no_text", "expect_hidden") and isinstance(body, dict) and "stable_ms" in body:
            body = dict(body)
            stable = _millis(action, body.pop("stable_ms"), MAX_STABLE_MS, "stable_ms ")
            if action == "expect_no_text" and set(body) == {"text"}:
                body = body["text"]
        if action not in ACTIONS:
            hint = step_hint(str(action)) or did_you_mean(action, ACTIONS) \
                or did_you_mean(str(action).replace("assert", "expect"), ACTIONS)
            if not hint and str(action).startswith("assert"):
                hint = " (the checks are the expect_* steps and wait_for; see get_scenario_format)"
            raise ValueError(f"unknown action {action!r}{hint}")
        takes_target, takes_value = ACTIONS[action]

        target = value = None
        if takes_target and takes_value:
            if not isinstance(body, dict) or "target" not in body:
                loose = [k for k in body if k in TARGET_KEYS] if isinstance(body, dict) else []
                hint = (f"; move {loose[0]} into target: {{target: {{{loose[0]}: {body[loose[0]]}}}, value: ...}}"
                        if loose else "")
                raise ValueError(f"{action} needs {{target: ..., value: ...}}{hint}")
            _only_keys(action, body, ("target", "value"), hints={"count": "value", "expected": "value"})
            target, value = Target.parse(body["target"]), body.get("value")
            if action == "expect_count":  # a missing or non-numeric count used to fail only at run time (int(None))
                value = _count_value(value)
        elif takes_target:
            if action == "wait_for" and isinstance(body, dict) and "url" in body:
                # wait_for: {url: /part} waits for the address, the same as wait_until: {url: /part}
                extra = set(body) - {"url", "timeout_ms"}
                if extra:
                    raise ValueError(f"wait_for with url takes only url and timeout_ms, not {', '.join(sorted(extra))}")
                return cls(action="wait_until", value=_check_value("wait_until", dict(body)),
                           note=note or "wait_for: {url} is waited for as wait_until: {url}")
            if isinstance(body, dict) and "target" in body:
                body = body["target"]
            target = Target.parse(body)
        else:
            if isinstance(body, dict) and set(body) == {"value"}:
                body = body["value"]
            if action in SCOPED_TEXT and isinstance(body, dict) and ("within" in body or "last" in body):
                target, body = _text_scope(action, body)
            value = _check_value(action, body)
        if target is not None and target.last is not None and action not in SCOPED_TEXT:
            raise ValueError(f"{action}: last is only for the within of expect_text and expect_no_text; to pick one "
                             "of several matches use nth (0 is the first)")
        return cls(action=action, target=target, value=value, note=note, stable_ms=stable or None)

    def to_raw(self) -> dict[str, Any]:
        takes_target, takes_value = ACTIONS[self.action]
        target = self.target.model_dump(exclude_none=True, exclude_defaults=True) if self.target else None
        if takes_target and takes_value:
            body: Any = {"target": target, "value": self.value}
        elif takes_target:
            body = target
        elif target is not None:  # a scoped text check
            body = {"text": self.value, "within": target}
        else:
            body = self.value
        if self.stable_ms:
            if self.action == "expect_hidden":
                body = {"target": body, "stable_ms": self.stable_ms}
            else:
                body = {**(body if isinstance(body, dict) else {"text": body}), "stable_ms": self.stable_ms}
        raw = {self.action: body}
        if self.note:
            raw["note"] = self.note
        return raw

    def label(self) -> str:
        if self.target is not None and self.action in SCOPED_TEXT:
            return f"{self.action} {_short(self.value)} within {self.target.describe()}"
        if self.target is not None:
            text = f"{self.action} {self.target.describe()}"
            if self.value is not None:
                secret = (self.action == "fill" and SECRET_FIELD.search(self.target.describe())
                          and "${" not in str(self.value))  # ${NAME} is a name, not the value: shown as is
                text += f" → {'••••' if secret else _short(self.value)}"
            return text
        if self.action == "command" and isinstance(self.value, dict) and set(self.value) == {"run"}:
            return f"command {_short(self.value['run'])}"
        return self.action if self.value in (None, {}, []) else f"{self.action} {_short(self.value)}"


STATUS_LIST = "an HTTP status (403) or a list of them ([401, 403])"
REQUEST_KEYS = {"method", "path", "url", "json", "form", "headers", "as", "expect_status", "expect_json", "save",
                "nonce", "retry_until"}
EXPECT_REQUEST_KEYS = {"path", "url", "status", "method"}
PAY_KEYS = {"card", "expiry", "cvc", "name", "postal", "email", "expect", "frame"}


def statuses(value: Any) -> list[int]:
    """``403`` or ``[401, 403]`` (or "403") as a list of ints; raises ValueError otherwise."""
    items = value if isinstance(value, list) else [value]
    out = []
    for item in items:
        try:
            code = int(item)
        except (TypeError, ValueError):
            raise ValueError(f"expect_status needs {STATUS_LIST}, got {value!r}") from None
        if not 100 <= code <= 599:
            raise ValueError(f"expect_status needs {STATUS_LIST}, got {value!r}")
        out.append(code)
    if not out:
        raise ValueError(f"expect_status needs {STATUS_LIST}")
    return out


def has_template(text: str) -> bool:
    """An address still holding a placeholder: ``${base}``, ``{{ url }}`` or their escaped form."""
    lowered = text.lower()
    return "${" in text and not re.fullmatch(r".*\$\{[A-Za-z_][A-Za-z0-9_]*\}.*", text) or "{{" in text \
        or "%7b" in lowered


TEXT_CHECKS = {
    "expect_text": 'expect_text: "words" (or {text: "words", within: TARGET, last: N}): the visible text contains '
                   'them, case-insensitive',
    "expect_no_text": 'expect_no_text: "words" (or {text: "words", within: TARGET, last: N}): the visible text '
                      'does not contain them',
    "expect_title": 'expect_title: "words" or "re:REGEX" (or {text: ...})',
    "expect_url": 'expect_url: /part or "re:REGEX" (or {url: ...})',
}


def _millis(action: str, value: Any, limit: int, what: str = "") -> int:
    """A duration in milliseconds, 0..limit; refused (not clamped) above it."""
    if isinstance(value, bool):
        raise ValueError(f"{action} {what}needs milliseconds (a number), got {value!r}")
    try:
        number = int(float(str(value).strip().removesuffix("ms")))
    except (TypeError, ValueError):
        raise ValueError(f"{action} {what}needs milliseconds (a number), got {value!r}") from None
    if not 0 <= number <= limit:
        raise ValueError(f"{action} {what}is {number} ms; it takes 0 to {limit} ms ({limit // 1000} s)"
                         + (". For something that becomes true later use wait_until: {text: ..., timeout_ms: ...}"
                            if action == "wait" else ""))
    return number


def _text_scope(action: str, body: dict[str, Any]) -> tuple[Target, Any]:
    """{text, within: TARGET, last: N} of expect_text / expect_no_text: only those elements' text is checked."""
    body = dict(body)
    unknown = set(body) - {"text", "within", "last"}
    if unknown:
        raise ValueError(f"{action} does not know {', '.join(sorted(unknown))}; it takes text, within (a target) "
                         "and last (how many of the last matches, e.g. 1 for the newest message)")
    if body.get("within") in (None, ""):
        raise ValueError(f"{action}: last needs within, the elements it counts from (e.g. within: {{css: .message}})")
    within = body.pop("within")
    target = Target.parse(within)
    if "last" in body:
        last = body.pop("last")
        if isinstance(last, bool) or not str(last).strip().isdigit() or int(last) < 1:
            raise ValueError(f"{action}: last is how many of the last matches count (1 or more), got {last!r}")
        target = target.model_copy(update={"last": int(last)})
    if target.last is not None and target.nth is not None:
        raise ValueError(f"{action}: within takes nth or last, not both")
    return target, body.get("text")


# The network presets of the throttle step. They follow the values the browsers' developer tools use for the same
# names (latency in ms, speeds in kbit/s; "offline" has none). Kept in one place: the throttle step, the slow_network
# check and the docs read this dict, so a preset is never described with numbers other than the ones applied.
NETWORK_PRESETS: dict[str, dict[str, Any]] = {
    "slow-3g": {"latency_ms": 400, "down_kbps": 400, "up_kbps": 400},
    "fast-3g": {"latency_ms": 150, "down_kbps": 1600, "up_kbps": 750},
    "slow-4g": {"latency_ms": 60, "down_kbps": 4000, "up_kbps": 3000},
    "offline": {"offline": True},
    "none": {},
}
BYTES_PER_KBIT = 128  # one kbit/s in bytes per second, counted the way the browsers' developer tools count it
CPU_SLOWDOWN_RANGE = (1, 20)  # throttle cpu: how many times slower than this machine (CDP setCPUThrottlingRate)
THROTTLE_KEYS = ("network", "cpu", "latency_ms", "down_kbps", "up_kbps")
CUSTOM_NETWORK_KEYS = ("latency_ms", "down_kbps", "up_kbps")
MAX_MEMORY_ROUNDS = 10
MEMORY_MODES = ("navigate", "spa")


def _number(action: str, key: str, value: Any, *, minimum: float, strict: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{action} {key} needs a number, got {value!r}")
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{action} {key} needs a number, got {value!r}") from None
    if number < minimum or (strict and number == minimum):
        raise ValueError(f"{action} {key} must be {'above' if strict else 'at least'} {minimum:g}, got {number:g}")
    return number


def resolve_throttle(value: Any) -> dict[str, Any]:
    """What a throttle step asks for, as numbers: ``{network, offline, latency_ms, down_kbps, up_kbps, cpu}``.
    ``network`` names the preset ("custom" for given numbers, "none" for an unthrottled network); ``down_kbps`` and
    ``up_kbps`` are None for unlimited; ``cpu`` is the slowdown factor (1 = none). Raises ValueError, saying what
    is wrong and what is accepted."""
    presets = ", ".join(NETWORK_PRESETS)
    if isinstance(value, str):
        value = {"network": value}
    if not isinstance(value, dict) or not value:
        raise ValueError(f"throttle needs a preset ({presets}) or {{network: PRESET, cpu: 1-{CPU_SLOWDOWN_RANGE[1]}}} "
                         "or {latency_ms, down_kbps, up_kbps, cpu}")
    unknown = [k for k in value if k not in THROTTLE_KEYS]
    if unknown:
        raise ValueError(f"throttle does not know {', '.join(map(str, unknown))}{did_you_mean(unknown[0], THROTTLE_KEYS)}; "
                         f"it takes {', '.join(THROTTLE_KEYS)}")
    custom = [k for k in CUSTOM_NETWORK_KEYS if value.get(k) is not None]
    if value.get("network") is not None and custom:
        raise ValueError(f"throttle takes a network preset or custom numbers ({', '.join(CUSTOM_NETWORK_KEYS)}), "
                         "not both")
    network = {"offline": False, "latency_ms": 0.0, "down_kbps": None, "up_kbps": None}
    label = "none"
    if value.get("network") is not None:
        label = str(value["network"]).strip().lower().replace("_", "-").replace(" ", "-")
        if label not in NETWORK_PRESETS:
            raise ValueError(f"throttle network {str(value['network'])!r} is not a preset"
                             f"{did_you_mean(label, NETWORK_PRESETS)}; the presets are {presets}")
        network.update(NETWORK_PRESETS[label])
    elif custom:
        label = "custom"
        network["latency_ms"] = _number("throttle", "latency_ms", value.get("latency_ms", 0), minimum=0)
        for key in ("down_kbps", "up_kbps"):
            if value.get(key) is not None:
                network[key] = _number("throttle", key, value[key], minimum=0, strict=True)
    cpu = 1.0
    if value.get("cpu") is not None:
        low, high = CPU_SLOWDOWN_RANGE
        cpu = _number("throttle", "cpu", value["cpu"], minimum=low)
        if cpu > high:
            raise ValueError(f"throttle cpu is a slowdown factor from {low} to {high} (6 = six times slower than "
                             f"this machine), got {cpu:g}")
    return {"network": label, **network, "cpu": cpu}


def _throttle_value(value: Any) -> Any:
    """The throttle value as it is stored (and written back by to_yaml): checked, otherwise as given."""
    resolve_throttle(value)
    return value.strip().lower() if isinstance(value, str) else dict(value)


def _paths_value(action: str, value: Any) -> list[str]:
    """offline / unused_code: no value (the page the scenario is on), a path, or a list of paths."""
    if isinstance(value, dict):
        unknown = set(value) - {"paths", "path"}
        if unknown:
            raise ValueError(f"{action} takes a list of paths: {action}: [/pricing, /about] (or none: the open page)")
        value = value.get("paths", value.get("path"))
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(p, str) and p.strip().startswith(("/", "http")) for p in value):
        raise ValueError(f"{action} takes a list of paths: {action}: [/pricing, /about] (or none: the open page)")
    return [p.strip() for p in value[:20]]


def _memory_value(value: Any) -> dict[str, Any]:
    """memory: {path, rounds, mode}: all optional."""
    if isinstance(value, str):
        value = {"path": value}
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("memory takes {path: /list, rounds: 5, mode: navigate|spa}, or nothing")
    unknown = set(value) - {"path", "rounds", "mode"}
    if unknown:
        raise ValueError(f"memory does not know {', '.join(sorted(map(str, unknown)))}; it takes path, rounds and mode")
    out: dict[str, Any] = {}
    if value.get("path") not in (None, ""):
        out["path"] = str(value["path"]).strip()
    if value.get("rounds") is not None:
        rounds = _number("memory", "rounds", value["rounds"], minimum=1)
        if rounds != int(rounds) or rounds > MAX_MEMORY_ROUNDS:
            raise ValueError(f"memory rounds is a whole number from 1 to {MAX_MEMORY_ROUNDS}, got {value['rounds']!r}")
        out["rounds"] = int(rounds)
    if value.get("mode") is not None:
        mode = str(value["mode"]).strip().lower()
        if mode not in MEMORY_MODES:
            raise ValueError(f"memory mode is navigate (leave the page and come back) or spa (click an in-page link "
                             f"that redraws the view), got {value['mode']!r}")
        out["mode"] = mode
    return out


COOKIE_KEYS = ("name", "value", "contains", "domain", "secure", "http_only", "same_site", "absent")
COOKIE_SAME_SITE = {"strict": "Strict", "lax": "Lax", "none": "None"}
STORAGE_KEYS = ("key", "value", "contains", "kind", "absent")
STORAGE_KINDS = ("local", "session")
DOWNLOAD_KEYS = ("click", "name", "min_bytes", "max_bytes", "type")
MAILBOX_KEYS = ("url", "to", "subject", "pick", "pattern", "save_as", "timeout_ms")
MAILBOX_PICKS = ("code", "link")
IMAGE_TEXT_KEYS = ("text", "target", "contains", "absent", "min_score")
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _only_keys(action: str, value: dict[str, Any], known: tuple[str, ...], hints: dict[str, str] | None = None) -> None:
    """Refuse keys a step does not take; ``hints`` maps a likely wrong key to the right one."""
    unknown = [k for k in value if k not in known]
    if unknown:
        first = str(unknown[0])
        hint = (f" (use {hints[first]}, not {first})" if hints and first in hints
                else did_you_mean(first, known))
        raise ValueError(f"{action} does not know {', '.join(map(str, unknown))}{hint}; it takes {', '.join(known)}")


def _count_value(value: Any) -> int:
    """expect_count's value: how many elements match, a whole number of 0 or more (or a ``${name}`` reference)."""
    if value is None:
        raise ValueError("expect_count needs a value: the number of matching elements, "
                         "{target: ..., value: 3} (not count)")
    if isinstance(value, str) and "${" in value:
        return value  # type: ignore[return-value]  # a saved value (${name}): filled in and checked when the step runs
    number = _number("expect_count", "value", value, minimum=0)
    if not math.isfinite(number) or number != int(number):
        raise ValueError(f"expect_count value needs a whole number, got {value!r}")
    return int(number)


def _text_param(action: str, key: str, value: Any) -> str:
    """A text a check compares with: a string, or a number or true/false written without quotes."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str | int | float) and str(value) != "":
        return str(value)
    raise ValueError(f"{action} {key} needs a text, got {value!r}")


def _flag_param(action: str, key: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{action} {key} is true or false, got {value!r}")
    return value


def _cookie_value(value: Any) -> dict[str, Any]:
    """expect_cookie: a name, or {name, value?, contains?, domain?, secure?, http_only?, same_site?, absent?}."""
    if isinstance(value, str):
        value = {"name": value}
    if not isinstance(value, dict) or not str(value.get("name") or "").strip():
        raise ValueError("expect_cookie needs the cookie's name: expect_cookie: {name: session, secure: true, "
                         "http_only: true, same_site: Lax} (or absent: true for one that must not be set)")
    _only_keys("expect_cookie", value, COOKIE_KEYS)
    out: dict[str, Any] = {"name": str(value["name"]).strip()}
    for key in ("value", "contains", "domain"):
        if value.get(key) is not None:
            out[key] = _text_param("expect_cookie", key, value[key])
    for key in ("secure", "http_only"):
        if value.get(key) is not None:
            out[key] = _flag_param("expect_cookie", key, value[key])
    if value.get("same_site") is not None:
        site = COOKIE_SAME_SITE.get(str(value["same_site"]).strip().lower())
        if site is None:
            raise ValueError(f"expect_cookie same_site is Strict, Lax or None, got {value['same_site']!r}")
        out["same_site"] = site
    if value.get("absent") is not None:
        if _flag_param("expect_cookie", "absent", value["absent"]):
            extra = [k for k in out if k not in ("name", "domain")]
            if extra:
                raise ValueError(f"expect_cookie absent: true says the cookie is not set, so it cannot also name "
                                 f"{', '.join(extra)}")
            out["absent"] = True
    return out


def _storage_value(value: Any) -> dict[str, Any]:
    """expect_storage: a key, or {key, value?, contains?, kind: local|session, absent?}."""
    if isinstance(value, str):
        value = {"key": value}
    if not isinstance(value, dict) or not str(value.get("key") or "").strip():
        raise ValueError("expect_storage needs the storage key: expect_storage: {key: theme, value: dark} "
                         "(kind: local or session; absent: true for a key that must not be there)")
    _only_keys("expect_storage", value, STORAGE_KEYS)
    kind = str(value.get("kind") or "local").strip().lower()
    if kind not in STORAGE_KINDS:
        raise ValueError(f"expect_storage kind is local (localStorage) or session (sessionStorage), "
                         f"got {value['kind']!r}")
    out: dict[str, Any] = {"key": str(value["key"]).strip(), "kind": kind}
    if "value" in value:
        if value["value"] is None:
            raise ValueError("expect_storage value needs something to compare with (a text, number, true/false, "
                             "or a JSON object or list); for a key that is not there write absent: true")
        out["value"] = value["value"]
    if value.get("contains") is not None:
        out["contains"] = _text_param("expect_storage", "contains", value["contains"])
    if value.get("absent") is not None and _flag_param("expect_storage", "absent", value["absent"]):
        if "value" in out or "contains" in out:
            raise ValueError("expect_storage absent: true says the key is not there, so it cannot also name a "
                             "value or contains")
        out["absent"] = True
    return out


def _console_errors_value(value: Any) -> dict[str, Any]:
    """expect_no_console_errors: true, or {ignore: [text, ...]} (messages holding one of them do not count)."""
    if value is None or value is True:
        return {}
    if not isinstance(value, dict):
        raise ValueError("expect_no_console_errors takes true or {ignore: [\"ResizeObserver loop\"]}")
    _only_keys("expect_no_console_errors", value, ("ignore",))
    ignore = value.get("ignore") or []
    if isinstance(ignore, str):
        ignore = [ignore]
    if not isinstance(ignore, list) or not all(isinstance(i, str) and i.strip() for i in ignore):
        raise ValueError("expect_no_console_errors ignore is a list of texts: messages holding one of them are left "
                         "out, e.g. ignore: [\"favicon\", \"ResizeObserver loop\"]")
    return {"ignore": [i.strip() for i in ignore[:20]]} if ignore else {}


def _download_value(value: Any) -> dict[str, Any]:
    """expect_download: {click: TARGET, name?: glob, min_bytes?, max_bytes?, type?: extension or content type}."""
    if not isinstance(value, dict) or value.get("click") in (None, "", {}):
        raise ValueError("expect_download needs the control that starts the download: expect_download: "
                         "{click: {text: Export CSV}, name: \"report-*.csv\", min_bytes: 1, type: text/csv}")
    _only_keys("expect_download", value, DOWNLOAD_KEYS)
    out: dict[str, Any] = {"click": Target.parse(value["click"]).model_dump(exclude_none=True, exclude_defaults=True)}
    if value.get("name") is not None:
        out["name"] = _text_param("expect_download", "name", value["name"])
    for key in ("min_bytes", "max_bytes"):
        if value.get(key) is not None:
            number = _number("expect_download", key, value[key], minimum=0)
            if number != int(number):
                raise ValueError(f"expect_download {key} is a whole number of bytes, got {value[key]!r}")
            out[key] = int(number)
    if "min_bytes" in out and "max_bytes" in out and out["min_bytes"] > out["max_bytes"]:
        raise ValueError(f"expect_download min_bytes ({out['min_bytes']}) is above max_bytes ({out['max_bytes']})")
    if value.get("type") is not None:
        out["type"] = _text_param("expect_download", "type", value["type"]).strip().lower()
    return out


def _mailbox_value(value: Any) -> dict[str, Any]:
    """mailbox: {url?, to?, subject?, pick: code|link, pattern?, save_as, timeout_ms?}."""
    if not isinstance(value, dict):
        raise ValueError("mailbox needs {pick: code, save_as: otp, to?, subject?, pattern?, url?, timeout_ms?}: "
                         "it reads a one-time code or a link from a local test mailbox (Mailpit or MailHog) and "
                         "saves it as ${otp} for the steps after it")
    _only_keys("mailbox", value, MAILBOX_KEYS)
    pick = str(value.get("pick") or "").strip().lower()
    if pick not in MAILBOX_PICKS:
        raise ValueError(f"mailbox pick is code (a one-time code) or link (the first link), got {value.get('pick')!r}")
    name = str(value.get("save_as") or "").strip()
    if not VARIABLE_NAME.fullmatch(name):
        raise ValueError("mailbox save_as is a name for what it finds, e.g. save_as: otp (then ${otp} in later steps)")
    out: dict[str, Any] = {"pick": pick, "save_as": name}
    for key in ("url", "to", "subject", "pattern"):
        if value.get(key) is not None:
            out[key] = _text_param("mailbox", key, value[key]).strip()
    if "url" in out and not out["url"].startswith(("http://", "https://")) and "${" not in out["url"]:
        raise ValueError(f"mailbox url is the test mailbox's address, e.g. http://127.0.0.1:8025, got {out['url']!r}")
    if "pattern" in out and "${" not in out["pattern"]:
        try:
            re.compile(out["pattern"])
        except re.error as exc:
            raise ValueError(f"mailbox pattern is not a regular expression ({exc}): {out['pattern']!r}") from None
    if value.get("timeout_ms") is not None:
        out["timeout_ms"] = _millis("mailbox", value["timeout_ms"], MAX_WAIT_UNTIL_MS, "timeout_ms ")
    return out


def _image_text_value(value: Any) -> dict[str, Any]:
    """expect_image_text: "words", or {text, target?, contains?, absent?, min_score?}."""
    if isinstance(value, str | int | float) and not isinstance(value, bool):
        value = {"text": value}
    if not isinstance(value, dict) or value.get("text") in (None, ""):
        raise ValueError("expect_image_text needs the words that are drawn in the picture: expect_image_text: "
                         "\"Sale 40%\" (or {text: \"Sale 40%\", target: {css: .banner}, absent: true}); LeanQA "
                         "takes a screenshot of the target (default: the visible page) and reads its text")
    _only_keys("expect_image_text", value, IMAGE_TEXT_KEYS)
    out: dict[str, Any] = {"text": _text_param("expect_image_text", "text", value["text"])}
    if value.get("target") not in (None, "", {}):
        out["target"] = Target.parse(value["target"]).model_dump(exclude_none=True, exclude_defaults=True)
    for key in ("contains", "absent"):
        if value.get(key) is not None:
            out[key] = _flag_param("expect_image_text", key, value[key])
    if out.get("absent") and out.get("contains") is False:
        raise ValueError("expect_image_text: absent: true says the words are not read, so it cannot also say "
                         "contains: false")
    if value.get("min_score") is not None:
        score = _number("expect_image_text", "min_score", value["min_score"], minimum=0)
        if score > 1:
            raise ValueError(f"expect_image_text min_score is how sure the reader must be, 0 to 1 (default 0.5), "
                             f"got {score:g}")
        out["min_score"] = score
    return out


def _check_value(action: str, value: Any) -> Any:
    if action == "expect_image_text":
        return _image_text_value(value)
    if action == "expect_cookie":
        return _cookie_value(value)
    if action == "expect_storage":
        return _storage_value(value)
    if action == "expect_no_console_errors":
        return _console_errors_value(value)
    if action == "expect_download":
        return _download_value(value)
    if action == "mailbox":
        return _mailbox_value(value)
    if action == "throttle":
        return _throttle_value(value)
    if action in ("offline", "unused_code"):
        return _paths_value(action, value)
    if action == "memory":
        return _memory_value(value)
    if action == "wait":
        if value is None or isinstance(value, str) and "${" in value:
            return value  # no value: the default pause; ${name}: checked when it is filled in
        return _millis("wait", value, MAX_WAIT_MS)
    if action == "wait_until":
        if isinstance(value, str):
            value = {"text": value}
        if not isinstance(value, dict):
            raise ValueError("wait_until takes {text: ..., timeout_ms: ...} (or no_text, url, target, settled)")
        unknown = set(value) - {*WAIT_UNTIL_KEYS, "timeout_ms", "every_ms", "stable_ms"}
        if unknown:
            raise ValueError(f"wait_until does not know {', '.join(sorted(unknown))}; it takes one of "
                             f"{', '.join(WAIT_UNTIL_KEYS)}, plus timeout_ms and stable_ms")
        named = [k for k in WAIT_UNTIL_KEYS if value.get(k) not in (None, "")]
        if len(named) != 1:
            raise ValueError("wait_until needs exactly one of text, no_text, url, target, settled")
        value = dict(value)
        if named[0] == "target":
            value["target"] = Target.parse(value["target"]).model_dump(exclude_none=True, exclude_defaults=True)
        elif named[0] == "settled":
            if value["settled"] is not True:
                raise ValueError("wait_until settled takes true: {settled: true} waits until the app's router stops "
                                 "changing the address and the page is quiet")
        else:
            value[named[0]] = str(value[named[0]])
        if "timeout_ms" in value:
            value["timeout_ms"] = _millis("wait_until", value["timeout_ms"], MAX_WAIT_UNTIL_MS, "timeout_ms ")
        if "stable_ms" in value:
            value["stable_ms"] = _millis("wait_until", value["stable_ms"], MAX_STABLE_MS, "stable_ms ")
        return value
    if action == "expect_no_failures":
        # expect_no_failures: [/public/v1, /api/shop/*/live] or {paths: [...], since: scenario|step}
        paths = value.get("paths") if isinstance(value, dict) else value
        if isinstance(paths, str):
            paths = [paths]
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            raise ValueError("expect_no_failures needs the addresses to watch: expect_no_failures: [/public/v1, "
                             "/api/shop/*/live] (a path is also a prefix; * matches one part)")
        since = value.get("since", "scenario") if isinstance(value, dict) else "scenario"
        if since not in ("scenario", "step"):
            raise ValueError("expect_no_failures since takes scenario (default) or step")
        return {"paths": [p.strip() for p in paths[:20]], "since": since}
    if action == "reload_keeps":
        # reload_keeps: [TARGET, ...] or {targets: [TARGET, ...], timeout_ms: N}
        if isinstance(value, dict) and "targets" in value:
            unknown = set(value) - {"targets", "timeout_ms"}
            if unknown:
                raise ValueError(f"reload_keeps takes targets and timeout_ms, not {', '.join(sorted(unknown))}")
            targets, timeout = value["targets"], value.get("timeout_ms")
        else:
            targets, timeout = value, None
        if isinstance(targets, (str, dict)):
            targets = [targets]
        if not isinstance(targets, list) or not targets:
            raise ValueError("reload_keeps needs the regions to compare: reload_keeps: [{css: '#summary'}, "
                             "{testid: allergies}] (the page is reloaded and each must show what it showed before)")
        out: dict[str, Any] = {"targets": [Target.parse(t).model_dump(exclude_none=True, exclude_defaults=True)
                                           for t in targets[:10]]}
        if timeout is not None:
            out["timeout_ms"] = _millis("reload_keeps", timeout, MAX_WAIT_UNTIL_MS, "timeout_ms ")
        return out
    if action == "command":
        if isinstance(value, str):
            value = {"run": value}
        if not isinstance(value, dict) or not str(value.get("run") or "").strip():
            raise ValueError('command needs the shell command: command: "wp option get blogname" or '
                             "{run: ..., expect_exit: 0, timeout_ms: 60000, save: name}")
        unknown = set(value) - COMMAND_KEYS
        if unknown:
            raise ValueError(f"command does not know {', '.join(sorted(unknown))}; it takes "
                             + ", ".join(sorted(COMMAND_KEYS)))
        value = dict(value)
        if "timeout_ms" in value:
            value["timeout_ms"] = _millis("command", value["timeout_ms"], MAX_COMMAND_MS, "timeout_ms ")
        if "expect_exit" in value:
            codes = value["expect_exit"] if isinstance(value["expect_exit"], list) else [value["expect_exit"]]
            try:
                value["expect_exit"] = [int(c) for c in codes]
            except (TypeError, ValueError):
                raise ValueError("command expect_exit is an exit code (0) or a list of them ([0, 1])") from None
        if "save" in value and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(value["save"])):
            raise ValueError("command save is a name for its output, e.g. save: blogname (then ${blogname})")
        return value
    if action in TEXT_CHECKS:
        if isinstance(value, dict) and len(value) == 1 and next(iter(value)) in ("text", "url", "title", "value"):
            value = next(iter(value.values()))
        if not isinstance(value, str | int | float) or isinstance(value, bool) or str(value).strip() == "":
            raise ValueError(f"{action} takes one text, got {value!r}. Use {TEXT_CHECKS[action]}")
        return str(value)
    if action == "goto" and isinstance(value, dict):
        unknown = set(value) - {"path", "url", "expect_status"}
        if unknown:
            raise ValueError(f"goto takes path (or url) and expect_status, not {', '.join(sorted(unknown))}")
        if not (value.get("path") or value.get("url")):
            raise ValueError("goto needs a path: goto: /page or goto: {path: /page, expect_status: 403}")
        if "expect_status" in value:
            statuses(value["expect_status"])
    elif action == "expect_status":
        statuses(value)
    elif action == "request":
        if isinstance(value, str):
            value = {"path": value}
        if not isinstance(value, dict) or not (value.get("path") or value.get("url")):
            raise ValueError("request needs {method, path, ...}: see get_scenario_format")
        unknown = set(value) - REQUEST_KEYS
        if unknown:
            raise ValueError(f"request does not know {', '.join(sorted(unknown))}; it takes "
                             + ", ".join(sorted(REQUEST_KEYS)))
        if str(value.get("as") or "session") not in ("session", "anonymous"):
            raise ValueError("request `as` is session (the scenario's cookies) or anonymous")
        if "expect_status" in value:
            statuses(value["expect_status"])
        if "save" in value and not (isinstance(value["save"], dict)
                                    and all(str(p).startswith("$") for p in value["save"].values())):
            raise ValueError('request save maps names to JSON paths: save: {id: "$.id"}')
        if "retry_until" in value:
            retry = value["retry_until"]
            if retry is True:
                retry = {}
            if not isinstance(retry, dict):
                raise ValueError("request retry_until takes {status: 200, json: {...}, timeout_ms: 90000, "
                                 "every_ms: 2000}")
            unknown = set(retry) - RETRY_KEYS
            if unknown:
                raise ValueError(f"request retry_until does not know {', '.join(sorted(unknown))}; it takes "
                                 + ", ".join(sorted(RETRY_KEYS)))
            retry = dict(retry)
            if "status" in retry:
                retry["status"] = statuses(retry["status"])
            retry["timeout_ms"] = _millis("request", retry.get("timeout_ms", 60_000), MAX_WAIT_UNTIL_MS,
                                          "retry_until timeout_ms ")
            retry["every_ms"] = max(200, _millis("request", retry.get("every_ms", 2000), 60_000,
                                                 "retry_until every_ms "))
            method = str(value.get("method") or ("POST" if value.get("json") is not None
                                                 or value.get("form") is not None else "GET")).upper()
            if method not in ("GET", "HEAD") and not retry.get("resend"):
                raise ValueError(f"request retry_until sends the {method} again on every try; add resend: true "
                                 "to retry_until if sending it more than once is safe")
            value = {**value, "retry_until": retry}
    elif action in ("expect_request", "expect_response"):
        if isinstance(value, str):
            value = {"path": value}
        if isinstance(value, dict) and "url" in value:
            if value.get("path") is not None:
                raise ValueError(f"{action} takes url or path (the same thing), not both")
            value = {**{k: v for k, v in value.items() if k != "url"}, "path": value["url"]}
        if not isinstance(value, dict) or not str(value.get("path") or "").strip():
            raise ValueError(f"{action} needs {{url, status, method?}}: e.g. {{url: /api/login, status: 422}}")
        unknown = set(value) - EXPECT_REQUEST_KEYS
        if unknown:
            raise ValueError(f"{action} does not know {', '.join(sorted(unknown))}; it takes url (or path), "
                             "status and method")
        value = {"path": str(value["path"]).strip(),
                 **({"status": statuses(value["status"])} if value.get("status") is not None else {}),
                 **({"method": str(value["method"]).upper()} if value.get("method") else {})}
    elif action == "stripe_test_pay":
        value = value or {}
        if not isinstance(value, dict):
            raise ValueError('stripe_test_pay takes {card: "4242424242424242", expect: success|declined}')
        unknown = set(value) - PAY_KEYS
        if unknown:
            raise ValueError(f"stripe_test_pay does not know {', '.join(sorted(unknown))}")
        if str(value.get("expect") or "success") not in ("success", "declined"):
            raise ValueError("stripe_test_pay expect is success or declined")
    return value


SECRET_FIELD = re.compile(r"pass(word|code|phrase)?|secret|token|otp|one.time|pin\b", re.I)


def _short(value: Any, limit: int = 70) -> str:
    text = value if isinstance(value, str) else yaml.safe_dump(value, default_flow_style=True).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Scenario(BaseModel):
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    viewport: str = "desktop"
    role: str = ""  # a role declared in the project file (signin.roles); "" = signed out, or the only account
    signed_in: bool = True  # False: starts signed out, and nothing signs in for it (it tests the sign-in itself)
    fresh: bool = False  # True: no storage or tab of earlier scenarios (a chat widget's saved conversation)
    steps: list[Step]
    setup: list[Step] = Field(default_factory=list)  # run first, like steps
    teardown: list[Step] = Field(default_factory=list)  # run last, also when a step failed
    variables: dict[str, Any] = Field(default_factory=dict)  # ${name} values from the start
    each: list[dict[str, Any]] = Field(default_factory=list)  # one run of the scenario per row (expand_rows)
    # this scenario's client address (network.client_address): an address, or false for none; unset: the pool's
    client_address: str | bool | None = None

    @property
    def run_steps(self) -> list[Step]:
        """The steps in the order they run, before the teardown: setup, then steps."""
        return [*self.setup, *self.steps]

    def step_label(self, number: int) -> str:
        """The label of the ``number``-th step of run_steps, setup steps marked as such."""
        step = self.run_steps[number - 1]
        return f"setup: {step.label()}" if number <= len(self.setup) else step.label()

    def expand_rows(self) -> list[Scenario]:
        """``each:`` as one scenario per row, named after the row's values, its values as ${name}; else itself."""
        if not self.each:
            return [self]
        copies = []
        for row in self.each:
            shown = ", ".join(f"{k}={_short(v, 30)}" for k, v in row.items())
            copies.append(self.model_copy(update={"name": f"{self.name} [{shown}]", "each": [],
                                                  "variables": {**self.variables, **row}}))
        return copies

    @classmethod
    def from_dict(cls, data: Any) -> Scenario:
        if not isinstance(data, dict):
            raise ScenarioError("scenario must be a YAML mapping")
        if not data.get("name"):
            raise ScenarioError("scenario needs a name")
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ScenarioError("scenario needs a non-empty list of steps")
        steps = []
        for index, raw in enumerate(raw_steps, 1):
            try:
                steps.append(Step.parse(raw))
            except (ValueError, ValidationError) as exc:
                raise ScenarioError(f"step {index}: {_first_line(exc)}") from exc
        viewport = str(data.get("viewport", "desktop"))
        if viewport not in VIEWPORTS:
            raise ScenarioError(f"viewport must be one of {', '.join(VIEWPORTS)}")
        tags = data.get("tags") or []
        # A misspelt key (setps, teardwon) would silently drop what it holds; other extra keys are left alone.
        typo = next((k for k in sorted(map(str, set(data) - SCENARIO_KEYS)) if did_you_mean(k, SCENARIO_KEYS)), "")
        if typo:
            raise ScenarioError(f"scenario key {typo!r} is not known{did_you_mean(typo, SCENARIO_KEYS)}; a scenario "
                                f"takes {', '.join(sorted(SCENARIO_KEYS - {'id', 'enabled', 'source', 'origin'}))}")
        variables = data.get("variables") or {}
        if not isinstance(variables, dict):
            raise ScenarioError("variables maps names to values: variables: {mode: dark}")
        each = data.get("each") or []
        if not isinstance(each, list) or not all(isinstance(r, dict) and r for r in each):
            raise ScenarioError("each is a list of rows, one run per row: each: [{mode: dark}, {mode: light}]")
        signed_in = data.get("signed_in", data.get("auto_signin", True))
        if not isinstance(signed_in, bool):
            raise ScenarioError("signed_in is true or false (false: the scenario starts signed out and signs in "
                                "itself, if it needs to)")
        fresh = data.get("fresh", False)
        if not isinstance(fresh, bool):
            raise ScenarioError("fresh is true or false (true: the scenario starts with no storage left by earlier "
                                "scenarios, in a new tab; a signed-in run stays signed in)")
        client_address = data.get("client_address")
        if client_address is not None and client_address is not False:
            import ipaddress

            try:
                client_address = str(ipaddress.ip_address(str(client_address).strip()))
            except ValueError:
                raise ScenarioError("client_address is an IP address (10.77.0.5), or false to send none") from None
        if not signed_in and str(data.get("role") or "").strip():
            raise ScenarioError("a scenario with a role is signed in as that role; signed_in: false cannot go with it")
        return cls(
            name=str(data["name"]),
            description=str(data.get("description") or ""),
            tags=[str(t) for t in tags] if isinstance(tags, list) else [str(tags)],
            viewport=viewport,
            role=str(data.get("role") or "").strip(),
            steps=steps,
            setup=_steps(data.get("setup"), "setup"),
            teardown=_steps(data.get("teardown"), "teardown"),
            variables={str(k): v for k, v in variables.items()},
            each=[{str(k): v for k, v in row.items()} for row in each],
            signed_in=signed_in,
            fresh=fresh,
            client_address=client_address,
        )

    @classmethod
    def from_yaml(cls, text: str) -> Scenario:
        return cls.from_dict(load_yaml(text))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name}
        if self.description:
            data["description"] = self.description
        if self.tags:
            data["tags"] = self.tags
        if self.viewport != "desktop":
            data["viewport"] = self.viewport
        if self.role:
            data["role"] = self.role
        if not self.signed_in:
            data["signed_in"] = False
        if self.fresh:
            data["fresh"] = True
        if self.client_address is not None:
            data["client_address"] = self.client_address
        if self.variables:
            data["variables"] = self.variables
        if self.each:
            data["each"] = self.each
        if self.setup:
            data["setup"] = [step.to_raw() for step in self.setup]
        data["steps"] = [step.to_raw() for step in self.steps]
        if self.teardown:
            data["teardown"] = [step.to_raw() for step in self.teardown]
        return data

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True, width=100)


SCENARIO_KEYS = {"name", "description", "tags", "viewport", "role", "signed_in", "auto_signin", "fresh", "steps", "setup",
                 "teardown", "variables", "each", "client_address", "id", "enabled", "source", "origin"}


def _steps(raw: Any, where: str) -> list[Step]:
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise ScenarioError(f"{where} is a list of steps, like steps")
    out = []
    for index, item in enumerate(raw, 1):
        try:
            out.append(Step.parse(item))
        except (ValueError, ValidationError) as exc:
            raise ScenarioError(f"{where} step {index}: {_first_line(exc)}") from exc
    return out


NAME_LINE = re.compile(r"^(\s*-?\s*name:\s*)([^'\"\n|>].*?:\s.*)$", re.M)


def load_yaml(text: str) -> Any:
    """``yaml.safe_load`` with errors that say where: line, column and the line itself. A ``name:`` whose value
    holds ": " (a common slip) is quoted and read again rather than refused."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        fixed = NAME_LINE.sub(lambda m: m.group(1) + _quote(m.group(2).rstrip()), text)
        if fixed != text:
            try:
                return yaml.safe_load(fixed)
            except yaml.YAMLError:
                pass
        raise ScenarioError(yaml_error(exc, text)) from exc


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def yaml_error(exc: yaml.YAMLError, text: str) -> str:
    """'invalid YAML at line 3, column 12: mapping values are not allowed here' plus the line and a caret."""
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    problem = getattr(exc, "problem", None) or _first_line(exc)
    context = str(getattr(exc, "context", None) or "")
    opened = getattr(exc, "context_mark", None)
    lines = text.splitlines()
    hint = ""
    # An unclosed { or [ is noticed only on a later line; the mistake is on the line that opened it.
    if opened is not None and context.startswith("while parsing a flow") and 0 <= opened.line < len(lines):
        mark = opened
        rest = lines[opened.line][opened.column:]
        shape = "[...]" if rest.startswith("[") else "{...}"
        comment = re.search(r"\s#", rest)
        if comment:
            mark = _Mark(opened.line, opened.column + comment.start() + 1)
            problem = f"{shape} is not closed on this line"
            hint = (" ('#' after a space starts a comment, so the rest of the line is ignored; quote the value "
                    'that holds the #, e.g. {text: "Refund due on #1042"})')
        else:
            problem = f"this {shape} is not closed ({problem})"
    if mark is None:
        return f"invalid YAML: {problem}"
    line = lines[mark.line] if 0 <= mark.line < len(lines) else ""
    if "mapping values are not allowed" in str(problem):
        hint = ' (a value that contains ": " must be quoted, e.g. name: "Tour: step 1")'
    return (f"invalid YAML at line {mark.line + 1}, column {mark.column + 1}: {problem}{hint}\n"
            f"  {line}\n  {' ' * mark.column}^")


class _Mark:
    def __init__(self, line: int, column: int) -> None:
        self.line, self.column = line, column


def _first_line(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(err["msg"] for err in exc.errors())
    return str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
