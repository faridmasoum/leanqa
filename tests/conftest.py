from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from leanqa.config import Settings
from leanqa.db import Database

FIXTURES = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(FIXTURES / "demo_site"))


@pytest.fixture(scope="session")
def demo_url() -> str:
    import server as demo

    httpd = demo.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(_env_file=None, home=tmp_path / "home", headless=True, extension=False, ai_mode="off",
                 step_timeout_ms=3000, text_model="", vision_api_key="", text_api_key="", page_delay_ms=0, notify=False)
    s.ensure_dirs()
    return s


@pytest.fixture
def db(settings: Settings) -> Database:
    database = Database(settings.db_path)
    yield database
    database.close()


@pytest.fixture(autouse=True)
def calm_host(monkeypatch):
    """Timing checks file their findings as info while the machine is busy (leanqa.engine.hostload), and a test
    suite running on every core is exactly that. Every test sees an idle machine unless it sets the load itself."""
    import os

    monkeypatch.setattr(os, "getloadavg", lambda: (0.1, 0.1, 0.1), raising=False)
