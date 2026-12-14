"""Problems found while testing a WordPress plugin through the MCP server (the plugin in fixtures/wp_like/chatomatic,
served by fixtures/wp_like/server.py), each with the check that it stays fixed."""

from __future__ import annotations

import importlib.util
import shutil
import threading
import time
from pathlib import Path

import pytest

from leanqa.analyzer import analyze_project
from leanqa.core import LeanQA
from leanqa.engine.context import limiter, route_key
from leanqa.engine.safety import unsafe_url
from leanqa.mcp.server import build_mcp
from leanqa.projectfile import url_matches
from leanqa.scenarios.model import Scenario
from leanqa.secrets import MissingSecret, Secrets

FIXTURES = Path(__file__).parent / "fixtures" / "wp_like"
PLUGIN = FIXTURES / "chatomatic"
ADMIN_PAGES = ["/wp-admin/admin.php?page=chatomatic", "/wp-admin/admin.php?page=chatomatic-appearance",
               "/wp-admin/admin.php?page=chatomatic-upgrade"]


def _load_fixture():
    spec = importlib.util.spec_from_file_location("wp_like_server", FIXTURES / "server.py")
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


def plugin_project(folder: Path, *, env_file: bool) -> Path:
    """The plugin's code with a leanqa.yml that signs in with the WordPress preset; the password is never in it."""
    target = folder / "chatomatic"
    shutil.copytree(PLUGIN, target)
    signin_file = "  env_file: .leanqa.env\n" if env_file else ""
    (target / "leanqa.yml").write_text(f"""
version: 1
unattended: true
forms: {{submit: true}}
signin:
  preset: wordpress
{signin_file}  roles:
    admin: {{identifier_env: WP_USER, password_env: WP_PASSWORD}}
routes:
  include: [{", ".join(f'"{p}"' for p in ADMIN_PAGES)}]
  exclude: ["/wp-login.php?action=logout"]
scope:
  scripts: ["/wp-content/plugins/chatomatic/"]
network: {{block_external: true}}
""", encoding="utf-8")
    return target


def password_anywhere(home: Path, password: str) -> list[str]:
    """Every file under LeanQA's home (database, its journal, artifacts, logs) that holds the password."""
    found = []
    for path in home.rglob("*"):
        if path.is_file() and password.encode() in path.read_bytes():
            found.append(str(path))
    return found


# --- 1. never request a link that changes state ------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "http://x/wp-login.php?action=logout&_wpnonce=abc", "http://x/logout", "http://x/account/sign-out",
    "http://x/wp-admin/post.php?post=3&action=trash&_wpnonce=1", "http://x/items/4/delete",
    "http://x/admin.php?page=a&_token=abc", "http://x/do?cmd=remove",
])
def test_links_that_change_state_are_unsafe(url):
    assert unsafe_url(url)


@pytest.mark.parametrize("url", [
    "http://x/", "http://x/wp-admin/admin.php?page=chatomatic", "http://x/blog/how-to-delete-files-safely-guide",
    "http://x/search?q=logout", "http://x/wp-admin/edit.php?post_type=page",
])
def test_ordinary_links_are_safe(url):
    assert not unsafe_url(url)


def test_exclude_patterns_match_on_parameters():
    assert url_matches("/wp-login.php?action=logout", "http://x/wp-login.php?action=logout&_wpnonce=1")
    assert not url_matches("/wp-login.php?action=logout", "http://x/wp-login.php")
    assert url_matches("/wp-admin/*", "http://x/wp-admin/admin.php?page=a")


def test_admin_screens_are_told_apart_by_their_page_parameter():
    assert route_key("http://x/wp-admin/admin.php?page=a") != route_key("http://x/wp-admin/admin.php?page=b")
    assert route_key("http://x/wp-admin/admin.php?page=a&paged=2") == route_key("http://x/wp-admin/admin.php?page=a")


def test_a_429_from_a_proxy_names_the_proxy():
    name, evidence = limiter({"server": "cloudflare", "cf-ray": "x1"})
    assert name == "Cloudflare" and "cf-ray: x1" in evidence
    assert limiter({"server": "gunicorn"})[0] == ""


# --- 3. WordPress plugins are read as WordPress, not as a Node app ----------------------------------------------
def test_a_plugin_is_analysed_as_wordpress():
    analysis = analyze_project(PLUGIN, with_outline=False)
    assert any("WordPress" in f for f in analysis["frameworks"]), analysis["frameworks"]
    assert not any("npm" in str(c) or "yarn" in str(c) for c in analysis.get("start_commands") or [])
    paths = {r["path"] for r in analysis["routes"]}
    assert {"/wp-admin/admin.php?page=chatomatic", "/wp-admin/admin.php?page=chatomatic-appearance",
            "/wp-admin/admin.php?page=chatomatic-upgrade", "/wp-admin/admin.php?page=chatomatic-setup"} <= paths
    rest = [r for r in analysis["routes"] if r["path"].startswith("/wp-json/")]
    assert rest and all(r.get("kind") == "api" or r.get("method") != "PAGE" for r in rest), rest
    assert analysis["wordpress"]["kind"] == "plugin"


