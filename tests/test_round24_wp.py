"""Round 24, testing a WordPress plugin: its site is not "another project" and a URL the user set stays, a role
signed in by wp-cli reports the real reason when the command fails, and api_access finds the plugin's sibling REST
namespaces and says why it has no route to check."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from leanqa import launcher, projectfile
from leanqa.analyzer.wordpress_live import plugin_routes
from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario

FIXTURES = Path(__file__).parent / "fixtures" / "wp_like"
PLUGIN = FIXTURES / "chatomatic"
FAKE_WP_SOURCE = Path(__file__).parent / "test_round15.py"


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


@pytest.fixture(scope="module")
def wp():
    spec = importlib.util.spec_from_file_location("wp_like_round24", FIXTURES / "server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def messages(core: LeanQA, run_id: str) -> list[str]:
    return [e.get("message", "") for e in core.db.run_events(run_id)]


# --- Fix 1. a plugin's site lives in another compose project by design --------------------------------------------
class FakeDocker:
    """Stands in for launcher.Docker: one container of another compose project owns the port."""

    def __init__(self) -> None:
        self.asked: list[tuple[int, str]] = []

    async def available(self) -> tuple[bool, str]:
        return True, ""

    async def port_owner(self, port: int, path: str) -> launcher.Container:
        self.asked.append((port, path))
        return launcher.Container(name="site-wordpress-1", ports=[port], project_dir="/srv/site", project="site")


def answering(monkeypatch, *, app: bool = True, urls: set[str] | None = None) -> list[str]:
    """launcher.probe answers as the app at every URL (or only at ``urls``); returns the URLs probed."""
    probed: list[str] = []

    async def probe(url: str, **_kwargs) -> launcher.Probe:
        probed.append(url)
        if urls is not None and url.rstrip("/") not in urls:
            return launcher.Probe(url, reason=f"nothing answers at {url} (ConnectError)")
        return launcher.Probe(url, answered=True, status=200, is_app=app)

    monkeypatch.setattr(launcher, "probe", probe)
    return probed


@pytest.mark.parametrize("kind", ["plugin", "theme"])
async def test_the_site_of_a_wordpress_plugin_or_theme_is_not_another_project(core, monkeypatch, tmp_path, kind):
    answering(monkeypatch)
    core.docker = FakeDocker()
    project = {"id": "p1", "path": str(tmp_path), "base_url": "http://localhost:8080",
               "analysis": {"wordpress": {"kind": kind, "slug": "chatomatic"}}}
    result = await core.check_target(project)
    assert result.is_app, result.reason
    assert core.docker.asked == []  # the owner was not even looked up
    log = (core.settings.home / "server.log").read_text(encoding="utf-8")
    assert "another compose project by design" in log


async def test_a_foreign_container_is_still_another_project_for_other_code(core, monkeypatch, tmp_path):
    answering(monkeypatch)
    core.docker = FakeDocker()
    for analysis in ({}, {"wordpress": {"kind": "site"}}):  # not a plugin or a theme
        project = {"id": "p1", "path": str(tmp_path), "base_url": "http://localhost:8080", "analysis": analysis}
        result = await core.check_target(project)
        assert not result.is_app
        assert "site-wordpress-1" in result.reason and "of another project" in result.reason


class FakeContext:
    """What _ask_ai_for_target uses of a RunContext."""

    def __init__(self, project: dict, ai=None) -> None:
        self.project = project
        self.options: dict = {}
        self.ai = ai if ai is not None else SimpleNamespace(can_ask_text=lambda run_id: True)
        self.run_id = "r1"
        self.lines: list[str] = []

    @property
    def base_url(self) -> str:
        return self.project["base_url"]

    def log(self, message: str, level: str = "info") -> None:
        self.lines.append(message)


async def stored_project(core: LeanQA, folder: Path, url: str, source: str) -> dict:
    folder.mkdir(exist_ok=True)
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"base_url_source": source}})
    # update_project marks a changed address as the user's; the test sets the source it needs
    core.db.update("projects", project["id"], {"settings": {**core.project(project["id"])["settings"],
                                                            "base_url_source": source}})
    return core.project(project["id"])


def ai_says(monkeypatch, base_url: str, start_command: str = "") -> list[int]:
    calls: list[int] = []

    async def resolve(*_args, **_kwargs) -> dict:
        calls.append(1)
        return {"base_url": base_url, "start_command": start_command, "suggested_command": "", "reason": "cached"}

    monkeypatch.setattr("leanqa.core.resolve_with_ai", resolve)
    return calls


async def test_a_url_the_user_set_is_never_replaced_by_an_ai_answer(core, monkeypatch, tmp_path):
    project = await stored_project(core, tmp_path / "plugin", "http://localhost:8080", "user")
    asked = ai_says(monkeypatch, "http://localhost")
    answering(monkeypatch)
    ctx = FakeContext(project)
    assert await core._ask_ai_for_target(ctx, "nothing answers") is False
    assert asked == []  # not even asked
    assert core.project(project["id"])["base_url"] == "http://localhost:8080"
    assert any("set by the user" in line and "kept" in line for line in ctx.lines), ctx.lines


async def test_an_automatic_url_is_still_replaced_by_an_ai_answer_that_answers(core, monkeypatch, tmp_path):
    project = await stored_project(core, tmp_path / "app", "http://localhost:3000", "auto")
    ai_says(monkeypatch, "http://localhost:8081")
    probed = answering(monkeypatch, urls={"http://localhost:8081"})
    ctx = FakeContext(project)
    assert await core._ask_ai_for_target(ctx, "wrong server") is True
    stored = core.project(project["id"])
    assert stored["base_url"] == "http://localhost:8081" and stored["settings"]["base_url_source"] == "ai"
    assert probed == ["http://localhost:8081"]


async def test_an_ai_url_that_nothing_answers_at_is_not_stored(core, monkeypatch, tmp_path):
    project = await stored_project(core, tmp_path / "app", "http://localhost:3000", "auto")
    ai_says(monkeypatch, "http://localhost")  # a stale cached answer
    answering(monkeypatch, urls=set())
    ctx = FakeContext(project)
    assert await core._ask_ai_for_target(ctx, "wrong server") is False
    assert core.project(project["id"])["base_url"] == "http://localhost:3000"
    assert any("AI named http://localhost, but nothing answers there: keeping http://localhost:3000" in line
               for line in ctx.lines), ctx.lines


async def test_find_app_url_keeps_a_url_the_user_set_and_still_works_for_an_automatic_one(core, monkeypatch,
                                                                                         tmp_path):
    user = await stored_project(core, tmp_path / "user", "http://localhost:8080", "user")
    with pytest.raises(ValueError, match="set by the user"):
        await core.resolve_target(user["id"])
    assert core.project(user["id"])["base_url"] == "http://localhost:8080"
    auto = await stored_project(core, tmp_path / "auto", "http://localhost:3000", "auto")
    monkeypatch.setattr(core, "router", lambda: SimpleNamespace(text_enabled=True))
    ai_says(monkeypatch, "http://localhost:8081")
    answering(monkeypatch)
    result = await core.resolve_target(auto["id"])
    assert result["project"]["base_url"] == "http://localhost:8081"


# --- Fix 3. a role signed in by wp-cli, and why it failed ---------------------------------------------------------
def fake_wp_text() -> str:
    """The fake wp-cli of test_round15 (read from its source: that file stays as it is)."""
    text = FAKE_WP_SOURCE.read_text(encoding="utf-8")
    start = text.index('FAKE_WP = """') + len('FAKE_WP = """')
    return text[start:text.index('"""', start)].replace("\\\\n", "\\n")


