"""Round 15: lessons from a QA round that had to run without LeanQA (its MCP server was not registered).

1. One-line registration (`leanqa install-mcp`) and a doctor that says why an agent does not see the server.
2. Sign-in without a password: a role's cookie comes from a command (wp-cli for WordPress).
3. One shared site, many testers: a lock, and a record of the site's state before and after a run.
4. A client address per conversation, so per-IP rate limits apply per conversation.
5. "The harness was wrong" is reported apart from "the app is wrong".
"""

from __future__ import annotations

import json
import re
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from leanqa import agents
from leanqa.cli import app as cli_app
from leanqa.core import LeanQA
from leanqa.doctor import agent_checks, render
from leanqa.server.app import create_app

ROOT = Path(__file__).resolve().parents[1]
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def client(settings, db):
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


def mcp(client: TestClient, method: str, params: dict | None = None) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params is not None else {})}
    response = client.post("/mcp", json=body, headers=MCP_HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def tool(client: TestClient, name: str, **arguments) -> str:
    return mcp(client, "tools/call", {"name": name, "arguments": arguments})["content"][0]["text"]


# --- 1. registration and doctor -----------------------------------------------------------------------------------
def test_install_merges_into_an_existing_mcp_json_and_backs_it_up_once(tmp_path):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "other-server"}}}))
    url = agents.mcp_url("127.0.0.1", 7878)
    done = agents.install(agents.CLI_AGENT_ID, "project", project, home, url)
    assert done["action"] == "added"
    data = json.loads((project / ".mcp.json").read_text())
    assert data["mcpServers"]["other"] == {"command": "other-server"}
    assert data["mcpServers"]["leanqa"] == {"type": "http", "url": "http://127.0.0.1:7878/mcp"}
    backup = project / (".mcp.json" + agents.BACKUP_SUFFIX)
    assert json.loads(backup.read_text()) == {"mcpServers": {"other": {"command": "other-server"}}}
    assert agents.install(agents.CLI_AGENT_ID, "project", project, home, url)["action"] == "unchanged"
    done = agents.install(agents.CLI_AGENT_ID, "project", project, home, agents.mcp_url("0.0.0.0", 7900))
    assert done["action"] == "updated"
    assert json.loads(backup.read_text()) == {"mcpServers": {"other": {"command": "other-server"}}}  # first copy kept


def test_codex_toml_entry_is_replaced_and_other_tables_are_kept(tmp_path):
    home = tmp_path / "home"
    path = home / ".codex" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text('model = "x"\n\n[mcp_servers.leanqa]\nurl = "http://127.0.0.1:1/mcp"\n\n[mcp_servers.other]\n'
                    'command = "o"\n')
    agents.install("codex", "user", tmp_path, home, "http://127.0.0.1:7878/mcp")
    import tomllib

    data = tomllib.loads(path.read_text())
    assert data["model"] == "x"
    assert data["mcp_servers"]["leanqa"] == {"url": "http://127.0.0.1:7878/mcp"}
    assert data["mcp_servers"]["other"] == {"command": "o"}


def test_cli_agent_user_scope_without_its_command_prints_the_line(tmp_path, monkeypatch):
    monkeypatch.setattr(agents.shutil, "which", lambda name: None)
    done = agents.install(agents.CLI_AGENT_ID, "user", tmp_path, tmp_path, "http://127.0.0.1:7878/mcp")
    assert done["action"] == "run this command"
    assert done["command"] == [agents.CLI_AGENT_BINARY, "mcp", "add", "--transport", "http", "--scope", "user",
                               "leanqa", "http://127.0.0.1:7878/mcp"]


def test_a_client_without_that_scope_says_which_one_it_has(tmp_path):
    with pytest.raises(ValueError, match="--scope user"):
        agents.install("windsurf", "project", tmp_path, tmp_path, "http://127.0.0.1:7878/mcp")


def test_doctor_names_a_stopped_server_and_a_missing_entry(tmp_path):
    port = free_port()
    checks = agent_checks("127.0.0.1", port, tmp_path / "app", tmp_path / "home")
    text = render(checks)
    assert f"[FAIL] No LeanQA server answers on port {port}" in text and "fix: Start it: leanqa up" in text
    assert "[FAIL] No agent config on this machine names 'leanqa'" in text and "leanqa install-mcp" in text
    assert "start a new session" in text


