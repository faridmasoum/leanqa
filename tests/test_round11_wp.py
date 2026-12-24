"""Round-11 fixes on the WordPress-like fixture: the public route list is kept and matched with or without /wp-json,
an anonymous answer without a public list needs review instead of blocking, a visitor's chat session is a public
write, and ..."""

from __future__ import annotations

import importlib.util
import shutil
import threading
from pathlib import Path

import pytest

from leanqa import projectfile
from leanqa.core import LeanQA
from leanqa.engine.checks.api_access import public
from leanqa.engine.checks.monitor import signin_write
from leanqa.mcp.server import run_report
from leanqa.scenarios.model import Scenario

FIXTURES = Path(__file__).parent / "fixtures" / "wp_like"
PLUGIN = FIXTURES / "chatomatic"


@pytest.fixture(scope="module")
def wp():
    spec = importlib.util.spec_from_file_location("wp_like_round11", FIXTURES / "server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def access_run(core: LeanQA, url: str, folder: Path, yml: str, settings: dict | None = None) -> dict:
    shutil.copytree(PLUGIN, folder)
    (folder / "leanqa.yml").write_text(yml, encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    started = await core.start_run(
        project["id"], scenarios=[Scenario.from_yaml("name: home\nsteps:\n  - goto: /\n  - expect_url: /\n")],
        options={"agent": True, "scope": {"checks": ["api_access"]}, **({"settings": settings} if settings else {})})
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


# --- A4. public REST routes ------------------------------------------------------------------------------------------
def test_public_patterns_match_with_or_without_the_wp_json_prefix():
    assert public(["/chatomatic/v1/cart"], "/wp-json/chatomatic/v1/cart")
    assert public(["/wp-json/chatomatic/v1/cart"], "/wp-json/chatomatic/v1/cart")
    assert public(["/chatomatic/v1/cart/*"], "/wp-json/chatomatic/v1/cart/item")
    assert not public(["/chatomatic/v1/cart"], "/wp-json/chatomatic/v1/stats")


def test_settings_that_switch_an_audit_on_keep_the_files_mapping():
    merged = projectfile._merge({"audits": {"api_access": {"public": ["/x"], "owner": "admin"}}},
                                {"audits": {"api_access": True}})
    assert merged["audits"]["api_access"] == {"public": ["/x"], "owner": "admin", "enabled": True}
    off = projectfile._merge({"audits": {"api_access": {"public": ["/x"]}}}, {"audits": {"api_access": False}})
    assert off["audits"]["api_access"]["enabled"] is False


async def test_a_listed_public_route_does_not_fail_the_run(core, wp, tmp_path):
    _module, url = wp
    detail = await access_run(core, url, tmp_path / "chatomatic", """
version: 1
unattended: true
audits:
  api_access: {public: ["/chatomatic/v1/stats", "/chatomatic/v1/widget", "/chatomatic/v1/export"]}
""", settings={"audits": {"api_access": True}})  # switching it on per run must not drop the list
    routes = {i["details"].get("route") for i in detail["issues"] if i["kind"] == "api"}
    assert "/wp-json/chatomatic/v1/stats" not in routes, routes
    assert detail["summary"]["project_file"].endswith("leanqa.yml + settings")
    assert "Project file: " in run_report(core, detail["id"], "")


async def test_without_a_public_list_an_anonymous_answer_needs_review_and_does_not_block(core, wp, tmp_path):
    _module, url = wp
    detail = await access_run(core, url, tmp_path / "chatomatic", "version: 1\nunattended: true\n")
    stats = next(i for i in detail["issues"] if i["details"].get("route") == "/wp-json/chatomatic/v1/stats")
    assert stats["severity"] == "medium" and stats["details"]["needs_review"] is True
    assert "public list (audits.api_access.public) was empty" in stats["description"]
    assert not [i["title"] for i in detail["issues"] if i["severity"] in ("critical", "high")]
    assert detail["summary"]["verdicts"]["blocking"] == 0, detail["summary"]["verdicts"]


def test_a_visitors_chat_session_is_not_a_sign_in_write():
    assert not signin_write("/wp-json/chatomatic/v1/session")
    assert not signin_write("/api/v2/chat/session")
    assert signin_write("/session")  # an app's own sign-in address
    assert signin_write("/wp-login.php")
    assert signin_write("/api/login")


# --- A5. other plugins' console errors -------------------------------------------------------------------------------
async def test_without_scope_scripts_only_the_plugin_under_tests_throw_counts(core, wp, tmp_path):
    _module, url = wp
    folder = tmp_path / "chatomatic"
    shutil.copytree(PLUGIN, folder)
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False, "step_timeout_ms": 2500}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        "name: shop\nsteps:\n  - goto: /shop/\n  - wait: 400\n  - expect_text: Shop\n")])
    await core.wait_run(started["id"], timeout=120)
    detail = core.run_detail(started["id"])
    console = {i["title"]: i for i in detail["issues"] if i["kind"] == "console"}
    rdt = [i for t, i in console.items() if "rdt" in t]
    assert rdt and all(i["third_party"] for i in rdt), [(t, i["third_party"]) for t, i in console.items()]
    assert all(i["details"].get("scope_inferred") == "/wp-content/plugins/chatomatic/" for i in rdt)
    own = [i for t, i in console.items() if "length" in t]
    assert own and not own[0]["third_party"]
    # the run fails for the plugin's own throw only (a high own issue); the other plugin's errors do not count
    assert detail["status"] == "failed"
    blocking = [i for i in detail["issues"] if i["severity"] in ("critical", "high") and not i["third_party"]]
    assert blocking and not any("rdt" in i["title"] for i in blocking), [i["title"] for i in blocking]


