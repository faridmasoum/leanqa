"""Round 18: regression tests for the seven items found against a storefront and its admin."""

from __future__ import annotations

import importlib.util
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round18" / "server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round18_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(autouse=True)
def fresh_state(site):
    site[0].reset()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(base: str, path: str, method: str = "GET", follow: bool = True) -> tuple[int, str]:
    request = urllib.request.Request(base + path, method=method)
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=15) as response:
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def test_every_get_route_answers_with_the_expected_status(site):
    _, base = site
    for path in ("/", "/shop/cart", "/pixel.png", "/login", "/forgot-password", "/admin/board", "/api/tasks",
                 "/reports/daily", "/slow-page", "/__log"):
        assert fetch(base, path)[0] == 200, path
    assert fetch(base, "/reports", follow=False)[0] == 302
    assert fetch(base, "/reports")[0] == 200
    assert fetch(base, "/nope")[0] == 404
    _, body = fetch(base, "/api/tasks")
    assert json.loads(body) == {"tasks": [{"id": 1, "title": "Write tests"}]}
    assert fetch(base, "/login", method="POST", follow=False)[0] == 302
    assert fetch(base, "/forgot-password", method="POST")[0] == 200


def test_cart_shifts_on_the_first_load_only(site):
    _, base = site
    assert "createElement" in fetch(base, "/shop/cart")[1]
    assert "createElement" not in fetch(base, "/shop/cart")[1]
    assert "createElement" not in fetch(base, "/shop/cart")[1]


def test_cart_shifts_on_every_load_with_shift_always(site):
    _, base = site
    for _ in range(3):
        assert "createElement" in fetch(base, "/shop/cart?shift=always")[1]


def test_slow_api_is_slow_the_first_time_only(site):
    _, base = site
    started = time.monotonic()
    assert fetch(base, "/api/slow")[0] == 200
    assert time.monotonic() - started >= 3
    started = time.monotonic()
    assert fetch(base, "/api/slow")[0] == 200
    assert time.monotonic() - started < 1


def test_writes_show_up_in_the_module_and_in_the_log(site):
    module, base = site
    assert fetch(base, "/api/tasks")[0] == 200
    assert fetch(base, "/api/tasks/1", method="PATCH")[0] == 200
    assert fetch(base, "/api/nudges/1/dismiss", method="POST")[0] == 200
    assert module.writes() == [
        {"method": "PATCH", "path": "/api/tasks/1"},
        {"method": "POST", "path": "/api/nudges/1/dismiss"},
    ]
    logged = json.loads(fetch(base, "/__log")[1])
    assert logged[0] == {"method": "GET", "path": "/api/tasks"}
    assert {"method": "PATCH", "path": "/api/tasks/1"} in logged
    assert {"method": "POST", "path": "/api/nudges/1/dismiss"} in logged
    assert all(entry["path"] != "/__log" for entry in logged)
