"""Round-14 fixes, from a Laravel + Vue shop, a WordPress shop behind a tunnel and a goal-driven storefront run:
tool examples that the validator refused; wait_for with an address; the sign-in note after a scenario signed in;
a journey in the goal with paths; forms behind a click; counts that match list_issues; state lost on a reload;
a closed drawer taken for an open dialog; a captcha in the middle of a run; incomplete scenarios in the verdict;
the right one of two matching buttons; renamed controls; runs resumed after a restart; idle windows closed;
python -m leanqa; GET /mcp; the guest cart; one project per address; a goal kept to what it asks; sign-in and
form prompts on a public storefront; analytics beacons apart from writes; the answer_permission field name."""

from __future__ import annotations

import importlib.util
import re
import threading
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from leanqa.core import LeanQA
from leanqa.scenarios.model import Scenario
from leanqa.server.app import create_app

ROOT = Path(__file__).parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "round14" / "server.py"
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def served():
    spec = importlib.util.spec_from_file_location("round14_server", FIXTURE)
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


@pytest.fixture
def client(settings, db):
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as test_client:
        yield test_client


def mcp(client: TestClient, method: str, params: dict | None = None) -> dict:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, **({"params": params} if params is not None else {})}
    response = client.post("/mcp", json=body, headers=MCP_HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["result"]


async def run(core: LeanQA, base: str, *texts: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(t) for t in texts], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def steps(detail: dict) -> list[dict]:
    return [s for r in detail["results"] for s in r["steps"]]


# --- 1. Every scenario example LeanQA shows is one it accepts ---------------------------------------------------

def _schema_examples(schema: object) -> list[object]:
    found: list[object] = []
    if isinstance(schema, dict):
        found += schema.get("examples") or []
        for value in schema.values():
            found += _schema_examples(value)
    elif isinstance(schema, list):
        for value in schema:
            found += _schema_examples(value)
    return found


def test_every_scenario_example_in_the_tool_schemas_validates(client):
    from leanqa.mcp.server import parse_scenarios

    tools = mcp(client, "tools/list")["tools"]
    checked = 0
    for item in tools:
        for name, prop in (item.get("inputSchema", {}).get("properties") or {}).items():
            if "scenario" not in name:
                continue
            for example in _schema_examples(prop):
                assert parse_scenarios(example), (item["name"], example)
                checked += 1
    assert checked >= 3


def _fenced_yaml(text: str) -> list[str]:
    return re.findall(r"```ya?ml\n(.*?)```", text, re.S)


@pytest.mark.parametrize("doc", ["README.md", "docs/scenarios.md", "docs/project-file.md"])
def test_every_scenario_in_the_docs_validates(doc):
    from leanqa.mcp.server import parse_scenarios

    blocks = _fenced_yaml((ROOT / doc).read_text())
    validated = 0
    for block in blocks:
        data = yaml.safe_load(block)
        if isinstance(data, dict) and "steps" in data and "name" in data:
            parse_scenarios(block)
            validated += 1
        elif isinstance(data, dict) and isinstance(data.get("scenarios"), list):
            parse_scenarios(data["scenarios"])
            validated += 1
    # Floors, about half of what the docs hold today (README 1 of 1, scenarios 3 validated of 10 blocks, project
    # file 0 validated of 4 blocks): a changed fence or regex that finds nothing would otherwise pass this test.
    found_floor = {"README.md": 1, "docs/scenarios.md": 5, "docs/project-file.md": 2}[doc]
    validated_floor = {"README.md": 1, "docs/scenarios.md": 2, "docs/project-file.md": 0}[doc]
    assert len(blocks) >= found_floor, (doc, len(blocks))
    assert validated >= validated_floor, (doc, validated)


def test_a_fill_with_its_label_outside_target_says_where_it_goes():
    with pytest.raises(ValueError) as caught:
        Scenario.from_yaml("name: a\nsteps:\n  - fill: {label: Email, value: a@b.c}")
    assert "fill needs {target: ..., value: ...}" in str(caught.value)
    assert "move label into target: {target: {label: Email}" in str(caught.value)


# --- 2. wait_for: {url: ...} -------------------------------------------------------------------------------------

def test_wait_for_with_an_address_waits_for_the_address():
    step = Scenario.from_yaml("name: a\nsteps:\n  - wait_for: {url: /dashboard, timeout_ms: 5000}").steps[0]
    assert step.action == "wait_until" and step.value == {"url": "/dashboard", "timeout_ms": 5000}


def test_an_address_in_a_target_points_at_expect_url():
    with pytest.raises(ValueError) as caught:
        Scenario.from_yaml("name: a\nsteps:\n  - click: {url: /x}")
    assert "target key 'url' is not known" in str(caught.value) and "expect_url" in str(caught.value)


# --- 3. A scenario that signs in through a label or text target counts as signed in ------------------------------

def tool(client: TestClient, name: str, **arguments) -> str:
    return mcp(client, "tools/call", {"name": name, "arguments": arguments})["content"][0]["text"]


def test_a_password_filled_by_its_text_counts_as_the_scenario_signing_in(client, site):
    text = tool(client, "test_website", url=site + "/login", unattended=True, secrets={"PW": "pw"}, scenarios=(
        "name: Panel\nsteps:\n  - goto: /login\n  - fill: {target: {label: Email}, value: a@b.c}\n"
        "  - fill: {target: {text: Password}, value: \"${PW}\"}\n  - click: Sign in\n"
        "  - expect_url: /dashboard\n  - goto: /account/1\n  - expect_text: Account page 1\n"))
    assert "Scenarios: 1/1 passed" in text, text
    assert "no account is declared" not in text, text
    run_id = text.split()[1].rstrip(":")
    summary = client.get(f"/api/runs/{run_id}").json()["summary"]
    assert summary["signed_in_by_scenario"] is True, summary


# --- 4. A journey in the goal with paths is planned inside them, or stops with a stub ----------------------------
JOURNEY_GOAL = "add to cart (a delivery dialog must appear first), checkout steps"


def test_a_journey_goal_with_paths_and_no_model_stops_with_a_stub(client, site):
    text = tool(client, "test_website", url=site + "/", goal=JOURNEY_GOAL, paths=["/shop"], follow_links=True)
    assert text.startswith("STATE: needs_agent"), text
    assert "nothing was started" in text and "- goto: /shop" in text, text
    assert "# add to cart" in text and "paths=['/shop']" in text, text
    assert client.get("/api/runs").json() == [] or all(
        r["status"] != "running" for r in client.get("/api/runs").json()), text


def test_a_journey_goal_with_paths_is_planned_inside_them(client, site, monkeypatch):
    from leanqa.scenarios import generator

    asked: dict = {}

    async def plan(router, project, goal, *, paths=None, **_):
        asked["paths"] = paths
        return [Scenario.from_yaml("name: Add to cart\nsteps:\n  - goto: /\n  - expect_text: Home\n")]

    class Router:
        text_enabled = True

    monkeypatch.setattr(generator, "plan_with_ai", plan)
    monkeypatch.setattr(LeanQA, "router", lambda self: Router())
    text = tool(client, "test_website", url=site + "/", goal=JOURNEY_GOAL, paths=["/"], checks=["a11y"])
    assert asked["paths"] == ["/"], asked
    assert "PLAN: 1 journey scenario(s) planned from your goal inside the paths (Add to cart)" in text, text
    run_id = text.split("Run ")[1].split(":")[0]
    names = client.get(f"/api/runs/{run_id}").json()["options"]["scenarios"]
    assert names[0] == "Add to cart" and any(n.startswith("Requested:") for n in names), names
    client.post(f"/api/runs/{run_id}/cancel")


# --- 5. A form in a dialog behind a click is the page's form -----------------------------------------------------

def _forms_reason(client: TestClient, run_id: str, path: str) -> tuple[list, dict]:
    pages = client.get(f"/api/runs/{run_id}").json()["summary"]["coverage"]["pages"]
    page = next(p for p in pages if p["url"].rstrip("/").endswith(path))
    return page["done"], page["skipped"]


def test_a_dialog_form_left_alone_says_why_not_that_the_page_has_none(client, site):
    text = tool(client, "test_website", url=site + "/menu", paths=["/menu"], checks=["clicks", "forms"],
                unattended=True, wait_seconds=120)
    assert "the page has no form" not in text, text
    run_id = text.split()[1].rstrip(":")
    done, skipped = _forms_reason(client, run_id, "/menu")
    assert "Add to cart" in skipped.get("forms", "") and "left alone" in skipped["forms"], (done, skipped)


def test_a_dialog_form_tested_counts_as_the_pages_forms(client, site):
    text = tool(client, "test_website", url=site + "/menu", paths=["/menu"], checks=["clicks", "forms"],
                unattended=True, approve_side_effects=True, wait_seconds=120)
    run_id = text.split()[1].rstrip(":")
    done, skipped = _forms_reason(client, run_id, "/menu")
    assert "forms" in done, (done, skipped, text)


# --- 6 and 26. The headline counts what list_issues lists, groups first ------------------------------------------

async def _seeded(core: LeanQA) -> str:
    project = await core.create_project(base_url="http://127.0.0.1:9")
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: X\nsteps:\n  - wait: 1\n")])
    await core.wait_run(started["id"], timeout=60)
    run_id = started["id"]
    rows = [("medium", "a11y", "Contrast", "a11y:color-contrast", f"/p{n}") for n in range(5)]
    rows += [("low", "a11y", "Scrollable region", "a11y:scrollable-region-focusable", f"/p{n}") for n in range(3)]
    rows += [("high", "network", "HTTP 500: /checkout", "", "/checkout")]
    for severity, kind, title, rule, path in rows:
        core.db.insert("issues", {"run_id": run_id, "project_id": project["id"], "severity": severity, "kind": kind,
                                  "title": title, "url": f"http://127.0.0.1:9{path}", "rule": rule,
                                  "fingerprint": f"{rule or title}|{path}", "details": {}})
    return run_id


async def test_the_headline_puts_groups_first_and_matches_list_issues(core):
    from leanqa.mcp.server import run_report
    from tests.test_reported_fixes import tool as core_tool

    run_id = await _seeded(core)
    report = run_report(core, run_id, "")
    assert "New: 3 groups (9 findings)" in report, report
    grouped = (await core_tool(core, "list_issues", run_id=run_id, new_only=True)).splitlines()
    flat = (await core_tool(core, "list_issues", run_id=run_id, new_only=True, group=False)).splitlines()
    assert len(grouped) == 3 and len(flat) == 9, (grouped, flat)
    assert "[3 groups covering 9 findings; group=false lists each]" in grouped[-1], grouped


# --- 7. reload_keeps: a region that resets on a reload is lost state ---------------------------------------------
RELOAD = """
name: Allergy {where}
steps:
  - goto: /steps/{where}
  - select: {{target: {{label: Allergy}}, value: Peanuts}}
  - click: Next
  - expect_text: "Allergies: Peanuts"
  - reload_keeps: [{{css: "#summary"}}]
"""


async def test_reload_keeps_reports_a_region_that_reset(core, site):
    detail = await run(core, site, RELOAD.format(where="memory"))
    step = steps(detail)[-1]
    assert step["status"] == "failed" and "Nothing yet" in step["error"], step
    issue = next(i for i in detail["issues"] if i["kind"] == "state")
    assert issue["severity"] == "high" and "lost its state on a reload" in issue["title"], issue


async def test_reload_keeps_passes_when_the_state_survives(core, site):
    detail = await run(core, site, RELOAD.format(where="address"))
    assert detail["results"][0]["status"] == "passed", steps(detail)
    assert not [i for i in detail["issues"] if i["kind"] == "state"]


def test_reload_keeps_needs_regions():
    with pytest.raises(ValueError):
        Scenario.from_yaml("name: a\nsteps:\n  - reload_keeps: []")
    step = Scenario.from_yaml("name: a\nsteps:\n  - reload_keeps: {targets: ['#summary'], timeout_ms: 4000}").steps[0]
    assert step.value == {"targets": [{"css": "#summary"}], "timeout_ms": 4000}


# --- 8. A closed drawer is not an open dialog ---------------------------------------------------------------------

@pytest.mark.parametrize("how", ["offscreen", "hidden"])
async def test_a_closed_cart_drawer_is_not_a_dialog_open_on_load(core, site, how):
    detail = await run(core, site, f"name: Home\nsteps:\n  - goto: /drawer/{how}\n  - click: Open chat\n"
                                   "  - expect_text: Cart 0\n")
    assert detail["results"][0]["status"] == "passed", steps(detail)
    assert not [i for i in detail["issues"] if i["kind"] == "overlay"], detail["issues"]
    assert not any("cart is empty" in (s.get("error") or "") + (s.get("note") or "") for s in steps(detail))


# --- 9. A captcha met on the way: the scenarios behind it are not tested, not failed -----------------------------

async def test_a_captcha_on_the_way_skips_the_scenarios_that_need_the_sign_in(core, site):
    admin = "name: Admin {n}\nsteps:\n  - goto: /wp-admin/admin.php?page={n}\n  - expect_text: Settings\n"
    detail = await run(core, site, admin.format(n="one"), admin.format(n="two"),
                       settings={**QUIET, "signin": {"identifier": "admin", "password": "pw"}})
    statuses = [r["status"] for r in detail["results"]]
    assert statuses == ["skipped", "skipped"], [(r["status"], r["error"]) for r in detail["results"]]
    assert all("captcha" in r["error"] for r in detail["results"]), [r["error"] for r in detail["results"]]
    assert not [i for i in detail["issues"] if i["kind"] == "assertion"], detail["issues"]
    assert detail["summary"]["signed_in"] is False


# --- 10. A run with incomplete scenarios is not recorded as passed -----------------------------------------------

async def test_a_run_whose_scenario_ends_unchecked_is_incomplete_not_passed(core, site):
    from leanqa.mcp.server import run_report

    detail = await run(core, site, "name: Looks\nsteps:\n  - goto: /menu\n  - expect_text: Menu\n",
                       "name: Adds\nsteps:\n  - goto: /menu\n  - click: Add to cart\n")
    assert [r["status"] for r in detail["results"]] == ["passed", "incomplete"]
    assert detail["status"] == "incomplete", detail["status"]
    assert detail["summary"]["verdicts"]["scenarios"] == "incomplete"
    report = run_report(core, detail["id"], "")
    assert report.startswith(f"Run {detail['id']}: INCOMPLETE"), report
    assert "1 incomplete (no check after their last action: Adds)" in report, report


def test_a_planned_journey_that_ends_on_a_click_is_left_out():
    from leanqa.scenarios.generator import parse_plan

    plan = parse_plan({"scenarios": [
        {"name": "Ends on a click", "steps": [{"goto": "/"}, {"click": "Add to cart"}]},
        {"name": "Ends on a check", "steps": [{"goto": "/"}, {"click": "Add to cart"}, {"expect_text": "Cart: 1"}]}]})
    assert [s.name for s in plan] == ["Ends on a check"]


# --- 11. The same field is found again in a later scenario after its placeholder changed -------------------------

async def test_a_field_renamed_by_the_app_is_found_again_in_a_later_scenario(core, site):
    first = ("name: Find a product\nsteps:\n  - goto: /chat\n"
             "  - fill: {target: {placeholder: Type your message}, value: hello}\n"
             "  - expect_value: {target: {css: '#msg'}, value: hello}\n")
    second = ("name: Place an order\nsteps:\n  - goto: /chat\n  - click: Place an order\n"
              "  - fill: {target: {placeholder: Type your message}, value: yoga mat}\n"
              "  - expect_value: {target: {css: '#msg'}, value: yoga mat}\n")
    detail = await run(core, site, first, second)
    assert [r["status"] for r in detail["results"]] == ["passed", "passed"], [
        (s["label"], s["status"], s["error"]) for s in steps(detail)]
    fill = steps(detail)[-2]
    assert "the same field as earlier in this run" in (fill.get("note") or ""), fill


# --- 12. Of two same-named buttons, the one where the journey is ------------------------------------------------

async def test_of_two_add_to_cart_buttons_the_one_in_the_chat_just_used_is_clicked(core, site):
    detail = await run(core, site, "name: Order\nsteps:\n  - goto: /product\n"
                                   "  - fill: {target: {label: Message}, value: yoga mat}\n  - click: Send\n"
                                   "  - expect_text: Add it to your cart?\n  - click: Add to cart\n"
                                   "  - expect_text: What is the delivery address?\n")
    assert detail["results"][0]["status"] == "passed", [(s["label"], s["status"], s["error"]) for s in steps(detail)]
    click = steps(detail)[4]
    assert "took the one nearest the last step's element (nth: 1)" in (click.get("note") or ""), click


# --- 13. A renamed control is found by the one word it still shares ---------------------------------------------
CHAT_WITH_US = ("name: Chat\nsteps:\n  - goto: /renamed/{which}\n  - click: {{role: button, name: Chat with us}}\n"
                "  - expect_text: How can we help you today?\n")


async def test_a_renamed_button_is_found_by_the_word_it_still_shares(core, site):
    detail = await run(core, site, CHAT_WITH_US.format(which="one"))
    assert detail["results"][0]["status"] == "passed", [(s["label"], s["status"], s["error"]) for s in steps(detail)]
    assert "sharing the word “chat”" in (steps(detail)[1].get("note") or ""), steps(detail)[1]
    assert [i for i in detail["issues"] if i["kind"] == "locator"], detail["issues"]  # told: update the scenario


async def test_two_controls_sharing_the_word_are_not_guessed_between(core, site):
    detail = await run(core, site, CHAT_WITH_US.format(which="two"))
    assert detail["results"][0]["status"] == "failed", steps(detail)


# --- 14. Runs a stop of the server interrupted run on when it starts again ----------------------------------------

def _interrupted_run(core: LeanQA, project_id: str, *, reason: str, steps_yaml: str = "  - goto: /\n") -> str:
    import time

    plan = [{"id": "", "source": "agent", "name": n,
             "yaml": f"name: {n}\nsteps:\n{steps_yaml}  - expect_text: Home\n"} for n in ("One", "Two")]
    row = core.db.insert("runs", {"project_id": project_id, "status": "interrupted", "reason": reason,
                                  "owner": "1:gone", "options": {"scenarios": ["One", "Two"]}, "plan": plan,
                                  "started_at": time.time() - 30, "finished_at": time.time() - 5})
    core.db.insert("results", {"run_id": row["id"], "name": "One", "status": "passed", "steps": []})
    return row["id"]


async def test_a_run_the_server_stop_interrupted_runs_on_after_the_restart(core, site):
    from leanqa.core import SERVER_STOPPED

    project = await core.create_project(base_url=site, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    stopped = _interrupted_run(core, project["id"], reason=SERVER_STOPPED)
    crashed = _interrupted_run(core, project["id"], reason="LeanQA stopped during this run (its process ended)")
    secret = _interrupted_run(core, project["id"], reason=SERVER_STOPPED,
                              steps_yaml="  - goto: /login\n  - fill: {target: {label: Email}, value: \"${MAIL}\"}\n")
    assert core.resume_after_restart() == [stopped]
    await core.wait_run(stopped, timeout=120)
    detail = core.run_detail(stopped)
    assert detail["status"] == "passed" and sorted(r["name"] for r in detail["results"]) == ["One", "Two"]
    assert core.run(crashed)["status"] == "interrupted" and core.run(secret)["status"] == "interrupted"


def test_health_says_how_many_runs_a_restart_would_interrupt(client):
    assert client.get("/api/health").json()["active_runs"] == 0


def test_python_dash_m_leanqa_runs_the_command():
    import subprocess
    import sys

    done = subprocess.run([sys.executable, "-m", "leanqa", "--help"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "up" in done.stdout, done.stderr


# --- 15. A project's window is closed when no run used it for window_idle_s --------------------------------------

async def test_an_idle_project_window_is_closed_and_opened_again(settings):
    import asyncio

    from leanqa.engine.browser import BrowserManager, extension_available

    if not extension_available():
        pytest.skip("the shared window needs the companion extension")
    shared = settings.model_copy(update={"extension": True, "headless": True, "window_idle_s": 1})
    manager = BrowserManager(shared)
    try:
        first = await manager.open(settings=shared, project_id="idle01", project_name="Shop")
        await first.close()
        assert manager.window("idle01").context is not None  # kept for the next run, at first
        await asyncio.sleep(2.5)
        assert manager.window("idle01").context is None  # idle for window_idle_s: closed
        again = await manager.open(settings=shared, project_id="idle01")
        assert again.context is not None and manager.launches == 2
        await again.close()
    finally:
        await manager.shutdown()


# --- 17. A client that opens GET /mcp as an event stream gets one -----------------------------------------------

def test_get_mcp_with_an_event_stream_accept_gets_a_quiet_stream(settings, db, monkeypatch):
    from leanqa.server import app as app_module

    monkeypatch.setattr(app_module, "MCP_STREAM_S", 0.2)
    monkeypatch.setattr(app_module, "MCP_PING_S", 0.05)
    with TestClient(create_app(core=LeanQA(settings, db)), base_url="http://localhost") as client:
        stream = client.get("/mcp", headers={"accept": "text/event-stream"})
        assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
        assert stream.text.startswith(": LeanQA MCP") and ": ping" in stream.text, stream.text
        plain = client.get("/mcp", headers={"accept": "application/json"})
        assert plain.status_code == 405 and plain.headers["allow"] == "POST"  # R11-7 as before


# --- 18. Routes that only need review are counted apart from leaks ----------------------------------------------

async def test_routes_to_review_are_counted_apart_in_the_rest_access_line(settings, db, tmp_path):
    from leanqa.mcp.server import run_report
    from tests.test_round11_wp import access_run
    from tests.test_round11_wp import wp as wp_fixture

    app = LeanQA(settings, db)
    served = wp_fixture.__wrapped__()  # the round-11 WordPress fixture, started here
    module, url = next(served)
    try:
        detail = await access_run(app, url, tmp_path / "chatomatic", "version: 1\nunattended: true\n")
        access = detail["summary"]["api_access"]
        assert access["review"] >= 1 and access["open"] >= access["review"], access
        report = run_report(app, detail["id"], "")
        assert f"{access['review']} to review (they answer signed out and the public list" in report, report
    finally:
        next(served, None)
        await app.shutdown()


# --- 19. A folder inside another project's folder, at the same address, is that project -------------------------

async def test_a_nested_folder_at_the_same_address_binds_to_the_existing_project(core, tmp_path):
    repo = tmp_path / "wordpress-plugin-chatbox"
    plugin = repo / "chatomatic"
    plugin.mkdir(parents=True)
    sibling = tmp_path / "other-checkout"
    sibling.mkdir()
    url = "https://scale-mills.example"
    first, _ = await core.bind_project(path=str(repo), base_url=url)
    second, note = await core.bind_project(path=str(plugin), base_url=url + "/")
    assert second["id"] == first["id"] and "using that project rather than a second one" in note, note
    third, _ = await core.bind_project(path=str(sibling), base_url=url)
    assert third["id"] != first["id"]  # another checkout keeps its own project (R10-1)


async def test_an_address_with_a_path_is_found_by_its_origin(core):
    project = await core.create_project(base_url="http://127.0.0.1:8099/shop", with_outline=False)
    assert core.find_project_by_url("http://127.0.0.1:8099")["id"] == project["id"]


# --- 20. A goal's journey and the addresses it names are what runs, not "Explore every page" ---------------------
STOREFRONT_GOAL = ("Storefront with the public catalogue flag on while the Go catalogue service is down. Confirm the "
                   "menu page loads dishes, a dish can be opened and added to the cart, and the cart shows it. Report "
                   "any failed network request to /public/v1 or /api/shop/*/live.")


def test_a_storefront_goal_is_a_journey_not_a_site_wide_explore():
    from leanqa.scenarios import generator

    planned, needs_flow = generator.scenarios_for_goal(STOREFRONT_GOAL)
    assert needs_flow and planned == [], [s.name for s in planned]
    assert generator.goal_addresses(STOREFRONT_GOAL) == ["/public/v1", "/api/shop/*/live"]
    stub = generator.journey_stub(STOREFRONT_GOAL, "/shop/catering/menu")
    assert "- expect_no_failures: [/public/v1, /api/shop/*/live]" in stub, stub
    Scenario.from_yaml(stub)


def test_a_goal_that_names_nothing_known_audits_the_start_page_only():
    from leanqa.scenarios import generator

    planned, needs_flow = generator.scenarios_for_goal("the shop for the weekend market")
    assert not needs_flow and [s.name for s in planned] == ["Audit the start page"]
    assert planned[0].steps[0].value["depth"] == 0


def test_a_journey_goal_without_a_model_stops_with_a_stub_of_it(client, site):
    text = tool(client, "test_website", url=site + "/shop/catering/menu", goal=STOREFRONT_GOAL)
    assert text.startswith("STATE: needs_agent"), text
    assert "- goto: /shop/catering/menu" in text and "expect_no_failures: [/public/v1" in text, text
    assert "Explore every page" not in text, text


def test_a_planned_journey_ends_by_watching_the_addresses_the_goal_names(monkeypatch):
    import asyncio

    from leanqa.scenarios import generator

    class Router:
        async def ask_text(self, *args, **kwargs):
            return '{"scenarios": [{"name": "Menu", "steps": [{"goto": "/m"}, {"expect_text": "Menu"}]}]}'

    planned = asyncio.run(generator.plan_with_ai(Router(), {}, STOREFRONT_GOAL))
    assert planned[0].steps[-1].action == "expect_no_failures"
    assert planned[0].steps[-1].value["paths"] == ["/public/v1", "/api/shop/*/live"]


async def test_expect_no_failures_lists_the_failed_answers(core, site):
    detail = await run(core, site, "name: Menu\nsteps:\n  - goto: /shop/catering/menu\n  - expect_text: No dishes yet\n"
                                   "  - expect_no_failures: [/public/v1, /api/shop/*/live]\n")
    step = steps(detail)[-1]
    assert step["status"] == "failed", step
    assert "/public/v1/dishes answered 503" in step["error"], step


async def test_expect_no_failures_passes_when_the_addresses_answer(core, site):
    detail = await run(core, site, "name: Open\nsteps:\n  - goto: /shop/open\n  - expect_text: Open\n"
                                   "  - expect_no_failures: [/api/shop/*/live]\n")
    step = steps(detail)[-1]
    assert step["status"] == "passed" and "none failed" in step["note"], step


# --- 21. A public storefront goal does not ask for an account ----------------------------------------------------

async def test_a_public_goal_run_leaves_a_sign_in_page_alone(core, site):
    detail = await run(core, site, "name: Shop\nsteps:\n  - crawl: {start: [/account/1], max_pages: 2, depth: 0}\n",
                       options={"goal": "Confirm the menu page loads dishes"})
    codes = {n["code"] for n in detail["summary"].get("notices") or []}
    assert "signin-not-needed" in codes, codes
    assert detail["status"] != "waiting_signin"


def test_a_goal_that_mentions_signing_in_still_asks():
    from leanqa.engine import auth
    from leanqa.engine.context import RunContext

    ctx = RunContext.__new__(RunContext)
    ctx.options, ctx.spec, ctx.start_public = {"goal": "log in as admin and edit a product"}, None, True
    assert auth._public_goal(ctx, "/login") is False


# --- 22/23. A read-only goal asks no form permission and sends no data -------------------------------------------

def _writes(detail: dict) -> dict:
    return detail["summary"].get("writes") or {}


async def test_a_read_only_goal_clicks_no_chat_and_counts_beacons_apart(core, site):
    detail = await run(core, site, "name: Shop\nsteps:\n  - crawl: {start: [/widget], max_pages: 1, depth: 0, "
                                   "interact: true}\n", options={"goal": "Confirm the shop page shows the soup"})
    writes = _writes(detail)
    paths = {w["path"] for w in writes.get("items") or [] if not w.get("beacon")}
    assert "/wp-json/chat/v1/start" not in paths, writes
    assert writes.get("beacons", 0) >= 2, writes
    assert detail["status"] not in ("waiting_permission", "waiting"), detail["status"]


def test_a_read_only_goal_is_told_apart_from_one_about_forms():
    from leanqa.engine.checks import forms
    from leanqa.engine.context import RunContext

    ctx = RunContext.__new__(RunContext)
    ctx.options = {"goal": "Confirm the menu page loads dishes and the cart shows it"}
    assert forms.read_only_goal(ctx)
    ctx.options = {"goal": "check the contact form rejects a bad email"}
    assert not forms.read_only_goal(ctx)


def test_the_writes_line_leaves_beacons_out_of_data_changes():
    from leanqa.mcp.server import _run_facts

    lines = [line for line in _run_facts({"writes": {"total": 3, "signin": 0, "beacons": 2, "public": 1, "grouped": [
        {"method": "POST", "path": "/trail", "count": 2, "beacon": True},
        {"method": "POST", "path": "/api/note", "count": 1}]}}) if line.startswith("Writes")]
    assert lines == ["Writes: 1 request that may change data (POST /api/note), 1 of them sent by a signed-out "
                     "visitor (public); and 2 analytics beacons; all in summary.writes."], lines


# --- 24/25. answer_permission takes request_id, and a lost answer is said -----------------------------------------

def test_answer_permission_names_its_field_when_none_is_given(client):
    text = tool(client, "answer_permission", allow=False)
    assert text.startswith("Nothing recorded") and "permission_id='<id>'" in text, text


def test_answer_permission_takes_request_id_for_the_id(client):
    text = tool(client, "answer_permission", request_id="nope123", allow=False)
    assert "PERMISSION #nope123" in text and "needs permission_id" not in text, text  # looked up, not refused


def test_a_request_shown_again_says_the_last_answer_was_not_recorded(core):
    from leanqa.mcp.server import _still_unanswered

    call = "answer_permission(permission_id='p1', allow=true|false)"
    assert _still_unanswered(core, "p1", call) == []
    again = _still_unanswered(core, "p1", call)
    assert again and "your last answer was not recorded" in again[0] and call in again[0], again