# --- A8. a captcha on the login page ---------------------------------------------------------------------------------
ADMIN_ROLE = """
version: 1
unattended: true
signin:
  preset: wordpress
  roles:
    admin: {{identifier_env: WP_USER, password_env: WP_PASSWORD{extra}}}
audits: {{api_access: false}}
"""


async def captcha_run(core: LeanQA, module, url: str, folder: Path, extra: str = "") -> dict:
    folder.mkdir()
    (folder / "leanqa.yml").write_text(ADMIN_ROLE.format(extra=extra), encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    module.STATE["captcha"] = True
    try:
        started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
            "name: Admin profile\nrole: admin\nsteps:\n  - goto: /wp-admin/profile.php\n  - expect_text: admin\n")],
            options={"agent": True}, secrets={"WP_USER": "admin", "WP_PASSWORD": module.ADMIN_PASSWORD})
        await core.wait_run(started["id"], timeout=300)
    finally:
        module.STATE["captcha"] = False
    return core.run_detail(started["id"])


async def test_a_captcha_makes_the_admin_verdict_not_tested(core, wp, tmp_path):
    module, url = wp
    detail = await captcha_run(core, module, url, tmp_path / "site")
    summary = detail["summary"]
    assert detail["status"] == "failed"
    assert summary["roles_not_tested"]["admin"]["scenarios"] == ["Admin profile"]
    report = run_report(core, detail["id"], "")
    assert "admin: NOT TESTED (sign-in blocked by a captcha)" in report, report[:800]
    assert "Role admin: NOT TESTED, sign-in blocked by a captcha" in report


async def test_a_storage_state_signs_in_past_the_captcha(core, wp, tmp_path):
    import json

    import httpx

    module, url = wp
    answer = httpx.post(f"{url}/wp-login.php", data={"log": "admin", "pwd": module.ADMIN_PASSWORD},
                        follow_redirects=False)
    token = answer.cookies["wordpress_logged_in"]
    folder = tmp_path / "site"
    state = tmp_path / "admin-state.json"
    state.write_text(json.dumps({"cookies": [{"name": "wordpress_logged_in", "value": token, "domain": "127.0.0.1",
                                              "path": "/", "httpOnly": True, "secure": False, "sameSite": "Lax",
                                              "expires": -1}], "origins": []}), encoding="utf-8")
    detail = await captcha_run(core, module, url, folder,
                               f", storage_state: {state}, check_url: /wp-admin/profile.php")
    result = detail["results"][0]
    assert result["status"] == "passed", (result["error"], detail["summary"].get("roles_failed"))