def test_doctor_names_a_port_held_by_another_program(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        text = render(agent_checks("127.0.0.1", port, tmp_path, tmp_path / "home"))
    assert f"Port {port} is held by another program, not LeanQA" in text


def test_doctor_names_a_wrong_port_a_declined_approval_and_a_missing_stdio_command(tmp_path):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"leanqa": {"type": "http",
                                                                             "url": "http://127.0.0.1:7999/mcp"}}}))
    (home / agents.CLI_AGENT_USER_FILE).write_text(json.dumps({"projects": {str(project.resolve()): {
        "disabledMcpjsonServers": ["leanqa"],
        "mcpServers": {"leanqa": {"type": "stdio", "command": "/nowhere/leanqa", "args": ["mcp"]}}}}}))
    text = render(agent_checks("127.0.0.1", 7878, project, home, in_server=True))
    label = agents.BY_ID[agents.CLI_AGENT_ID].label
    assert f"{label} (project" in text and "http://127.0.0.1:7999/mcp: LeanQA is on port 7878" in text
    assert f"{label} was told not to load 'leanqa'" in text
    assert f"{agents.CLI_AGENT_BINARY} mcp reset-project-choices" in text
    assert f"{label} (local" in text and "/nowhere/leanqa mcp (not found)" in text


def test_doctor_sees_a_pending_approval_and_an_approved_one(tmp_path):
    project, home = tmp_path / "app", tmp_path / "home"
    (project / agents.CLI_AGENT_SETTINGS_DIR).mkdir(parents=True)
    home.mkdir()
    agents.install(agents.CLI_AGENT_ID, "project", project, home, "http://127.0.0.1:7878/mcp")
    assert [f.approval for f in agents.find_entries(project, home)] == ["pending"]
    (project / agents.CLI_AGENT_SETTINGS_DIR / "settings.local.json").write_text(json.dumps({"enabledMcpjsonServers": ["leanqa"]}))
    assert [f.approval for f in agents.find_entries(project, home)] == ["approved"]


def test_install_mcp_and_doctor_on_the_command_line(tmp_path, monkeypatch):
    project, home = tmp_path / "app", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LEANQA_HOME", str(home / ".leanqa"))
    monkeypatch.setenv("LEANQA_PORT", str(free_port()))
    runner = CliRunner()
    printed = runner.invoke(cli_app, ["install-mcp", "--project", str(project), "--print"])
    assert printed.exit_code == 0 and '"leanqa"' in printed.output and not (project / ".mcp.json").exists()
    done = runner.invoke(cli_app, ["install-mcp", "--project", str(project)])
    assert done.exit_code == 0, done.output
    assert "leanqa" in json.loads((project / ".mcp.json").read_text())["mcpServers"]
    assert f"install-mcp: {agents.BY_ID[agents.CLI_AGENT_ID].label} project added" in (home / ".leanqa" / "server.log").read_text()
    wrong = runner.invoke(cli_app, ["install-mcp", "--client", "nope"])
    assert wrong.exit_code == 2 and "Unknown client" in wrong.output


def test_install_mcp_lists_the_client_ids_and_names():
    listed = CliRunner().invoke(cli_app, ["install-mcp", "--list"])
    assert listed.exit_code == 0, listed.output
    assert listed.output.splitlines() == [f"{item.id}  {item.label}" for item in agents.CLIENTS]


def test_the_doctor_tool_is_listed_and_answers(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))  # not this machine's own agent config
    names = {t["name"] for t in mcp(client, "tools/list")["tools"]}
    assert "doctor" in names
    text = tool(client, "doctor", project_path=str(tmp_path))
    assert "No agent config on this machine names 'leanqa'" in text
    assert client.get("/api/doctor", params={"project_path": str(tmp_path)}).json()["checks"]


def test_the_panel_agents_page_matches_the_client_table():
    page = (ROOT / "web" / "src" / "pages" / "Agents.tsx").read_text()
    for item in agents.CLIENTS:
        key = "cli" if item.id == agents.CLI_AGENT_ID else item.id  # the page keys that entry without the id
        assert re.search(rf'"?{re.escape(key)}"?: \{{', page), item.id
        block = page.split(f"{key}" + ('": {' if "-" in key else ": {"), 1)[1].split("},\n    ", 1)[0]
        if item.servers_key:
            assert item.servers_key in block and item.url_key in block, (item.id, block)
        for key, value in item.extra.items():
            assert f'{key}: "{value}"' in block, (item.id, key)
    docs = (ROOT / "docs" / "agents.md").read_text()
    assert "leanqa install-mcp" in docs and "`doctor(project_path?)`" in docs and "### CLI agent" in docs


