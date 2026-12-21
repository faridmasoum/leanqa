"""Round-13 fixes, from runs on a WordPress chat plugin behind a tunnel: a text check that only matched the scenario's
own typed message; the newest chat lines kept in a failure; state reset between scenarios (and fresh: true); the
same field found after its placeholder changed; a widget host of no size counts as shown; a click whose navigation
outlasts the step timeout; a gateway error retried once and named as the environment; REST routes read from more
code forms and the index retried; a route the visitor page calls is public; a dialog open on load; the agent help
text; an APP_URL address keeps its form; delete_project; other origins' issues are not counted."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from leanqa.analyzer import analyze_project, wordpress
from leanqa.analyzer.runtime import rank_targets
from leanqa.analyzer.wordpress_live import read_index
from leanqa.core import LeanQA, NotFound
from leanqa.engine.runner import _ends
from leanqa.mcp.server import coverage_text, delegate_test, parse_scenarios, run_report
from leanqa.scenarios.model import Scenario
from leanqa.server.app import AGENT_HELP, create_app

FIXTURE = Path(__file__).parent / "fixtures" / "round13" / "server.py"
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def served():
    spec = importlib.util.spec_from_file_location("round13_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield module, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module")
def site(served):
    return served[1]


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def run(core: LeanQA, base: str, *texts: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def steps(detail: dict) -> list[dict]:
    return [s for r in detail["results"] for s in r["steps"]]


def notices(detail: dict) -> set[str]:
    return {n["code"] for n in detail["summary"].get("notices") or []}


SEND = """
name: {name}
steps:
  - goto: /chat
  - fill: {{target: {{placeholder: "Type your message…"}}, value: Yoga Mat}}
  - click: {{role: button, name: Send}}
  - {check}
"""


# --- T1. a text check that only matched the scenario's own message -------------------------------------------------
async def test_a_text_seen_only_in_the_typed_message_is_weak_evidence(core, site):
    detail = await run(core, site, SEND.format(name="Echo", check='expect_text: "Yoga Mat"'))
    assert detail["status"] == "passed", detail["results"][0]["error"]
    check = next(s for s in steps(detail) if s["label"].startswith("expect_text"))
    assert "weak evidence" in check["note"] and "typed" in check["note"], check
    assert "matched-own-input" in notices(detail)


async def test_a_text_the_app_writes_is_not_weak(core, site):
    detail = await run(core, site, SEND.format(name="Reply", check='expect_text: "Which city?"'))
    assert detail["status"] == "passed", detail["results"][0]["error"]
    assert "matched-own-input" not in notices(detail)


# --- T2. the end of a long page is kept in a failure ---------------------------------------------------------------
def test_long_text_keeps_its_start_and_its_end():
    text = "start " + "middle " * 200 + "the newest line"
    short = _ends(text, 60, 240)
    assert short.startswith("start") and short.endswith("the newest line") and "…" in short
    assert _ends("short", 60, 240) == "short"


async def test_a_failure_shows_the_newest_messages(core, site):
    detail = await run(core, site, "name: Address\nsteps:\n  - goto: /long\n  - expect_text: Postcode\n")
    assert detail["status"] == "failed"
    assert "delivery address" in detail["results"][0]["error"], detail["results"][0]["error"]


# --- T3. each scenario starts clean; fresh: true ---------------------------------------------------------------------
CONTACT = """
name: Contact
steps:
  - goto: /chat
  - click: {role: button, name: Contact us}
  - expect_text: I have a question
"""
MENU = """
name: Order{fresh}
steps:
  - goto: /chat
  - expect_text: Place an order
