"""Secret values for a run (passwords, codes, tokens): looked up and filled in here.

Three sources, looked up in this order by name:

1. ``secrets`` given to ``run_project`` / ``test_website`` / ``leanqa run --secret``: held in memory for that run
   only, never in the run's stored options;
2. the project's ``signin.env_file`` (``NAME=value`` lines, relative to the project), read when the run starts;
3. the environment of the LeanQA server.

Scenarios name them as ``${NAME}`` (``fill: {target: ..., value: "${QA_ADMIN_PASSWORD}"}``) and the project file's
``*_env`` keys name them too. This module writes no file and no database row itself. Each value it hands out is
passed to the caller's ``on_use`` hook, so the caller can redact it; the text with ``${NAME}`` is what is saved.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
SECRET_NAME = re.compile(r"pass|secret|token|key|otp|code|pin|cred", re.I)
MIN_REDACT = 6  # values at least this long are redacted whatever their name (short ones only when named secret)


class MissingSecret(KeyError):
    """A ``${NAME}`` that no source provides."""

    def __str__(self) -> str:
        return (f"${{{self.args[0]}}} is not set: pass it in `secrets` to run_project / test_website, add it to the "
                "file named by signin.env_file in leanqa.yml, or set it in the LeanQA server's environment")


def read_env_file(path: Path) -> dict[str, str]:
    """``NAME=value`` lines; ``#`` comments, ``export`` and quotes allowed. A missing file is empty."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        name, _, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            values[name] = value
    return values


def env_file_path(project_path: str, env_file: str) -> Path | None:
    if not env_file:
        return None
    path = Path(env_file).expanduser()
    if not path.is_absolute():
        path = Path(project_path or ".").expanduser() / path
    return path


class Secrets:
    """The secret values one run may use. Lives on the RunContext; never serialised."""

    def __init__(self, given: dict[str, str] | None = None, file_values: dict[str, str] | None = None,
                 on_use: Any = None):
        self.given = {str(k): str(v) for k, v in (given or {}).items() if v is not None}
        self.file_values = dict(file_values or {})
        self.on_use = on_use  # called with each value handed out, so it is redacted from then on

    def get(self, name: str) -> str | None:
        for source in (self.given, self.file_values):
            if name in source:
                return self._used(name, source[name])
        value = os.environ.get(name)
        return self._used(name, value) if value else None

    def _used(self, name: str, value: str) -> str:
        if self.on_use is not None and value and (len(value) >= MIN_REDACT or SECRET_NAME.search(name)):
            self.on_use(value)
        return value

    def expand(self, value: Any) -> Any:
        """``value`` with every ``${NAME}`` filled in. Raises MissingSecret for a name no source has."""
        if not isinstance(value, str) or "${" not in value:
            return value

        def fill(match: re.Match[str]) -> str:
            found = self.get(match.group(1))
            if found is None:
                raise MissingSecret(match.group(1))
            return found

        return REFERENCE.sub(fill, value)

    def all_values(self) -> list[str]:
        return [v for v in [*self.given.values(), *self.file_values.values()] if v]


def names_in(text: str) -> list[str]:
    return REFERENCE.findall(text or "")
