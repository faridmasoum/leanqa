"""WordPress discovery from the live site, and the REST access matrix (api_access), on the wp_like fixture."""

from __future__ import annotations

import importlib.util
import shutil
import threading
from pathlib import Path

import pytest

from leanqa.analyzer import analyze_project
from leanqa.analyzer.recipes import suggest_file
from leanqa.analyzer.wordpress_live import menu_pages, parse_index, read_index, rest_routes
from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

FIXTURES = Path(__file__).parent / "fixtures" / "wp_like"
PLUGIN = FIXTURES / "chatomatic"


def _load_fixture():
    spec = importlib.util.spec_from_file_location("wp_like_access", FIXTURES / "server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def wp():
    module = _load_fixture()
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def test_the_rest_index_is_read_with_methods_and_required_arguments(wp):
    _module, url = wp
    routes = {r["path"]: r for r in read_index(url) or []}
    assert "/wp-json/chatomatic/v1/stats" in routes  # registered in a loop: not in the code
    assert routes["/wp-json/chatomatic/v1/conversations/:id"]["params"] == ["id"]
    assert routes["/wp-json/chatomatic/v1/export"]["required"]["GET"] == ["format"]
    assert "/wp-json/chatomatic/v1" not in routes  # a namespace's own index is not a route


def test_live_routes_are_the_plugins_and_the_code_is_the_fallback(wp):
    _module, url = wp
    analysis = analyze_project(PLUGIN, with_outline=False)
    live, source = rest_routes(url, analysis)
    assert "live REST index" in source
    paths = {r["path"] for r in live}
    assert "/wp-json/chatomatic/v1/stats" in paths and not any(p.startswith("/wp-json/wp/v2") for p in paths)
    code, source = rest_routes("http://127.0.0.1:9", analysis)  # nothing answers there
    assert "the code" in source and "loops" in source
    assert "/wp-json/chatomatic/v1/stats" not in {r["path"] for r in code}


def test_the_suggested_file_lists_live_routes_and_every_admin_screen(wp):
    _module, url = wp
    text = suggest_file(str(PLUGIN), url)
    assert "live REST index" in text and "/wp-json/chatomatic/v1/stats" in text
    assert "api_access" in text and "methods: read" in text
    assert "lists 5 of the 5 admin screens" in text, text[:1500]


def test_admin_menu_pages_are_matched_by_the_plugins_slug():
    links = [{"href": "http://x/wp-admin/admin.php?page=chatomatic-reports"},
             {"href": "http://x/wp-admin/admin.php?page=chatomaticfoo"},
             {"href": "http://x/wp-admin/admin.php?page=other-plugin"},
             {"href": "http://x/wp-admin/post-new.php"}]
    assert menu_pages(links, {"chatomatic"}, "http://x/") == ["/wp-admin/admin.php?page=chatomatic-reports"]


def test_an_index_without_routes_gives_nothing():
    assert parse_index({"name": "x"}) == []
    assert parse_index({"routes": {"/a/v1": {"namespace": "a/v1", "endpoints": []}}}) == []


async def test_the_access_matrix_finds_routes_open_below_their_owner(core, wp, tmp_path):
    module, url = wp
    folder = tmp_path / "chatomatic"
    shutil.copytree(PLUGIN, folder)
    (folder / "leanqa.yml").write_text("""
version: 1
unattended: true
signin:
  preset: wordpress
  roles:
    admin: {identifier_env: WP_USER, password_env: WP_PASSWORD}
    subscriber: {identifier_env: WP_SUB, password_env: WP_SUB_PASSWORD}
routes:
  exclude: ["/wp-login.php?action=logout"]
audits:
  api_access: {owner: admin, public: ["/wp-json/chatomatic/v1/widget"]}
""", encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    scenarios = [Scenario.from_yaml(f"name: {role}\nrole: {role}\nsteps:\n  - goto: /wp-admin/profile.php\n")
                 for role in ("admin", "subscriber")]
    module.REQUESTS.clear()
    started = await core.start_run(
        project["id"], scenarios=scenarios,
        options={"agent": True, "scope": {"checks": ["api_access"]}},
        secrets={"WP_USER": "admin", "WP_PASSWORD": module.ADMIN_PASSWORD,
                 "WP_SUB": module.SUBSCRIBER_USER, "WP_SUB_PASSWORD": module.SUBSCRIBER_PASSWORD})
    await core.wait_run(started["id"], timeout=300)
    detail = core.run_detail(started["id"])
    issues = {i["details"].get("route"): i for i in detail["issues"] if i["kind"] == "api"}

    # open to everyone (registered in a loop, so only the live index knew it): high
    stats = issues["/wp-json/chatomatic/v1/stats"]
    assert stats["severity"] == "high" and "signed out" in stats["description"]
    assert stats["origin"] == "own" and stats["third_party"] is False
    # open to any signed-in user: the subscriber reaches it, signed out does not
    conversations = issues["/wp-json/chatomatic/v1/conversations/:id"]
    assert conversations["severity"] == "medium" and "role subscriber" in conversations["description"]
    assert "signed out" not in conversations["description"].split("Access matrix")[0]
    # protected, public on purpose, missing-argument 400 retried with dummy values, core routes: no issue
    assert "/wp-json/chatomatic/v1/admin/flow-ai/review" not in issues
    assert "/wp-json/chatomatic/v1/widget" not in issues
    assert "/wp-json/chatomatic/v1/export" not in issues
    assert not any(str(r).startswith("/wp-json/wp/v2") for r in issues)
    assert any("/wp-json/chatomatic/v1/export?format=1" in p for m, p in module.REQUESTS)
    # read methods only by default: nothing was written
    assert not any(m in ("POST", "PUT", "PATCH", "DELETE") and p.startswith("/wp-json/") for m, p in module.REQUESTS)
    assert detail["summary"].get("api_access", {}).get("open") == 2, detail["summary"].get("api_access")


async def test_the_admin_menu_adds_screens_the_code_does_not_show(core, wp, tmp_path):
    module, url = wp
    folder = tmp_path / "chatomatic"
    shutil.copytree(PLUGIN, folder)
    (folder / "leanqa.yml").write_text("""
version: 1
unattended: true
signin:
  preset: wordpress
  roles:
    admin: {identifier_env: WP_USER, password_env: WP_PASSWORD}
routes:
  exclude: ["/wp-login.php?action=logout", "/wp-admin/post-new.php"]
audits: {api_access: false}
""", encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    scenario = Scenario.from_yaml("name: Admin\nrole: admin\nsteps:\n  - goto: /wp-admin/profile.php\n"
                                  "  - crawl: {max_pages: 12, depth: 1}\n")
    module.REQUESTS.clear()
    started = await core.start_run(project["id"], scenarios=[scenario],
                                   options={"agent": True, "scope": {"checks": ["seo"]}},
                                   secrets={"WP_USER": "admin", "WP_PASSWORD": module.ADMIN_PASSWORD})
    await core.wait_run(started["id"], timeout=300)
    assert any("page=chatomatic-reports" in p for m, p in module.REQUESTS if m == "GET"), module.REQUESTS
    logs = str(core.run_detail(started["id"]))
    assert "were not in its code" in logs or "chatomatic-reports" in logs