def test_via_wp_cli_implies_the_wordpress_sign_in_addresses():
    for signin in ({"roles": {"admin": {"via": "wp-cli", "cookie_user": "admin"}}},
                   {"preset": "wordpress", "roles": {"admin": {"via": "wp-cli", "cookie_user": "admin"}}}):
        spec = projectfile.parse({"signin": signin, "commands": {"wp": "wp"}})
        role = spec.signin.roles["admin"]
        assert (role.login_url, role.check_url) == ("/wp-login.php", "/wp-admin/profile.php")
    own = projectfile.parse({"signin": {"roles": {"admin": {
        "via": "wp-cli", "cookie_user": "admin", "check_url": "/wp-admin/", "login_url": "/login"}}}})
    assert (own.signin.roles["admin"].login_url, own.signin.roles["admin"].check_url) == ("/login", "/wp-admin/")
    plain = projectfile.parse({"signin": {"roles": {"admin": {"identifier_env": "U", "password_env": "P"}}}})
    assert plain.signin.roles["admin"].check_url == ""  # only wp-cli roles imply WordPress


async def wp_role_run(core: LeanQA, module, url: str, folder: Path, role_yaml: str, wp_command: str = "",
                      captcha: bool = True) -> dict:
    folder.mkdir()
    fake = folder / "fake-wp"
    fake.write_text(fake_wp_text())
    (folder / "leanqa.yml").write_text(f"""
version: 1
unattended: true
commands: {{allow: {"false" if wp_command == "denied" else "true"}, wp: "{sys.executable} {fake}"}}
signin:
{role_yaml}
audits: {{api_access: false}}
""", encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    module.STATE["captcha"] = captcha  # with a captcha the form cannot be used: only the cookie gets in
    try:
        started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
            "name: Admin profile\nrole: admin\nsteps:\n  - goto: /wp-admin/profile.php\n  - expect_text: admin\n")],
            options={"agent": True})
        await core.wait_run(started["id"], timeout=300)
    finally:
        module.STATE["captcha"] = False
    return core.run_detail(started["id"])