# --- 2. sign-in without a password ----------------------------------------------------------------------------------
import importlib.util  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402

from leanqa import projectfile  # noqa: E402
from leanqa.engine.cookie_signin import WP_COOKIE_PHP, parse_cookies  # noqa: E402
from leanqa.scenarios.model import Scenario  # noqa: E402

WP_FIXTURES = Path(__file__).parent / "fixtures" / "wp_like"

# Stands in for wp-cli: checks it was called as `eval-file - --user=NAME` with the PHP recipe on stdin, then prints
# the session cookie the test signed in for (FAKE_WP_TOKEN), or fails for an unknown user like wp-cli does.
FAKE_WP = """import json, os, sys
args = sys.argv[1:]
php = sys.stdin.read()
assert args[:2] == ["eval-file", "-"], args
assert "wp_generate_auth_cookie" in php
user = next(a.split("=", 1)[1] for a in args if a.startswith("--user="))
if user != "admin":
    sys.stderr.write("Error: Invalid user ID, email or login: " + user + "\\n")
    sys.exit(1)
print(json.dumps([{"name": "wordpress_logged_in", "value": os.environ["FAKE_WP_TOKEN"], "path": "/"}]))
"""


@pytest.fixture(scope="module")
def wp():
    spec = importlib.util.spec_from_file_location("wp_like_round15", WP_FIXTURES / "server.py")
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


def test_cookies_are_read_from_json_a_storage_state_or_set_cookie_lines():
    value = "v" * 12
    assert parse_cookies(json.dumps([{"name": "a", "value": value, "path": "/wp-admin"}]))[0]["path"] == "/wp-admin"
    assert parse_cookies("Warning: x\n" + json.dumps({"cookies": [{"name": "a", "value": value}]}))[0]["name"] == "a"
    assert parse_cookies(json.dumps({"a": value})) == [{"name": "a", "value": value}]
    lines = parse_cookies(f"Set-Cookie: a={value}; Path=/wp-admin; HttpOnly\nb={value}\n")
    assert [(c["name"], c.get("path")) for c in lines] == [("a", "/wp-admin"), ("b", None)]
    assert parse_cookies("nothing here") == []


def test_the_wordpress_recipe_reaches_wp_cli_on_stdin_without_single_quotes():
    assert "'" not in WP_COOKIE_PHP  # ssh and docker exec re-quote arguments; stdin passes as it is
    for name in ("LOGGED_IN_COOKIE", "SECURE_AUTH_COOKIE", "WP_Session_Tokens", "json_encode"):
        assert name in WP_COOKIE_PHP
    spec = projectfile.parse({"signin": {"preset": "wordpress", "roles": {"admin": {
        "via": "wp-cli", "cookie_user": "admin"}}}, "commands": {"wp": "ssh box wp --path=/srv/site"}})
    assert spec.signin.roles["admin"].check_url == "/wp-admin/profile.php"
    assert spec.commands.wp == "ssh box wp --path=/srv/site"
    with pytest.raises(projectfile.ProjectFileError):
        projectfile.parse({"signin": {"roles": {"admin": {"via": "ftp"}}}})


async def wp_cli_run(core, module, url, folder: Path, user: str) -> dict:
    folder.mkdir()
    fake = folder / "fake-wp"
    fake.write_text(FAKE_WP)
    (folder / "leanqa.yml").write_text(f"""
version: 1
unattended: true
commands: {{allow: true, wp: "{sys.executable} {fake}"}}
signin:
  preset: wordpress
  roles:
    admin: {{via: wp-cli, cookie_user: {user}}}
audits: {{api_access: false}}
""", encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    module.STATE["captcha"] = True  # the form cannot be used: only the cookie gets in
    try:
        started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
            "name: Admin profile\nrole: admin\nsteps:\n  - goto: /wp-admin/profile.php\n  - expect_text: admin\n")],
            options={"agent": True})
        await core.wait_run(started["id"], timeout=300)
    finally:
        module.STATE["captcha"] = False
    return core.run_detail(started["id"])


