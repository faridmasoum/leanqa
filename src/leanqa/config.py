"""Runtime configuration, loaded from environment variables and an optional ``.env`` file."""

from __future__ import annotations

import logging
import os
import stat
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AiMode = Literal["off", "minimal", "full"]
CaptureNetwork = Literal["off", "summary", "full"]

logger = logging.getLogger("leanqa.config")
PRIVATE_DIR_MODE = 0o700  # the data folder holds test-account passwords, model keys and browser sessions
PRIVATE_FILE_MODE = 0o600


def restrict_mode(path: Path, mode: int) -> None:
    """Set ``path`` to ``mode`` on POSIX systems (nothing on Windows). Only the owner's bits are ever wanted, so a
    file system that refuses the change (a mounted volume without Unix modes) is logged, never fatal."""
    if os.name != "posix":
        return
    try:
        current = stat.S_IMODE(path.stat().st_mode)
        if current == mode:
            return
        path.chmod(mode)
        logger.info("%s was mode %04o; set to %04o (the data folder is private to its owner)", path, current, mode)
    except FileNotFoundError:
        return  # SQLite's -wal and -shm files exist only while a connection is open
    except OSError as exc:
        logger.warning("could not set %s to mode %04o (%s); it stays readable as it is", path, mode, exc)


class Settings(BaseSettings):
    """All settings use the ``LEANQA_`` prefix, e.g. ``LEANQA_PORT=7878``."""

    model_config = SettingsConfigDict(
        env_prefix="LEANQA_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- server -----------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 7878
    home: Path = Field(default_factory=lambda: Path.home() / ".leanqa")
    projects_root: Path | None = None  # project folders must be inside it: the picker, API and agent tools (Docker)
    open_browser: bool = True
    notify: bool = True  # a desktop notification when a run waits for you (sign-in details, a permission)

    @field_validator("home", "projects_root", mode="after")
    @classmethod
    def _expand_user(cls, value: Path | None) -> Path | None:
        """``LEANQA_HOME=~/.leanqa`` (as .env.example shows it) must not make a folder named ``~`` in the working
        directory: an environment file is not read by a shell, so nothing else expands the tilde."""
        return value.expanduser() if value is not None else None

    # --- browser ----------------------------------------------------------
    headless: bool = False  # hide the test window (the run still works; the panel shows its progress)
    extension: bool = True
    show_bar: bool = True  # the "LeanQA is testing" bar in the tested page (off: progress only in the panel)
    # Watch-only test window: while a run uses a visible window, a person's mouse, wheel and keyboard do not reach
    # its tab (they would break the test). Pausing the run gives it back until the run resumes.
    lock_input: bool = True
    cdp_url: str | None = None  # attach to an already running Chrome instead of launching one
    allowed_hosts: str = ""  # extra Host names allowed to reach the server, comma separated; "*" allows any
    max_parallel: int = 2
    # A project's test window is closed this many seconds after its last run ended (the next run opens it again).
    # 0 keeps it open until the server stops.
    window_idle_s: int = 300
    # Runs a stop of this server interrupted (not a crash) are run on from where they stopped when it starts again,
    # if they stopped within this many seconds. 0: never; resume_run does it by hand.
    resume_after_restart_s: int = 3600
    step_timeout_ms: int = 8000
    nav_timeout_ms: int = 30000
    slow_mo_ms: int = 0
    page_delay_ms: int = 500  # pause between pages and form submissions, so the app is not flooded
    # The longest one form field waits for the requests it starts (a search that suggests entries, a country that
    # loads its states) before LeanQA chooses a suggestion or moves on.
    field_wait_ms: int = 5000
    record_video: bool = False
    trace: bool = False  # keep a Playwright trace for failed scenarios
    # The log of the requests a run's pages made: off, summary (in the run summary, entries in network.jsonl) or
    # full (adds network.har). It reads sizes and timings only, never a response body.
    capture_network: CaptureNetwork = "summary"
    # Keep the page's markup where something went wrong: off, failures (failed steps) or issues (also an issue's page)
    capture_html: Literal["off", "failures", "issues"] = "issues"
    # Console record (console.jsonl): errors (error-level messages and uncaught errors) or all (also warnings, info, log)
    capture_console: Literal["errors", "all"] = "errors"
    # Real input: the mouse moves to what it clicks and pages scroll with the wheel, as a person would. Some
    # front-end frameworks only react to trusted pointer and wheel events. Off: instant clicks and script scrolling.
    real_input: bool = True
    # Open pages by clicking the link that leads there, as a person would (client-side routers only run their
    # route code on a click). Falls back to opening the address when no link to it is on the page. Off: open
    # every page by its address.
    click_links: bool = True

    # --- load tests -------------------------------------------------------
    # Hard limits for every load test, whatever an agent or a project file asks: set only in LeanQA's own
    # environment (LEANQA_LOAD_MAX_USERS, LEANQA_LOAD_MAX_DURATION_S).
    load_max_users: int = 200
    load_max_duration_s: float = 1800

    # --- AI ---------------------------------------------------------------
    ai_mode: AiMode = "minimal"
    ai_budget_usd: float = 0.25  # hard cap per run
    agent_help: bool = True  # last resort: ask the coding agent that started the run
    agent_help_timeout_s: int = 300  # how long a run waits for the agent to answer one request
    agent_max_questions: int = 8  # requests to the agent per run (questions, accounts, queries, ...)
    agent_wait_max_s: int = 300  # the longest a single wait_run / get_run call holds before answering

    text_model: str = ""
    text_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    text_api_key: str = ""
    text_price_in: float = 0.30  # USD per 1M input tokens
    text_price_out: float = 2.50  # USD per 1M output tokens

    vision_model: str = "gemini-3.5-flash-lite"
    vision_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    vision_api_key: str = ""
    vision_price_in: float = 0.30
    vision_price_out: float = 2.50
    vision_max_side: int = 1024  # screenshots are downscaled to this before upload

    # --- derived paths ----------------------------------------------------
    @property
    def db_path(self) -> Path:
        return self.home / "leanqa.db"

    @property
    def artifacts_dir(self) -> Path:
        return self.home / "artifacts"

    @property
    def profiles_dir(self) -> Path:
        return self.home / "profiles"

    def env_models(self) -> list[dict]:
        """Models configured through the environment. More can be added in the panel."""
        out = []
        if self.text_model and self.text_api_key_or_local:
            out.append({"id": "env-text", "name": f"{self.text_model} (.env)", "kind": "text",
                        "base_url": self.text_base_url, "api_key": self.text_api_key_or_local,
                        "model": self.text_model, "price_in": self.text_price_in,
                        "price_out": self.text_price_out, "enabled": True, "source": "env"})
        if self.vision_model and self.vision_api_key_or_local:
            out.append({"id": "env-vision", "name": f"{self.vision_model} (.env)", "kind": "vision",
                        "base_url": self.vision_base_url, "api_key": self.vision_api_key_or_local,
                        "model": self.vision_model, "price_in": self.vision_price_in,
                        "price_out": self.vision_price_out, "enabled": True, "source": "env"})
        return out

    @property
    def text_api_key_or_local(self) -> str:
        return self.text_api_key or ("local" if _is_local(self.text_base_url) else "")

    @property
    def vision_api_key_or_local(self) -> str:
        return self.vision_api_key or ("local" if _is_local(self.vision_base_url) else "")

    def ensure_dirs(self) -> None:
        for path in (self.home, self.artifacts_dir, self.profiles_dir):
            path.mkdir(parents=True, exist_ok=True)
            restrict_mode(path, PRIVATE_DIR_MODE)  # also tightens a folder an earlier version made with wider modes

    def public_dict(self) -> dict:
        """Settings safe to show in the panel (API keys are masked)."""
        data = self.model_dump(mode="json")
        for key in ("text_api_key", "vision_api_key"):
            data[key] = mask_secret(data[key])
        return data


def _is_local(url: str) -> bool:
    """Local model servers (Ollama, LM Studio, ...) need no API key."""
    return any(host in url for host in ("localhost", "127.0.0.1", "host.docker.internal"))


def mask_secret(secret: str) -> str:
    if not secret:
        return ""
    return secret[:3] + "…" + secret[-2:] if len(secret) > 8 else "•••"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings


def reset_settings_cache() -> None:
    get_settings.cache_clear()