def role_problem(detail: dict) -> str:
    summary = detail["summary"]
    failed = summary.get("roles_failed") or summary.get("roles_not_tested") or {}
    return json.dumps(failed) + " " + " ".join(i.get("description", "") for i in detail["issues"])


async def test_a_wp_cli_role_without_a_preset_signs_in_with_the_cookies(core, wp, tmp_path, monkeypatch):
    import httpx

    module, url = wp
    token = httpx.post(f"{url}/wp-login.php", data={"log": "admin", "pwd": module.ADMIN_PASSWORD},
                       follow_redirects=False).cookies["wordpress_logged_in"]
    monkeypatch.setenv("FAKE_WP_TOKEN", token)
    detail = await wp_role_run(core, module, url, tmp_path / "site",
                               "  roles:\n    admin: {via: wp-cli, cookie_user: admin}")
    result = detail["results"][0]
    assert result["status"] == "passed", (result["error"], role_problem(detail))
    assert any("signed in as admin by wp-cli" in m for m in messages(core, detail["id"]))


async def test_a_failing_wp_cli_role_reports_the_cookie_failure_not_missing_variables(core, wp, tmp_path,
                                                                                      monkeypatch):
    module, url = wp
    monkeypatch.setenv("FAKE_WP_TOKEN", "unused-value")
    detail = await wp_role_run(core, module, url, tmp_path / "site",
                               "  roles:\n    admin: {via: wp-cli, cookie_user: nobody}")
    problem = role_problem(detail)
    assert "no environment variables are named" not in problem, problem
    assert "exited with 1" in problem and "Invalid user" in problem, problem
    logged = messages(core, detail["id"])
    assert any("has no password to fall back on" in m and "cookie" in m for m in logged), logged


async def test_a_wp_cli_role_that_is_not_allowed_to_run_says_so(core, wp, tmp_path, monkeypatch):
    module, url = wp
    monkeypatch.setenv("FAKE_WP_TOKEN", "unused-value")
    detail = await wp_role_run(core, module, url, tmp_path / "site",
                               "  roles:\n    admin: {via: wp-cli, cookie_user: admin}", wp_command="denied")
    problem = role_problem(detail)
    assert "no environment variables are named" not in problem and "not allowed" in problem, problem