async def test_wp_cli_cookies_sign_in_without_a_password(core, wp, tmp_path, monkeypatch):
    import httpx

    module, url = wp
    answer = httpx.post(f"{url}/wp-login.php", data={"log": "admin", "pwd": module.ADMIN_PASSWORD},
                        follow_redirects=False)
    token = answer.cookies["wordpress_logged_in"]
    monkeypatch.setenv("FAKE_WP_TOKEN", token)
    detail = await wp_cli_run(core, module, url, tmp_path / "site", "admin")
    result = detail["results"][0]
    assert result["status"] == "passed", (result["error"], detail["summary"].get("roles_failed"))
    events = core.db.run_events(detail["id"])
    messages = [e.get("message", "") for e in events]
    assert any("signed in as admin by wp-cli (1 cookies: wordpress_logged_in" in m for m in messages), messages
    assert token not in json.dumps(events) + json.dumps(detail)  # a session never reaches the log or the report


async def test_a_failing_cookie_command_falls_back_to_the_form(core, wp, tmp_path, monkeypatch):
    module, url = wp
    monkeypatch.setenv("FAKE_WP_TOKEN", "unused-value")
    detail = await wp_cli_run(core, module, url, tmp_path / "site", "nobody")
    assert detail["results"][0]["status"] != "passed"
    messages = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert any("no cookies for admin from its command" in m and "exited with 1" in m for m in messages), messages
    assert "admin" in (detail["summary"].get("roles_not_tested") or detail["summary"].get("roles_failed") or {})


# --- 3. one shared site, many testers -------------------------------------------------------------------------------
import asyncio  # noqa: E402

from leanqa.engine import shared  # noqa: E402
from leanqa.mcp.server import run_report  # noqa: E402

FAKE_WP_SITE = Path(__file__).parent / "fixtures" / "round15" / "fake_wp.py"


def site_db(folder: Path) -> Path:
    path = folder / "site-db.json"
    path.write_text(json.dumps({"lock": None, "options": {"chatomatic_greeting": "hello", "blogname": "Site"},
                                "tables": {"wp_chat_messages": {"rows": [1, 2, 3]}, "wp_posts": {"rows": [1]}}}))
    return path


async def shared_run(core, url: str, folder: Path, shared_yml: str, steps: str = "  - goto: /\n") -> dict:
    db_file = site_db(folder)
    wp = f"{sys.executable} {FAKE_WP_SITE} {db_file}"
    (folder / "leanqa.yml").write_text(f"""
version: 1
unattended: true
commands: {{allow: true, wp: "{wp}"}}
shared:
{shared_yml}
""", encoding="utf-8")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(
        f"name: Chat\nsteps:\n{steps}".replace("WP", wp))], options={"agent": True})
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


def test_a_state_diff_names_changed_options_and_added_rows():
    before = {"options": {"a": "1", "b": "2"}, "tables": {"wp_x": {"rows": 3, "key": "id", "max_id": 3},
                                                         "wp_y": {"rows": 1, "key": "id", "max_id": 1}}}
    after = {"options": {"a": "1", "b": "3", "c": "new"}, "tables": {"wp_x": {"rows": 5, "key": "id", "max_id": 5},
                                                                     "wp_y": {"rows": 1, "key": "id", "max_id": 1},
                                                                     "wp_z": {"rows": 2}}}
    change = shared.diff(before, after)
    assert list(change["options"]) == ["b", "c"] and change["options"]["c"]["before"] is None
    assert change["rows"]["wp_x"] == {"added": 2, "key": "id", "from_id": 3, "to_id": 5}
    assert "wp_y" not in change["rows"] and change["new_tables"] == ["wp_z"]
    assert "wp_x: +2 row(s) (ids 4-5)" in shared.describe(change)
    assert shared.like_pattern("chatomatic_*") == "chatomatic\\_%"