"""


async def test_storage_from_one_scenario_does_not_reach_the_next(core, site):
    detail = await run(core, site, CONTACT, MENU.format(fresh=""))
    assert detail["status"] == "passed", [r["error"] for r in detail["results"]]


async def test_fresh_is_read_and_kept():
    scenario = Scenario.from_yaml(MENU.format(fresh="\nfresh: true"))
    assert scenario.fresh and scenario.to_dict()["fresh"] is True
    assert not Scenario.from_yaml(MENU.format(fresh="")).fresh


async def test_a_fresh_scenario_starts_clean(core, site):
    detail = await run(core, site, CONTACT, MENU.format(fresh="\nfresh: true"))
    assert detail["status"] == "passed", [r["error"] for r in detail["results"]]


# --- T4. the same field after its placeholder changed --------------------------------------------------------------
async def test_the_field_is_found_again_after_its_placeholder_changed(core, site):
    # Changed in round 14: ends with a check, as a run with an unchecked last action is now incomplete (R14-10).
    detail = await run(core, site, SEND.format(name="Twice", check='fill: {target: {placeholder: "Type your '
                                                                     'message…"}, value: Tehran}\n'
                                                                     '  - expect_value: {target: {css: "#msg"}, '
                                                                     'value: Tehran}'))
    assert detail["status"] == "passed", detail["results"][0]["error"]
    second = [s for s in steps(detail) if s["label"].startswith("fill")][1]
    assert "the same field as earlier in this run" in (second.get("healed") or second.get("note") or ""), second
    assert "Search" in (second.get("healed") or second.get("note") or "")


# --- T5. a widget host of no size is shown when its content is -----------------------------------------------------
async def test_a_zero_size_shadow_host_counts_as_shown(core, site):
    detail = await run(core, site, "name: Widget\nsteps:\n  - goto: /host\n  - expect_visible: {css: "
                                    "'#chatomatic-root'}\n")
    assert detail["status"] == "passed", detail["results"][0]["error"]


async def test_an_empty_host_is_said_to_be_in_the_page_but_not_drawn(core, site):
    detail = await run(core, site, "name: Empty\nsteps:\n  - goto: /host\n  - expect_visible: {css: "
                                    "'#empty-root'}\n")
    assert detail["status"] == "failed"
    assert "it is in the page, but not drawn" in detail["results"][0]["error"], detail["results"][0]["error"]


# --- T6. a click whose page loads slower than the step timeout ------------------------------------------------------
async def test_a_slow_sign_in_post_is_not_a_failed_click(core, site):
    detail = await run(core, site, "name: Log in\nsteps:\n  - goto: /login\n  - fill: {target: {label: Username}, "
                                    "value: admin2}\n  - click: {role: button, name: Log In}\n"
                                    "  - expect_text: Howdy\n")
    assert detail["status"] == "passed", detail["results"][0]["error"]
    click = next(s for s in steps(detail) if s["label"].startswith("click"))
    assert "took" in click["note"] and "longer than the step timeout" in click["note"], click


# --- T7. a gateway error is retried once, then named as the environment ---------------------------------------------
async def test_a_gateway_error_is_retried_once(core, site):
    detail = await run(core, site, "name: Flaky\nsteps:\n  - goto: /flaky\n  - expect_text: Here now\n")
    assert detail["status"] == "passed", detail["results"][0]["error"]


async def test_a_gateway_that_stays_down_is_the_environment(core, site):
    detail = await run(core, site, "name: Down\nsteps:\n  - goto: /down\n")
    # R15-5: a run whose only failures are the environment's is incomplete, not failed (it says nothing of the app)
    assert detail["status"] == "incomplete" and detail["summary"]["harness_only"] == ["Down"]
    result = detail["results"][0]
    assert result.get("cause") == "environment" or "environment" in str(result), result


# --- T8. the REST index is retried; more code forms are read -------------------------------------------------------
def test_the_rest_index_is_read_on_a_second_try(served):
    module, url = served
    module.COUNTS.pop("index", None)
    why: list[str] = []
    routes = read_index(url, why=why)
    assert routes is not None and any(r["path"].endswith("/cart") for r in routes)
    assert why and "HTTP 502" in why[0], why


def test_a_refused_address_is_not_retried():
    why: list[str] = []
    assert read_index("http://127.0.0.1:9", why=why) is None
    assert len(why) == 2, why  # each index address once


PHP = """<?php
class Rest {
    const NS = 'chatomatic/v1';
    public function routes() {
        $ns = 'chatomatic' . '/v1';
        register_rest_route($ns, '/session', ['methods' => \\WP_REST_Server::CREATABLE,
            'permission_callback' => '__return_true']);
        foreach (['turn', 'cart'] as $r) {
            register_rest_route(self::NS, '/' . $r, array('methods' => array('POST', 'GET'),
                'permission_callback' => function () { return true; }));
        }
        register_rest_route(self::NS, '/admin', ['methods' => 'GET',
            'permission_callback' => fn() => current_user_can('manage_options')]);
        register_rest_route($this->ns(), '/hidden', []);
    }
}
"""


def test_routes_in_variables_loops_and_server_constants_are_read(tmp_path):
    (tmp_path / "rest.php").write_text(PHP)
    info: dict = {}
    found, _shortcodes = wordpress.routes(tmp_path, [tmp_path / "rest.php"], info)
    routes = {r["path"]: r for r in found}
    assert {"/wp-json/chatomatic/v1/session", "/wp-json/chatomatic/v1/turn", "/wp-json/chatomatic/v1/cart",
            "/wp-json/chatomatic/v1/admin"} <= set(routes), routes
    assert routes["/wp-json/chatomatic/v1/session"]["methods"] == ["POST"]
    assert routes["/wp-json/chatomatic/v1/session"].get("public") and routes["/wp-json/chatomatic/v1/cart"].get("public")
    assert not routes["/wp-json/chatomatic/v1/admin"].get("public")
    assert any("ns()" in u for u in info.get("unread_rest_routes") or []), info


# --- T10. a dialog open on load is reported once -------------------------------------------------------------------
async def test_a_dialog_open_on_load_is_one_info_issue(core, site):
    scenario = "name: Home {n}\nsteps:\n  - goto: /cart-dialog\n  - expect_text: Welcome\n"
    detail = await run(core, site, scenario.format(n=1), scenario.format(n=2))
    issues = [i for i in core.run_issues(detail["id"])["issues"] if i["title"] == "A dialog is open when the page "
              "loads"]
    assert len(issues) == 1 and issues[0]["severity"] == "info", issues
    assert any(code.startswith("overlay-on-load") for code in notices(detail))


# --- T11. an agent that finds the server, not its tools; saving given scenarios -----------------------------------
def test_the_agent_help_names_the_mcp_address_and_llms_txt():
    assert "/mcp" in AGENT_HELP and "/llms.txt" in AGENT_HELP


async def test_given_scenarios_are_saved_only_when_asked(core, site):
    scenario = "name: Home\nsteps:\n  - goto: /\n"
    text = await delegate_test(core, url=site, scenarios=scenario, unattended=True, wait_seconds=60)
    assert "Scenarios not saved (save_scenarios=true)." in text
    text = await delegate_test(core, url=site, scenarios=scenario, unattended=True, wait_seconds=60,
                               save_scenarios=True)
    assert "Saved 1 scenario to the project" in text
    project = core.projects()[0]
    assert "Home" in [s["name"] for s in core.scenarios(project["id"])]


# --- T12. an APP_URL address keeps its form; delete_project ---------------------------------------------------------
def test_an_app_url_on_the_default_port_keeps_its_form(tmp_path):
    (tmp_path / ".env").write_text("APP_URL=http://localhost\n")
    targets, _summary = rank_targets(tmp_path, [], [], set())
    assert targets and targets[0]["base_url"] == "http://localhost", targets


def test_delete_project_removes_a_project_on_a_wrong_address(settings, db):
    core = LeanQA(settings, db)
    project = core.db.insert("projects", {"name": "shop", "base_url": "http://localhost:8280", "path": ""})
    with TestClient(create_app(core=core), base_url="http://localhost") as client:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "delete_project", "arguments": {"project_id": project["id"]}}}
        reply = client.post("/mcp", json=body, headers=MCP_HEADERS).json()["result"]["content"][0]["text"]
    assert reply.startswith("Deleted"), reply
    with pytest.raises(NotFound):
        core.project(project["id"])


# --- third-party issues are listed apart and not counted ------------------------------------------------------------
async def test_other_origins_issues_come_last_and_are_not_counted(core, site):
    detail = await run(core, site, "name: Home\nsteps:\n  - goto: /\n")
    run_id = detail["id"]
    for origin, severity in (("third_party", "high"), ("own", "low")):
        core.db.insert("issues", {"run_id": run_id, "project_id": detail["project_id"], "kind": "console",
                                  "severity": severity, "title": f"{origin} error", "details": {"origin": origin},
                                  "fingerprint": origin, "created_at": 0.0})
    listed = core.run_issues(run_id)
    assert [i["origin"] for i in listed["issues"]][-1] == "third_party"
    third = next(i for i in listed["issues"] if i["origin"] == "third_party")
    assert third["counted"] is False and "third party" in third["not_counted_because"]
    assert listed["by_origin"] == {"own": 1, "third_party": 1}
    assert run_report(core, run_id, "http://panel")


def test_the_scenario_reference_documents_fresh():
    from leanqa.scenarios.reference import DSL_REFERENCE

    assert "fresh:" in DSL_REFERENCE
    assert parse_scenarios("name: A\nfresh: true\nsteps:\n  - goto: /\n")[0].fresh


# --- T3 (rest). a first failed check names the keys earlier scenarios left ------------------------------------------
# The site's own origin is cleared after every scenario; another origin the run opened (here the same app as
# localhost, while the run's address is 127.0.0.1) keeps what a scenario stored there.
NEXT = "name: Go on\nsteps:\n  - goto: {other}/wizard\n  - click: {{role: button, name: Next}}\n  - expect_text: Step 2\n"
START = "name: Start{fresh}\nsteps:\n  - goto: {other}/wizard\n  - expect_text: Step 1\n"


def other(site: str) -> str:
    return site.replace("127.0.0.1", "localhost")


async def test_a_first_failed_check_names_the_keys_left_by_earlier_scenarios(core, site):
    detail = await run(core, site, NEXT.format(other=other(site)), START.format(other=other(site), fresh=""))
    second = detail["results"][1]
    assert second["status"] == "failed"
    assert "stored key from earlier in this run (wizard_step on localhost:" in second["error"], second["error"]
    assert "fresh: true" in second["error"]
    clean = await run(core, site, NEXT.format(other=other(site)),
                      START.format(other=other(site), fresh="\nfresh: true"))
    assert clean["status"] == "passed", [r["error"] for r in clean["results"]]


async def test_the_sites_own_storage_is_clean_for_the_next_scenario(core, site):
    detail = await run(core, site, NEXT.format(other=""), START.format(other="", fresh=""))
    assert detail["status"] == "passed", [r["error"] for r in detail["results"]]


async def test_a_later_failed_check_has_no_stored_keys_note(core, site):
    later = (f"name: Later\nsteps:\n  - goto: {other(site)}/wizard\n  - expect_text: Step\n"
             "  - expect_text: Step 1\n")
    detail = await run(core, site, NEXT.format(other=other(site)), later)
    assert detail["results"][1]["status"] == "failed"
    assert "stored key" not in detail["results"][1]["error"]


# --- T8 (rest). code newer than the analysis is read again; unread routes are listed ---------------------------------
PLUGIN_HEAD = "<?php\n/*\nPlugin Name: Chat\n*/\n"


class _Ctx:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def log(self, message: str, level: str = "info") -> None:
        self.lines.append(message)


async def test_a_project_whose_code_changed_is_analysed_again(core, tmp_path, site):
    import os
    import time

    (tmp_path / "chat.php").write_text(PLUGIN_HEAD + "register_rest_route('chat/v1', '/session', ['methods' => "
                                       "'POST', 'permission_callback' => '__return_true']);\n")
    project = await core.create_project(path=str(tmp_path), base_url=site, with_outline=False)
    assert project["analysis"]["code_changed_at"] > 0
    ctx = _Ctx()
    assert (await core._reanalyze_if_changed(ctx, project))["id"] == project["id"]  # noqa: SLF001
    assert not ctx.lines  # nothing changed: not read again
    added = tmp_path / "cart.php"
    added.write_text("<?php\nregister_rest_route('chat/v1', '/cart', ['methods' => 'GET']);\n")
    later = time.time() + 60
    os.utime(added, (later, later))
    again = await core._reanalyze_if_changed(ctx, project)  # noqa: SLF001
    assert any("code changed" in line for line in ctx.lines), ctx.lines
    assert "/wp-json/chat/v1/cart" in {r["path"] for r in again["analysis"]["routes"]}
    assert again["base_url"] == site  # the address given is kept


def test_unread_rest_calls_are_kept_and_listed(tmp_path):
    (tmp_path / "chat.php").write_text(PLUGIN_HEAD + "register_rest_route($this->ns(), '/hidden', []);\n")
    analysis = analyze_project(tmp_path, with_outline=False)
    unread = analysis["wordpress"]["unread_rest_routes"]
    assert unread and "ns()" in unread[0], analysis.get("wordpress")
    text = coverage_text({"coverage": {"pages": []}, "api_access": {"routes": 0, "unread": unread,
                                                                    "public": {"/wp-json/chat/v1/cart": "public (by code)"}}})
    assert "could not read (1), not checked" in text and "ns()" in text, text
    assert "/wp-json/chat/v1/cart: public (by code)" in text