async def test_a_failing_cookie_command_still_falls_back_to_the_form_when_the_role_has_a_password(
        core, wp, tmp_path, monkeypatch):
    module, url = wp
    monkeypatch.setenv("FAKE_WP_TOKEN", "unused-value")
    monkeypatch.setenv("WP_USER", "admin")
    monkeypatch.setenv("WP_PASSWORD", module.ADMIN_PASSWORD)
    detail = await wp_role_run(core, module, url, tmp_path / "site", "  preset: wordpress\n  roles:\n    admin: "
                               "{via: wp-cli, cookie_user: nobody, identifier_env: WP_USER, password_env: WP_PASSWORD}",
                               captcha=False)
    logged = messages(core, detail["id"])
    assert any("no cookies for admin from its command" in m and "using the sign-in form" in m for m in logged), logged
    assert not any("has no password to fall back on" in m for m in logged), logged
    assert detail["results"][0]["status"] == "passed", detail["results"][0]["error"]


# --- Fix 4. sibling REST namespaces, and the truth when no route is left ---------------------------------------------
def route(path: str, namespace: str) -> dict:
    return {"path": path, "namespace": namespace, "methods": ["GET"], "required": {}, "params": [], "pattern": ""}


def test_sibling_namespaces_of_the_plugin_are_its_routes_and_other_plugins_are_not():
    index = [route("/wp-json/chatomatic/v1/stats", "chatomatic/v1"),
             route("/wp-json/chatomatic/v1/admin/users", "chatomatic/v1/admin"),
             route("/wp-json/chatomatic/v1/admin/app/state", "chatomatic/v1/admin/app"),
             route("/wp-json/chatomatic/v10/other", "chatomatic/v10"),
             route("/wp-json/wc/store/v1/cart", "wc/store/v1"),
             route("/wp-json/wp/v2/posts", "wp/v2"),
             route("/wp-json/other/v1/x", "other/v1")]
    kept = {r["namespace"] for r in plugin_routes(index, {"chatomatic/v1"})}
    assert kept == {"chatomatic/v1", "chatomatic/v1/admin", "chatomatic/v1/admin/app"}
    # without namespaces from the code, every non-core namespace is still the plugin's (as before)
    assert {r["namespace"] for r in plugin_routes(index, set())} == {r["namespace"] for r in index} - {"wp/v2"}


async def access_run(core: LeanQA, url: str, folder: Path, yml: str) -> dict:
    shutil.copytree(PLUGIN, folder)
    (folder / "leanqa.yml").write_text(yml, encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    started = await core.start_run(
        project["id"], scenarios=[Scenario.from_yaml("name: home\nsteps:\n  - goto: /\n  - expect_url: /\n")],
        options={"agent": True, "scope": {"checks": ["api_access"]}})
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


async def test_routes_all_listed_public_in_the_project_file_are_not_reported_as_none_found(core, wp, tmp_path):
    _module, url = wp
    detail = await access_run(core, url, tmp_path / "chatomatic", """
version: 1
unattended: true
audits:
  api_access: {public: ["/chatomatic/v1/*"]}
""")
    logged = messages(core, detail["id"])
    assert any(m.startswith("api_access: all ") and "REST routes are public: " in m and "by the project file" in m
               for m in logged), logged
    assert not any("no REST routes of the project were found" in m for m in logged), logged
    counts = [m for m in logged if m.startswith("api_access: ") and "route(s) from" in m]
    assert counts and "listed as public in the project file" in counts[0] and "checked" in counts[0], logged


async def test_a_site_without_any_plugin_route_still_says_none_were_found(core, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "core_only_index", Path(__file__).parent / "fixtures" / "round24" / "wp_index_server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        folder = tmp_path / "chatomatic"
        shutil.copytree(PLUGIN, folder)
        (folder / "leanqa.yml").write_text("version: 1\nunattended: true\n", encoding="utf-8")
        project = await core.create_project(path=str(folder), base_url=f"http://127.0.0.1:{httpd.server_address[1]}",
                                            with_outline=False)
        core.db.update("projects", project["id"], {"analysis": {**project["analysis"], "routes": []}})
        started = await core.start_run(
            project["id"], scenarios=[Scenario.from_yaml("name: home\nsteps:\n  - goto: /\n")],
            options={"agent": True, "scope": {"checks": ["api_access"]}})
        await core.wait_run(started["id"], timeout=300)
    finally:
        httpd.shutdown()
    logged = messages(core, started["id"])
    assert any("no REST routes of the project were found" in m and "the code's namespaces: none" in m
               for m in logged), logged
    assert not any("REST routes are public" in m for m in logged), logged