def test_restore_rows_needs_listed_tables_and_a_snapshot():
    with pytest.raises(projectfile.ProjectFileError, match="shared.tables|tables"):
        projectfile.parse({"shared": {"snapshot": True, "restore": "rows"}})
    with pytest.raises(projectfile.ProjectFileError, match="snapshot"):
        projectfile.parse({"shared": {"restore": "options"}})
    with pytest.raises(projectfile.ProjectFileError, match="acquire"):
        projectfile.parse({"shared": {"lock": "command"}})
    assert "'" not in shared.lock_php("r1", "me", 60) + shared.snapshot_php(["x_*"], []) + shared.restore_php({}, {})


async def test_a_plugin_table_row_and_an_option_are_recorded_and_restored(core, demo_url, tmp_path):
    detail = await shared_run(core, demo_url, tmp_path, """  lock: wp-option
  snapshot: true
  options: [chatomatic_*]
  tables: [chat_messages]
  restore: rows""", steps="  - goto: /\n  - command: WP plugin-write wp_chat_messages chatomatic_greeting\n"
                            "  - expect_text: Demo\n")
    state = detail["summary"]["site_state"]
    assert state["change"]["rows"]["wp_chat_messages"]["added"] == 1, state
    assert list(state["change"]["options"]) == ["chatomatic_greeting"]
    assert state["restored"] == {"options": 1, "rows": {"wp_chat_messages": 1}}
    site = json.loads((tmp_path / "site-db.json").read_text())
    assert site["tables"]["wp_chat_messages"]["rows"] == [1, 2, 3]
    assert site["options"]["chatomatic_greeting"] == "hello" and site["lock"] is None  # restored, lock released
    report = run_report(core, detail["id"], "")
    assert "Site state: this run changed 1 option(s) changed: chatomatic_greeting; wp_chat_messages: +1 row(s) " \
           "(ids 4-4)" in report, report
    messages = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert "shared site: lock taken (wp-option)" in messages and "shared site: lock released" in messages
    assert (core.settings.artifacts_dir / detail["id"] / shared.STATE_FILE).exists()


async def test_a_site_locked_by_another_tester_ends_incomplete_not_failed(core, demo_url, tmp_path):
    db_file = site_db(tmp_path)
    data = json.loads(db_file.read_text())
    data["lock"] = {"run": "elsewhere", "holder": "tester@other-laptop run elsewhere", "started": 0,
                    "expires": 4e9}
    db_file.write_text(json.dumps(data))
    real = site_db
    globals()["site_db"] = lambda folder: db_file  # keep the held lock
    try:
        detail = await shared_run(core, demo_url, tmp_path, "  lock: wp-option\n  wait_s: 1\n  poll_s: 0.2")
    finally:
        globals()["site_db"] = real
    assert detail["status"] == "incomplete", detail["status"]
    assert "tester@other-laptop" in detail["summary"]["not_started"]
    assert not detail["results"]
    report = run_report(core, detail["id"], "")
    assert "Shared site: NOT STARTED" in report and "not an app defect" in report
    assert json.loads(db_file.read_text())["lock"]["run"] == "elsewhere"  # someone else's lock is left alone


async def test_runs_of_one_server_against_one_site_take_turns(core, demo_url, tmp_path):
    folder = tmp_path / "app"
    folder.mkdir()
    (folder / "leanqa.yml").write_text("version: 1\nunattended: true\nshared: {lock: local}\n")
    project = await core.create_project(path=str(folder), base_url=demo_url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    scenario = Scenario.from_yaml("name: Slow\nsteps:\n  - goto: /\n  - wait: 1500\n  - expect_text: Demo\n")
    first = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True})
    second = await core.start_run(project["id"], scenarios=[scenario], options={"agent": True})
    await asyncio.gather(core.wait_run(first["id"], timeout=300), core.wait_run(second["id"], timeout=300))
    one, two = core.run_detail(first["id"]), core.run_detail(second["id"])
    assert one["status"] == two["status"] == "passed"
    events = {run["id"]: core.db.run_events(run["id"]) for run in (one, two)}
    waiting = [rid for rid, items in events.items()
               if any("is testing" in e.get("message", "") and "waiting for it" in e.get("message", "") for e in items)]
    # whichever reached the lock second waited for the other (on failure: what each run logged, with times)
    assert len(waiting) == 1, {rid: [(round(e["ts"] % 1000, 2), e.get("message", "")[:90]) for e in items]
                               for rid, items in events.items()}
    holder = next(rid for rid in events if rid not in waiting)

    def ready(rid: str) -> float:
        return next(e["ts"] for e in events[rid] if e.get("message", "").startswith("browser ready"))

    assert ready(waiting[0]) - ready(holder) >= 1.4  # its browser opened only after the other's 1.5 s scenario


