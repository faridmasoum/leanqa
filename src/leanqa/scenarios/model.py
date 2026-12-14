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

import re
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

VIEWPORTS: dict[str, dict[str, int]] = {
    "desktop": {"width": 1366, "height": 800},
    "tablet": {"width": 820, "height": 1180},
    "mobile": {"width": 390, "height": 844},
}

AUDITS = ("a11y", "perf", "layout", "images", "links", "seo", "security", "i18n", "visual")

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
    "back": (False, False),
    "forward": (False, False),
    "reload": (False, False),
    "viewport": (False, True),
    "screenshot": (False, True),
    "expect_text": (False, True),
    "expect_no_text": (False, True),
    "expect_url": (False, True),
    "expect_title": (False, True),
    "expect_visible": (True, False),
    "expect_hidden": (True, False),
    "expect_value": (True, True),
    "expect_count": (True, True),
    # smart, multi-page actions
    "crawl": (False, True),
    "audit": (False, True),
    "fuzz_forms": (False, True),
    "keyboard_nav": (False, True),
    "not_found": (False, True),
    "slow_network": (False, True),
    "nav_resilience": (False, True),
    "ask_vision": (False, True),
    # handed to the coding agent behind the run (see leanqa.mcp.protocol)
    "ask_agent": (False, True),
}

TARGET_KEYS = ("testid", "role", "name", "label", "placeholder", "text", "alt", "title", "css", "xpath")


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

    @model_validator(mode="after")
    def _has_selector(self) -> Target:
        if not any(getattr(self, key) for key in TARGET_KEYS):
            raise ValueError("target needs one of: " + ", ".join(TARGET_KEYS))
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
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}")
        takes_target, takes_value = ACTIONS[action]

        target = value = None
        if takes_target and takes_value:
            if not isinstance(body, dict) or "target" not in body:
                raise ValueError(f"{action} needs {{target: ..., value: ...}}")
            target, value = Target.parse(body["target"]), body.get("value")
        elif takes_target:
            if isinstance(body, dict) and "target" in body:
                body = body["target"]
            target = Target.parse(body)
        else:
            if isinstance(body, dict) and set(body) == {"value"}:
                body = body["value"]
            value = body
        return cls(action=action, target=target, value=value, note=note)

    def to_raw(self) -> dict[str, Any]:
        takes_target, takes_value = ACTIONS[self.action]
        target = self.target.model_dump(exclude_none=True, exclude_defaults=True) if self.target else None
        if takes_target and takes_value:
            body: Any = {"target": target, "value": self.value}
        elif takes_target:
            body = target
        else:
            body = self.value
        raw = {self.action: body}
        if self.note:
            raw["note"] = self.note
        return raw

    def label(self) -> str:
        if self.target is not None:
            text = f"{self.action} {self.target.describe()}"
            if self.value is not None:
                secret = (self.action == "fill" and SECRET_FIELD.search(self.target.describe())
                          and "${" not in str(self.value))  # ${NAME} is a name, not the value: shown as is
                text += f" → {'••••' if secret else _short(self.value)}"
            return text
        return self.action if self.value in (None, {}, []) else f"{self.action} {_short(self.value)}"


SECRET_FIELD = re.compile(r"pass(word|code|phrase)?|secret|token|otp|one.time|pin\b|رمز|کلمه عبور", re.I)


def _short(value: Any, limit: int = 70) -> str:
    text = value if isinstance(value, str) else yaml.safe_dump(value, default_flow_style=True).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Scenario(BaseModel):
    name: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    viewport: str = "desktop"
    role: str = ""  # a role declared in the project file (signin.roles); "" = signed out, or the only account
    steps: list[Step]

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
        return cls(
            name=str(data["name"]),
            description=str(data.get("description") or ""),
            tags=[str(t) for t in tags] if isinstance(tags, list) else [str(tags)],
            viewport=viewport,
            role=str(data.get("role") or "").strip(),
            steps=steps,
        )

    @classmethod
    def from_yaml(cls, text: str) -> Scenario:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ScenarioError(f"invalid YAML: {_first_line(exc)}") from exc
        return cls.from_dict(data)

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
        data["steps"] = [step.to_raw() for step in self.steps]
        return data

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True, width=100)


def _first_line(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(err["msg"] for err in exc.errors())
    return str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
