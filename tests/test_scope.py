"""scope.scripts and scope.selectors: only what the project draws and runs is its own; other plugins, the theme and
trackers are third-party, the site's headers and speed are "site", and every export agrees."""

from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.mcp.server import run_report
from leanqa.reports import render_report
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round3" / "server.py"


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round3_scope", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def project_folder(tmp_path: Path, scope: str) -> Path:
    folder = tmp_path / "plugin"
    folder.mkdir()
    (folder / "leanqa.yml").write_text(f"version: 1\nunattended: true\n{scope}", encoding="utf-8")
    return folder


async def test_only_the_scoped_widget_counts(core, site, tmp_path):
    folder = project_folder(tmp_path, "scope:\n  scripts: [/wp-content/plugins/chatomatic/]\n"
                                      "  selectors: ['#chatomatic-root', '#chatomatic-app']\n")
    project = await core.create_project(path=str(folder), base_url=site, with_outline=False)
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml("name: Booking page\nsteps:\n  - goto: /scoped\n  - wait: 300\n")])
    await core.wait_run(started["id"], timeout=180)
    detail = core.run_detail(started["id"])
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]  # a foreign crash is not ours

    own = [i for i in detail["issues"] if i["origin"] == "own"]
    assert [(i["kind"], i["details"]["rule"]) for i in own] == [("a11y", "color-contrast")], \
        [(i["kind"], i["title"], i["details"].get("elements")) for i in own]
    assert [h for h in own[0]["details"]["html"]] and all("Chat with us" in h for h in own[0]["details"]["html"])
    third = [i for i in detail["issues"] if i["origin"] == "third_party"]
    titles = " | ".join(i["title"] for i in third)
    assert "Function rdt not implemented" in titles  # the pixel script, outside scope.scripts
    assert any(i["kind"] == "a11y" and i["details"]["rule"] == "color-contrast" for i in third)  # the booking form
    assert all(i["third_party"] for i in third)
    assert detail["summary"]["issues"]["total"] == 1

    data = json.loads(render_report(core, started["id"], "json")[0])
    assert len(data["issues"]) == 1 and data["issues"][0]["third_party"] is False
    assert data["other_issues"] and all(i["origin"] in ("third_party", "site") for i in data["other_issues"])
    assert all(i["third_party"] == (i["origin"] == "third_party") for i in data["other_issues"])
    junit = render_report(core, started["id"], "xml")[0].decode()
    assert "rdt" not in junit
    html = render_report(core, started["id"], "html")[0].decode()
    assert "Issues (1)" in html and "Not the project's" in html
    report = run_report(core, started["id"], "http://panel")
    assert "Third-party:" in report and "rdt" not in report.split("New issues")[-1]


async def test_without_a_scope_everything_on_the_site_is_own(core, site):
    project = await core.create_project(base_url=site)
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml("name: Booking page\nsteps:\n  - goto: /scoped\n")])
    await core.wait_run(started["id"], timeout=180)
    detail = core.run_detail(started["id"])
    assert all(i["origin"] == "own" for i in detail["issues"])
    assert any("Function rdt not implemented" in i["title"] for i in detail["issues"])
    assert detail["results"][0]["status"] == "failed"  # same-host script threw: the page crashed


async def test_stable_titles_keep_numbers_in_details(core, site):
    project = await core.create_project(base_url=site)
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml("name: Slow pages\nsteps:\n  - goto: /slow?n=1\n  - goto: /slow?n=2\n")])
    await core.wait_run(started["id"], timeout=180)
    slow = [i for i in core.run_detail(started["id"])["issues"] if i["kind"] == "perf"
            and i["details"].get("metric") == "ttfb"]
    assert len(slow) == 2 and len({i["title"] for i in slow}) == 1, [i["title"] for i in slow]
    assert all("ms" not in i["title"] and i["details"]["value"] >= 800 for i in slow)
    assert all("Measured:" in i["description"] for i in slow)