# --- 4. a client address per conversation --------------------------------------------------------------------------
from leanqa.engine.client_address import AddressPool, key_for  # noqa: E402


@pytest.fixture(scope="module")
def chat_site():
    spec = importlib.util.spec_from_file_location("round15_server", Path(__file__).parent / "fixtures" / "round15"
                                                  / "server.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    app, third = module.make_server(0), module.make_third_party(0)
    for server in (app, third):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    module.STATE["third_party"] = f"http://127.0.0.1:{third.server_address[1]}"
    yield module, f"http://127.0.0.1:{app.server_address[1]}"
    app.shutdown()
    third.shutdown()


CONVERSATIONS = """name: Conversation
each: [{n: 1}, {n: 2}, {n: 3}, {n: 4}, {n: 5}]
steps:
  - goto: /
  - expect_text: "sent: ok"
  - request: {path: /api/chat, method: POST, json: {text: "${n}"}, expect_status: 200}
"""


async def chat_run(core, url: str, folder: Path, network: str) -> dict:
    folder.mkdir()
    (folder / "leanqa.yml").write_text(f"version: 1\nunattended: true\nnetwork:\n  block_external: false\n{network}")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False}})
    started = await core.start_run(project["id"], scenarios=Scenario.from_yaml(CONVERSATIONS).expand_rows(),
                                   options={"agent": True})
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


def test_an_address_pool_hands_out_distinct_addresses_per_key():
    pool = AddressPool("10.77.0.0/30")
    assert [pool.for_key(k) for k in ("a", "b", "a")] == ["10.77.0.1", "10.77.0.2", "10.77.0.1"]
    listed = AddressPool(["10.0.0.9", "10.0.0.8"])
    assert {listed.for_key("x"), listed.for_key("y")} == {"10.0.0.9", "10.0.0.8"}
    assert key_for("scenario", "Chat [n=1]", "r") == key_for("scenario", "Chat [n=2]", "r") == "Chat"
    assert key_for("row", "Chat [n=1]", "r") != key_for("row", "Chat [n=2]", "r")
    with pytest.raises(projectfile.ProjectFileError):
        projectfile.parse({"network": {"client_address": {"pool": "not an address"}}})
    with pytest.raises(Exception, match="client_address"):
        Scenario.from_yaml("name: x\nclient_address: nope\nsteps:\n  - goto: /\n")
    assert Scenario.from_yaml("name: x\nclient_address: 10.1.1.1\nsteps:\n  - goto: /\n").client_address == "10.1.1.1"


async def test_each_conversation_gets_its_own_address_and_stays_under_the_limit(core, chat_site, tmp_path):
    module, url = chat_site
    module.STATE["sent"].clear()
    module.STATE["third_party_headers"].clear()
    detail = await chat_run(core, url, tmp_path / "with", "  client_address: {pool: 10.77.0.0/16, per: row}\n")
    assert [r["status"] for r in detail["results"]] == ["passed"] * 5, [r["error"] for r in detail["results"]]
    assert len([a for a in module.STATE["sent"] if a.startswith("10.77.")]) == 5
    ours = {a: n for a, n in module.STATE["sent"].items() if a.startswith("10.77.")}
    assert set(ours.values()) == {2}, module.STATE["sent"]  # the page's message and the request step
    # the start page opened before the scenarios (preflight) is not a conversation: it has no address of its own
    assert module.STATE["third_party_headers"] and not any(module.STATE["third_party_headers"])  # never leaked
    messages = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert any("sends client address 10.77." in m for m in messages), messages


async def test_without_addresses_the_same_conversations_are_rate_limited(core, chat_site, tmp_path):
    module, url = chat_site
    module.STATE["sent"].clear()
    detail = await chat_run(core, url, tmp_path / "without", "")
    assert [r["status"] for r in detail["results"]].count("failed") >= 3


# --- 5. the harness was wrong, or the app -------------------------------------------------------------------------
from leanqa.mcp.server import run_json  # noqa: E402
from leanqa.reports import render_report  # noqa: E402

