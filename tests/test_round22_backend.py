"""Round 22, backend checks: OpenAPI answer validation, GraphQL, the endpoint table and error rate, WebSockets."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from leanqa.core import LeanQA
from leanqa.engine.checks import api, realtime
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round22" / "backend_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 5000}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round22_backend_server", FIXTURE)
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


def visit(path: str) -> str:
    return f"name: Backend\nsteps:\n  - goto: {path}\n  - expect_text: finished\n  - wait: 700\n"


def lines(core: LeanQA, detail: dict) -> list[str]:
    return [e.get("message", "") for e in core.db.run_events(detail["id"])]


def found(detail: dict, title: str) -> list[dict]:
    return [i for i in detail["issues"] if i["title"].startswith(title)]


SCHEMA_TITLE = "API answer does not match its OpenAPI schema"
GRAPHQL_TITLE = "GraphQL reports an error with HTTP 200"
INTROSPECTION_TITLE = "GraphQL introspection is open"
RATE_TITLE = "API endpoint fails in many calls"


# --- OpenAPI answers ---------------------------------------------------------------------------------------------
async def test_an_answer_with_a_wrong_field_type_is_one_issue_naming_the_fields(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/schema"))
    [issue] = found(detail, SCHEMA_TITLE)
    assert issue["title"].endswith("GET /api/items/{id}"), issue["title"]
    assert issue["kind"] == "network" and issue["severity"] == api.SCHEMA_SEVERITY
    assert "$.id: expected integer, got string" in issue["description"], issue["description"]
    assert "$.tags[1]: expected string, got integer" in issue["description"], issue["description"]
    assert "7" not in issue["description"].split("First wrong fields:")[1]  # no value from the answer is repeated
    assert issue["details"]["status"] == 200 and issue["details"]["path"] == "/api/items/{id}"


async def test_correct_undocumented_and_not_json_answers_are_not_schema_findings(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/schema"))
    titles = [i["title"] for i in found(detail, SCHEMA_TITLE)]
    assert titles == [f"{SCHEMA_TITLE}: GET /api/items/{{id}}"], titles  # not /api/users, not /api/health
    log = lines(core, detail)
    assert any("GET /api/users HTTP 200: 1 answer(s) match the schema" in m for m in log), log  # nullable, extra field
    assert any("GET /api/items/{id}" in m and "HTTP 404" in m and "not checked" in m for m in log), log
    assert not any("/api/health" in m and "break the schema" in m for m in log), log


async def test_without_a_description_nothing_is_checked_and_the_log_says_so(core, site):
    module, base = site
    module.STATE["openapi"] = False
    detail = await run(core, base, visit("/page/schema"))
    assert found(detail, SCHEMA_TITLE) == []
    assert any("no OpenAPI description found" in m for m in lines(core, detail))


def _spec(paths: dict, components: dict | None = None, version: str = "3.0.3") -> dict:
    return {"openapi": version, "info": {}, "paths": paths, "components": components or {}}


def _check(spec: dict, method: str, path: str, status: int, data) -> list[str] | None:
    """The wrong fields of one answer, or None when the description gives no schema for it."""
    operation = api._find_operation(api._operations(spec), method, path)
    if operation is None:
        return None
    schema = api._answer_schema(spec, operation[2], status)
    return None if schema is None else api.schema_errors(api._shared_schemas(spec), schema, data)


def _json_response(schema: dict) -> dict:
    return {"description": "x", "content": {"application/json": {"schema": schema}}}


def test_references_templates_ranges_and_nullable_are_resolved():
    spec = _spec(
        {"/items/{id}": {"get": {"responses": {"200": {"$ref": "#/components/responses/Item"},
                                               "4XX": _json_response({"type": "object", "required": ["message"]})}}},
         "/items/me": {"get": {"responses": {"200": _json_response({"type": "string"})}}}},
        {"responses": {"Item": _json_response({"$ref": "#/components/schemas/Item"})},
         "schemas": {"Item": {"type": "object", "required": ["id"], "properties": {
             "id": {"type": "integer"}, "owner": {"$ref": "#/components/schemas/Owner"},
             "note": {"type": "string", "nullable": True}}},
             "Owner": {"type": "object", "properties": {"age": {"type": "integer", "minimum": 0}}}}})
    assert _check(spec, "GET", "/items/5", 200, {"id": 5, "note": None, "owner": {"age": 3}}) == []
    assert _check(spec, "GET", "/items/5", 200, {"id": 5, "note": 4}) == ["$.note: matches none of the allowed shapes"]
    assert _check(spec, "GET", "/items/5", 200, {"id": 5, "owner": {"age": "x"}}) == [
        "$.owner.age: expected integer, got string"]
    assert _check(spec, "GET", "/items/5", 200, {}) == ["$.id: required field is missing"]
    assert _check(spec, "GET", "/items/5", 404, {"message": "gone"}) == []  # 4XX range
    assert _check(spec, "GET", "/items/5", 404, {}) == ["$.message: required field is missing"]
    assert _check(spec, "GET", "/items/me", 200, "me") == []  # the literal path wins over /items/{id}
    assert _check(spec, "GET", "/items/5", 500, {}) is None  # a status the description does not list
    assert _check(spec, "DELETE", "/items/5", 200, {}) is None
    assert _check(spec, "GET", "/other", 200, {}) is None


def test_a_property_named_like_a_keyword_is_a_name_and_openapi_31_is_left_alone():
    schema = {"type": "object", "properties": {"nullable": {"type": "boolean"}, "type": {"type": "string"}}}
    spec = _spec({"/x": {"get": {"responses": {"200": _json_response(schema)}}}})
    assert _check(spec, "GET", "/x", 200, {"nullable": True, "type": "a"}) == []
    assert _check(spec, "GET", "/x", 200, {"nullable": "yes"}) == ["$.nullable: expected boolean, got string"]
    modern = _spec({"/x": {"get": {"responses": {"200": _json_response({"type": ["string", "null"]})}}}},
                   version="3.1.0")
    assert _check(modern, "GET", "/x", 200, None) == []
    assert _check(modern, "GET", "/x", 200, 4) == ["$: expected string or null, got integer"]


def test_a_reference_that_does_not_resolve_raises_so_the_endpoint_is_skipped():
    spec = _spec({"/x": {"get": {"responses": {"200": _json_response({"$ref": "https://example.test/s.json"})}}}})
    with pytest.raises(Exception):  # noqa: B017 - any failure to apply the schema; the caller logs and skips
        _check(spec, "GET", "/x", 200, {})


def test_a_server_prefix_is_part_of_the_documented_path():
    spec = _spec({"/items": {"get": {"responses": {"200": _json_response({"type": "array"})}}}})
    spec["servers"] = [{"url": "https://example.test/v2"}]
    assert _check(spec, "GET", "/v2/items", 200, {}) == ["$: expected array, got object"]
    assert _check(spec, "GET", "/items", 200, {}) is None


# --- GraphQL -----------------------------------------------------------------------------------------------------
async def test_a_graphql_error_with_http_200_is_filed_and_a_clean_query_and_a_search_box_are_not(core, site):
    module, base = site
    detail = await run(core, base, visit("/page/graphql"))
    [issue] = found(detail, GRAPHQL_TITLE)
    assert "Broken" in issue["description"] and "Cannot query field" in issue["description"]
    assert issue["severity"] == api.GRAPHQL_ERROR_SEVERITY
    assert issue["details"]["operation"] == "Broken"
    assert not any("/api/search" in i["title"] and "GraphQL" in i["title"] for i in detail["issues"])
    assert found(detail, GRAPHQL_TITLE)[0]["details"]["status"] == 200


async def test_introspection_is_one_get_and_information_only_on_this_machine(core, site):
    module, base = site
    detail = await run(core, base, visit("/page/graphql"))
    [issue] = found(detail, INTROSPECTION_TITLE)
    assert issue["kind"] == "security" and issue["severity"] == "info"
    asks = [e for e in module.requests_to("/graphql") if "__schema" in e["path"]]
    assert [e["method"] for e in asks] == ["GET"], asks  # one question, a read, no POST of ours
    assert len([e for e in module.requests_to("/graphql") if e["method"] == "POST"]) == 2  # the page's own


async def test_closed_introspection_is_not_an_issue(core, site):
    module, base = site
    module.STATE["introspection"] = False
    detail = await run(core, base, visit("/page/graphql"))
    assert found(detail, INTROSPECTION_TITLE) == []
    assert any("without a schema: closed" in m for m in lines(core, detail))


async def test_an_endpoint_that_only_answers_post_is_not_asked_by_post_unless_side_effects_are_approved(core, site):
    module, base = site
    detail = await run(core, base, visit("/page/graphql-post"))
    assert found(detail, INTROSPECTION_TITLE) == []
    assert [e["method"] for e in module.requests_to("/v2/graphql") if "__schema" in e["path"]] == ["GET"]
    assert len([e for e in module.requests_to("/v2/graphql") if e["method"] == "POST"]) == 1  # the page's own call
    assert any("not sent as POST: side effects were not approved" in m for m in lines(core, detail))

    module.reset()
    detail = await run(core, base, visit("/page/graphql-post"), options={"auto_approve": True})
    assert len([e for e in module.requests_to("/v2/graphql") if e["method"] == "POST"]) == 2
    [issue] = found(detail, INTROSPECTION_TITLE)
    assert issue["details"]["via"] == "POST"


def test_a_host_the_public_can_reach_is_low_and_this_machine_or_a_private_network_is_info():
    for host in ("localhost", "127.0.0.1", "10.0.3.4", "192.168.1.9", "app.test", "shop.local", "web", "[::1]"):
        assert api._local_host(host), host
    for host in ("shop.example.com", "8.8.8.8", "api.acme.io"):
        assert not api._local_host(host), host
    assert api.INTROSPECTION_SEVERITY == {"public": "low", "local": "info"}


def test_a_search_box_with_a_query_word_is_not_graphql():
    def call(method: str, url: str, body: str | None):
        return SimpleNamespace(method=method, url=url, post_data=body)

    assert api._is_graphql(call("POST", "http://x/api", '{"query": "query Q { a }"}'), "http://x/api")
    assert api._is_graphql(call("POST", "http://x/graphql", "{}"), "http://x/graphql")
    assert api._is_graphql(call("GET", "http://x/api?query=%7Ba%7D", None), "http://x/api?query=%7Ba%7D")
    assert not api._is_graphql(call("POST", "http://x/api/search", '{"query": "shoes"}'), "http://x/api/search")
    assert not api._is_graphql(call("POST", "http://x/api/search", "a=b"), "http://x/api/search")
    assert api._operation_name(call("POST", "http://x/g", '{"query": "mutation Save { s }"}')) == "Save"
    assert api._operation_name(call("POST", "http://x/g", '{"query": "{ viewer { id } }"}')) == "viewer"


# --- endpoint table and error rate -------------------------------------------------------------------------------
async def test_an_endpoint_that_fails_in_half_its_calls_is_filed_and_look_alikes_are_not(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/flaky"))
    [issue] = found(detail, RATE_TITLE)
    assert issue["title"].endswith("GET /api/flaky"), issue["title"]
    assert issue["severity"] == "medium"  # 4 of 8 calls: 50%
    assert issue["details"]["calls"] == 8 and issue["details"]["errors_5xx"] == 4
    assert str(api.ERROR_RATE_MIN_CALLS) in issue["description"]
    log = lines(core, detail)
    assert any("GET /api/steady answered a server error in 1 of 8 calls" in m and "not filed" in m for m in log), log
    assert any("GET /api/rare answered a server error in 2 of 3 calls: too few calls" in m for m in log), log
    assert not any("/api/missing" in i["title"] and i["title"].startswith(RATE_TITLE) for i in detail["issues"])


async def test_the_summary_has_a_table_of_calls_errors_and_timings(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/flaky"))
    table = {row["endpoint"]: row for row in detail["summary"]["api"]["endpoint_table"]}
    flaky = table["GET /api/flaky"]
    assert flaky["count"] == 8 and flaky["errors_5xx"] == 4 and flaky["errors_4xx"] == 0
    assert 0 < flaky["p50_ms"] <= flaky["p95_ms"]  # the endpoint sleeps 20 ms
    missing = table["GET /api/missing/{id}"]
    assert missing["count"] == 6 and missing["errors_4xx"] == 6 and missing["errors_5xx"] == 0
    assert len(table) <= api.TABLE_ROWS


def test_the_table_keeps_the_slowest_twenty_and_a_stable_order():
    ctx = SimpleNamespace(log=lambda *a, **k: None)
    watch = api.ApiChecks(ctx)
    for n in range(30):
        watch.endpoints[f"GET h/api/e{n:02d}"] = {"method": "GET", "count": 2, "errors_5xx": 0, "errors_4xx": 0,
                                                  "times": [n, n + 1]}
    watch.endpoints["GET h/api/never"] = {"method": "GET", "count": 0}
    rows = watch.table()
    assert len(rows) == api.TABLE_ROWS and rows[0]["endpoint"] == "GET /api/e29" and rows[0]["p95_ms"] == 30
    assert all("never" not in r["endpoint"] for r in rows)


# --- WebSockets --------------------------------------------------------------------------------------------------
def _sockets(detail: dict) -> list[dict]:
    return [i for i in detail["issues"] if i["title"].startswith("WebSocket")]


async def test_a_socket_closed_with_an_internal_error_is_filed_with_its_code(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/socket/abnormal"))
    [issue] = _sockets(detail)
    assert issue["title"].startswith("WebSocket closes abnormally") and issue["details"]["close_code"] == 1011
    assert issue["severity"] == realtime.CLOSE_SEVERITY[1011]


async def test_a_connection_dropped_without_a_close_frame_is_filed(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/socket/dropped"))
    [issue] = _sockets(detail)
    assert issue["details"]["close_code"] == 1006 and issue["severity"] == realtime.CLOSE_DEFAULT_SEVERITY


async def test_a_refused_handshake_is_one_connection_issue_not_two(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/socket/refused"))
    [issue] = _sockets(detail)
    assert issue["title"].startswith("WebSocket cannot connect") and issue["severity"] == realtime.CONNECT_SEVERITY


async def test_an_error_frame_is_filed_and_a_clean_socket_with_error_words_is_not(core, site):
    _, base = site
    detail = await run(core, base, visit("/page/socket/errors"))
    [issue] = _sockets(detail)
    assert issue["title"].startswith("WebSocket sends an error message") and "token expired" in issue["description"]
    detail = await run(core, base, visit("/page/socket/clean"))
    assert _sockets(detail) == []
    assert any("closed with code 1000: normal" in m for m in lines(core, detail))


def test_which_frames_are_errors():
    assert realtime.error_frame('{"type": "error", "message": "bad token"}') == "bad token"
    assert realtime.error_frame('{"event": "Error", "detail": "x"}') == "x"
    assert realtime.error_frame('{"error": "rate limited"}') == "rate limited"
    assert realtime.error_frame('{"errors": [{"message": "nope"}]}') == "nope"
    for quiet in ('{"type": "tick"}', '{"error": null, "errors": []}', '{"error": false}', "error: text frame",
                  '{"type": "message", "text": "an error happened elsewhere"}', "[1, 2]", "{broken", b"\x00\x01", None):
        assert realtime.error_frame(quiet) is None, quiet


def test_only_the_apps_own_host_is_judged():
    watch = realtime.RealtimeWatch.__new__(realtime.RealtimeWatch)
    watch.ctx = SimpleNamespace(base_url="http://127.0.0.1:8000")
    assert watch.own("ws://127.0.0.1:9000/live") and watch.own("ws://localhost:9000/live")
    assert not watch.own("wss://push.vendor.example/ws") and not watch.own("ws:///x")
    abnormal = set(realtime.ABNORMAL)
    assert not abnormal & {1000, 1001, 1005} and {1006, 1011} <= abnormal