# --- 4. secrets ---------------------------------------------------------------------------------------------------
def test_secret_references_are_expanded_and_redacted():
    seen: list[str] = []
    secrets = Secrets({"QA_PASSWORD": "hunter22-long"}, {}, on_use=seen.append)
    assert secrets.expand("${QA_PASSWORD}") == "hunter22-long"
    assert seen == ["hunter22-long"]
    with pytest.raises(MissingSecret):
        secrets.expand("${NOT_GIVEN}")


# --- the whole run on the plugin ----------------------------------------------------------------------------------
async def test_a_signed_in_run_on_the_plugin(core, wp, tmp_path, settings):
    module, url = wp
    module.REQUESTS.clear()
    folder = plugin_project(tmp_path, env_file=True)
    (folder / ".leanqa.env").write_text(f"WP_USER=admin\nWP_PASSWORD={module.ADMIN_PASSWORD}\n")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    scenarios = [
        Scenario.from_yaml("name: Admin\nrole: admin\nsteps:\n  - goto: /wp-admin/\n"
                           "  - crawl: {max_pages: 8, depth: 1, interact: true}\n"),
        Scenario.from_yaml("name: Setup\nrole: admin\nsteps:\n  - goto: /wp-admin/admin.php?page=chatomatic-setup\n"),
        Scenario.from_yaml("name: Public\nsteps:\n  - goto: /\n  - goto: /about/\n"),
    ]
    began = time.monotonic()
    started = await core.start_run(project["id"], scenarios=scenarios, options={"agent": True})
    await core.wait_run(started["id"], timeout=600)
    took = time.monotonic() - began
    detail = core.run_detail(started["id"])
    results = {r["name"]: r for r in detail["results"]}
    titles = [i["title"] for i in detail["issues"]]

    # signed in, and never signed itself out
    logouts = [p for m, p in module.REQUESTS if "action=logout" in p]
    assert not logouts, logouts
    assert results["Admin"]["status"] == "passed", results["Admin"]["error"]
    opened = {route_key(url + p) for m, p in module.REQUESTS if m == "GET"}
    assert all(route_key(url + p) in opened for p in ADMIN_PAGES), opened  # every registered admin page
    assert took < 600, took

    # a page whose own script crashes fails its scenario
    assert results["Setup"]["status"] == "failed"
    assert "crashed" in results["Setup"]["error"], results["Setup"]["error"]
    assert results["Public"]["status"] == "passed", results["Public"]["error"]

    # another plugin's errors are grouped apart and do not count
    third = [i for i in detail["issues"] if (i.get("details") or {}).get("third_party")]
    assert third and all("other-pixel" in (i["details"].get("source_root") or "") for i in third), third
    assert detail["summary"]["issues"]["third_party"]["total"] == len(third)

    # disabled on purpose, and a visitor's name containing "QA": not reported
    assert not any("never becomes usable" in t for t in titles), titles
    assert not any("QA Free Test" in t for t in titles), titles

    # the password was read from the env file and never written anywhere
    assert password_anywhere(settings.home, module.ADMIN_PASSWORD) == []


async def test_secrets_given_to_one_run_and_a_crawl_of_the_current_page(core, wp, tmp_path, settings):
    module, url = wp
    module.REQUESTS.clear()
    folder = plugin_project(tmp_path, env_file=False)
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    scenario = Scenario.from_yaml(
        "name: Appearance\nrole: admin\nsteps:\n  - goto: /wp-admin/admin.php?page=chatomatic-appearance\n"
        "  - crawl: {max_pages: 1, interact: true, stay_under: here}\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True},
                                   secrets={"WP_USER": "admin", "WP_PASSWORD": module.ADMIN_PASSWORD})
    await core.wait_run(started["id"], timeout=300)
    detail = core.run_detail(started["id"])
    result = detail["results"][0]
    assert result["status"] == "passed", result["error"]
    assert "secrets" not in (core.run(started["id"]).get("options") or {})
    opened = {p for m, p in module.REQUESTS if m == "GET" and p.startswith("/wp-admin/")}
    # only the page it started on: no other admin page, and never the new-post screen
    assert not any(p.startswith("/wp-admin/post-new.php") for p in opened), opened
    assert not any("page=chatomatic-upgrade" in p for p in opened), opened
    assert password_anywhere(settings.home, module.ADMIN_PASSWORD) == []


async def test_without_the_password_the_answer_says_how_to_give_it(core, wp, tmp_path):
    _module, url = wp
    folder = plugin_project(tmp_path, env_file=False)
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    scenario = Scenario.from_yaml("name: Admin\nrole: admin\nsteps:\n  - goto: /wp-admin/\n")
    started = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True})
    await core.wait_run(started["id"], timeout=120)
    text = str(core.run_detail(started["id"]))
    assert "WP_PASSWORD" in text and ("secrets" in text or "env_file" in text), text[:2000]


async def test_the_mcp_server_describes_secrets_and_load_tests(core):
    mcp = build_mcp(core, "http://panel")
    text = (await mcp.call_tool("get_project_file_format", {})).content[0].text
    assert "env_file" in text and "preset" in text and "scope" in text and "load" in text
    text = (await mcp.call_tool("get_load_test_format", {})).content[0].text
    assert "stress" in text and "burst" in text