MIXED = [
    "name: Wrong selector\nsteps:\n  - goto: /\n  - click: {css: '#no-such-button'}\n",
    "name: API unreachable\nsteps:\n  - goto: /\n  - request: {url: 'http://127.0.0.1:CLOSED/api', method: GET}\n",
    "name: Wrong text\nsteps:\n  - goto: /\n  - expect_text: Goodbye forever\n",
]


async def mixed_run(core, url: str, folder: Path, scenarios: list[str]) -> dict:
    folder.mkdir()
    (folder / "leanqa.yml").write_text("version: 1\nunattended: true\nnetwork: {block_external: false}\n")
    project = await core.create_project(path=str(folder), base_url=url, with_outline=False)
    core.update_project(project["id"], {"settings": {"auto_audit": False, "step_timeout_ms": 1500}})
    closed = free_port()
    started = await core.start_run(project["id"], scenarios=[
        Scenario.from_yaml(s.replace("CLOSED", str(closed))) for s in scenarios], options={"agent": True})
    await core.wait_run(started["id"], timeout=300)
    return core.run_detail(started["id"])


async def test_a_report_tells_harness_problems_from_app_defects(core, chat_site, tmp_path):
    _module, url = chat_site
    detail = await mixed_run(core, url, tmp_path / "mixed", MIXED)
    causes = {f["name"]: f["cause"] for f in run_json(core, detail["id"])["scenarios"]["failures"]}
    assert causes == {"Wrong selector": "scenario", "API unreachable": "environment", "Wrong text": "app"}, causes
    assert detail["status"] == "failed"  # one real app defect
    data = run_json(core, detail["id"])
    assert data["harness_problems"] == ["Wrong selector", "API unreachable"] and data["app_defects"] == ["Wrong text"]
    assert data["failure_split"] == {"app": 1, "harness": 2, "scenario": 1, "tool": 0, "environment": 1, "unclear": 0}
    report = run_report(core, detail["id"], "")
    assert "FAILURES: App defects 1 · Harness problems 2 (scenario 1, environment 1)" in report, report
    junit = render_report(core, detail["id"], "xml")[0].decode()
    assert junit.count("<failure") >= 1 and "harness problem (environment)" in junit and \
        "harness problem (scenario)" in junit

    # the agent checks the remaining failure and finds its own assumption was wrong: the run is no longer failed
    from leanqa.mcp.server import build_mcp

    server = build_mcp(core)

    async def call(**args) -> str:
        return (await server.call_tool("set_failure_cause", args)).content[0].text

    text = await call(run_id=detail["id"], scenario="Wrong text", cause="scenario",
                      note="the page never said Goodbye; my scenario assumed it")
    assert "app -> scenario" in text and "incomplete" in text and "App defects 0 · Harness problems 3" in text
    assert "Nothing changed" in await call(run_id=detail["id"], scenario="Nope", cause="app")
    again = core.run_detail(detail["id"])
    assert again["status"] == "incomplete" and again["summary"]["harness_only"]
    assert "[reclassified from app: the page never said Goodbye" in run_report(core, detail["id"], "")


async def test_a_run_whose_failures_are_all_the_harnesss_is_incomplete(core, chat_site, tmp_path):
    _module, url = chat_site
    detail = await mixed_run(core, url, tmp_path / "harness", MIXED[:2])
    assert detail["status"] == "incomplete", detail["status"]
    assert detail["summary"]["harness_only"] == ["Wrong selector", "API unreachable"]
    assert detail["summary"]["verdicts"]["scenarios"] == "incomplete"
    assert "the harness was wrong, not the app (status incomplete, not failed)" in run_report(core, detail["id"], "")
    messages = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert any("its 2 failure(s) are harness problems" in m for m in messages), messages


async def test_a_rate_limited_request_is_an_environment_problem(core, chat_site, tmp_path):
    module, url = chat_site
    module.STATE["sent"].clear()
    module.STATE["sent"]["127.0.0.1"] = 99  # this machine is over the limit already
    detail = await mixed_run(core, url, tmp_path / "limited", [
        "name: Limited\nsteps:\n  - request: {path: /api/chat, method: POST, json: {text: hi}}\n"])
    failure = run_json(core, detail["id"])["scenarios"]["failures"][0]
    assert failure["cause"] == "environment" and "rate-limited (HTTP 429)" in failure["error"]
    assert "network.client_address" in failure["error"]
