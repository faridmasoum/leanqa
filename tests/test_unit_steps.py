"""Direct tests of engine.steps: ``${name}`` values, the JSON helpers, the request step (against a tiny local
server), shell command steps and the Stripe test-payment guards."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest

from leanqa.engine import steps
from leanqa.engine.context import RunContext
from leanqa.secrets import MissingSecret, Secrets

BASE = "http://127.0.0.1:9"


def make_ctx(settings, db, *, base=BASE, project=None, ask=None, role="") -> RunContext:
    events: list[dict] = []

    async def always(kind: str, question: str) -> bool:
        return True

    ctx = RunContext(run_id="r1", project={"id": "p1", "base_url": base, **(project or {})}, settings=settings, db=db,
                     emit=events.append, ask_permission=ask or always)  # type: ignore[arg-type]
    ctx.role = role
    ctx.events_seen = events  # type: ignore[attr-defined]
    return ctx


def secret_word() -> str:
    return "-".join(["maple7", "river", "lantern"])  # made up at runtime


# --- ${name} values -------------------------------------------------------------------------------------------------
def test_a_saved_value_alone_keeps_its_type(settings, db):
    ctx = make_ctx(settings, db)
    ctx.variables.update({"id": 42, "ok": True, "zero": 0, "nothing": None, "items": [1, 2]})
    assert steps.expand(ctx, "${id}") == 42
    assert steps.expand(ctx, "${ok}") is True
    assert steps.expand(ctx, "${zero}") == 0
    assert steps.expand(ctx, "${nothing}") is None
    assert steps.expand(ctx, "${items}") == [1, 2]


def test_a_saved_value_inside_text_is_written_as_text(settings, db):
    ctx = make_ctx(settings, db)
    ctx.variables.update({"id": 7, "slug": "blue-shoes"})
    assert steps.expand(ctx, "/orders/${id}/items/${slug}?n=${id}") == "/orders/7/items/blue-shoes?n=7"


def test_values_are_filled_in_inside_dicts_and_lists_and_other_types_pass_through(settings, db):
    ctx = make_ctx(settings, db)
    ctx.variables["id"] = 5
    value = {"a": ["${id}", {"b": "x-${id}"}], "n": 3, "flag": False, "none": None, "plain": "no reference"}
    assert steps.expand(ctx, value) == {"a": [5, {"b": "x-5"}], "n": 3, "flag": False, "none": None,
                                        "plain": "no reference"}
    assert steps.expand(ctx, 12.5) == 12.5
    assert value["a"][0] == "${id}"  # the scenario's own data is not changed


def test_a_name_that_is_not_saved_is_taken_from_the_secrets_and_registered_for_redaction(settings, db):
    ctx = make_ctx(settings, db)
    word = secret_word()
    ctx.secret_store = Secrets(given={"QA_PASSWORD": word}, on_use=ctx.add_secret)
    ctx.variables["id"] = 9
    assert steps.expand(ctx, "user-${id}:${QA_PASSWORD}") == f"user-9:{word}"
    assert word in ctx.secrets
    assert ctx.redact(f"typed {word}") == "typed ••••"


def test_a_saved_value_wins_over_a_secret_of_the_same_name(settings, db):
    ctx = make_ctx(settings, db)
    ctx.secret_store = Secrets(given={"TOKEN_X": "from-secret"}, on_use=ctx.add_secret)
    ctx.variables["TOKEN_X"] = "from-answer"
    assert steps.expand(ctx, "${TOKEN_X}") == "from-answer"
    assert ctx.secrets == set()


def test_a_name_nobody_provides_says_where_to_put_it(settings, db):
    ctx = make_ctx(settings, db)
    ctx.secret_store = Secrets(given={})
    with pytest.raises(MissingSecret) as caught:
        steps.expand(ctx, "Bearer ${LEANQA_UNIT_TEST_UNSET_NAME}")
    assert "${LEANQA_UNIT_TEST_UNSET_NAME} is not set" in str(caught.value)


def test_text_that_only_looks_like_a_reference_is_left_alone(settings, db):
    ctx = make_ctx(settings, db)
    assert steps.expand(ctx, "cost: ${1st} and ${} and $ {x} and {x}") == "cost: ${1st} and ${} and $ {x} and {x}"


def test_an_authenticator_code_is_made_from_the_named_secret(settings, db):
    ctx = make_ctx(settings, db)
    seed = "".join(["JBSWY3DP", "EHPK3PXP"])  # a made-up base32 secret, built at runtime
    ctx.secret_store = Secrets(given={"QA_TOTP": seed}, on_use=ctx.add_secret)
    value = steps.expand(ctx, "otp=${totp:QA_TOTP}&x=1")
    assert re.fullmatch(r"otp=\d{6}&x=1", value)
    code = value.split("=")[1].split("&")[0]
    assert code in ctx.secrets and seed in ctx.secrets
    logs = [e["message"] for e in ctx.events_seen if e.get("type") == "log"]  # type: ignore[attr-defined]
    assert logs == ["${totp:QA_TOTP}: made the current authenticator code"]
    assert code not in str(ctx.events_seen)  # type: ignore[attr-defined]


def test_an_authenticator_code_without_its_secret_is_a_missing_secret(settings, db):
    ctx = make_ctx(settings, db)
    ctx.secret_store = Secrets(given={})
    with pytest.raises(MissingSecret):
        steps.expand(ctx, "${totp:LEANQA_UNIT_TEST_NO_SEED}")


# --- json_path ----------------------------------------------------------------------------------------------------
DATA = {"id": 7, "name": "Ada", "my-key": 1, "a b": {"c": 2}, "a.b": 3, "gone": None,
        "items": [{"id": 10, "tags": ["x", "y"]}, {"id": 11}], "matrix": [[1, 2], [3, 4]]}


@pytest.mark.parametrize("path, expected", [
    ("$", DATA),
    ("$.id", 7),
    ("$.gone", None),
    ("$.my-key", 1),
    ("$.items[0].id", 10),
    ("$.items[1].id", 11),
    ("$.items[0].tags[1]", "y"),
    ("$['a b'].c", 2),
    ("$['a.b']", 3),
    ("$['items'][0]['id']", 10),
    ("$.matrix[1][0]", 3),
])
def test_a_json_path_finds_the_value(path, expected):
    assert steps.json_path(DATA, path) == expected


@pytest.mark.parametrize("path", [
    "id", "", "$.nope", "$.items[2]", "$.items[0].nope", "$.id.deeper", "$.items.id", "$['missing']", "$.name[0]",
    "$.items[0][0]",
])
def test_a_json_path_that_is_not_there_raises_key_error(path):
    with pytest.raises(KeyError):
        steps.json_path(DATA, path)


def test_an_index_into_a_list_that_is_a_dict_value_of_the_same_name_is_not_confused():
    assert steps.json_path({"a": {"0": "zero"}}, "$.a['0']") == "zero"
    with pytest.raises(KeyError):
        steps.json_path({"a": {"0": "zero"}}, "$.a[0]")


@pytest.mark.parametrize("path", ["$foo", "$.items[-1]", "$.2fa"])
def test_a_json_path_with_a_part_that_cannot_be_read_is_an_error_not_the_whole_document(path):
    # "$.items[-1]" returns the whole list and "$foo" the whole document today: a save: would store the wrong value
    with pytest.raises(KeyError):
        steps.json_path({"items": [1, 2], "foo": 1, "2fa": 2}, path)


# --- json_mismatch ---------------------------------------------------------------------------------------------------
def test_an_object_matches_when_it_holds_the_keys_asked_for():
    assert steps.json_mismatch({"a": 1}, {"a": 1, "b": 2}) == ""
    assert steps.json_mismatch({}, {"anything": 1}) == ""
    assert steps.json_mismatch({"a": {"b": [1]}}, {"a": {"b": [1, 2], "c": 0}}) == ""


def test_a_missing_key_is_named_with_its_path():
    assert steps.json_mismatch({"a": {"b": 1}}, {"a": {}}) == "$.a.b is missing"
    assert steps.json_mismatch({"x": 1}, {"y": 1}) == "$.x is missing"


def test_a_wrong_value_says_what_it_is_and_what_was_expected():
    assert steps.json_mismatch({"a": {"b": 2}}, {"a": {"b": 3}}) == "$.a.b is 3, expected 2"
    assert steps.json_mismatch({"name": "Ada"}, {"name": "Bob"}) == "$.name is “Bob”, expected “Ada”"
    assert steps.json_mismatch("x", None) == "$ is null, expected “x”"


def test_a_value_of_the_wrong_shape_is_named():
    assert steps.json_mismatch({"a": 1}, [1]) == "$ is [1], not an object"
    assert steps.json_mismatch({"a": {"b": 1}}, {"a": "text"}) == "$.a is “text”, not an object"
    assert steps.json_mismatch([1], {"a": 1}) == '$ is {"a": 1}, not a list'


def test_a_list_matches_when_every_expected_item_is_somewhere_in_it():
    assert steps.json_mismatch([3, 1], [1, 2, 3]) == ""
    assert steps.json_mismatch([], [1]) == ""
    assert steps.json_mismatch([{"id": 2}], [{"id": 1}, {"id": 2, "x": 0}]) == ""
    assert steps.json_mismatch({"ids": [2]}, {"ids": [1, 2]}) == ""


def test_a_list_missing_an_expected_item_names_that_item():
    assert steps.json_mismatch([4], [1, 2]) == "$ has no item like 4 (expected item 0)"
    assert steps.json_mismatch({"rows": [{"id": 1}, {"id": 9}]}, {"rows": [{"id": 1}]}) == \
        '$.rows has no item like {"id": 9} (expected item 1)'


def test_a_number_equals_the_same_number_written_as_text_but_a_boolean_does_not():
    assert steps.json_mismatch(2, "2") == ""
    assert steps.json_mismatch("2", 2) == ""
    assert steps.json_mismatch(2, 2.0) == ""
    assert steps.json_mismatch(True, "true") == "$ is “true”, expected true"
    assert steps.json_mismatch("true", True) == "$ is true, expected “true”"
    assert steps.json_mismatch("02", 2) == "$ is 2, expected “02”"


def test_a_boolean_is_not_equal_to_the_number_one_or_zero():
    assert steps.json_mismatch(True, 1) == "$ is 1, expected true"
    assert steps.json_mismatch(False, 0) == "$ is 0, expected false"
    assert steps.json_mismatch(1, True) == "$ is true, expected 1"


def test_long_values_are_shortened_in_messages_and_unicode_is_kept():
    assert steps._show("a" * 100) == "“" + "a" * 78 + "…"
    assert len(steps._show(list(range(100)))) == 80
    assert steps._show({"é": "ü"}) == '{"é": "ü"}'
    assert steps._show("short") == "“short”"
    assert steps._show(None) == "null"


# --- the request step -----------------------------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    calls: dict[str, int] = {}

    def log_message(self, *args: Any) -> None:
        return None

    def _send(self, status: int, body: str, kind: str = "application/json") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self) -> None:
        path, _, query = self.path.partition("?")
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        key = query.partition("key=")[2] or "-"
        if path == "/ok":
            self._send(200, json.dumps({"id": 7, "name": "Ada", "tags": ["a", "b"], "nested": {"x": 1}}))
        elif path == "/echo":
            self._send(200, json.dumps({"method": self.command, "body": body,
                                        "headers": {k.lower(): v for k, v in self.headers.items()}}))
        elif path == "/missing":
            self._send(404, "not   found\n here", "text/plain")
        elif path == "/boom":
            self._send(500, "<h1>" + "Oops " * 100 + "</h1>", "text/html")
        elif path == "/limited":
            self._send(429, "slow   down", "text/plain")
        elif path == "/empty":
            self._send(200, "", "text/plain")
        elif path == "/flaky":  # 404 twice, then 200
            self.calls[key] = self.calls.get(key, 0) + 1
            self._send(200 if self.calls[key] >= 3 else 404, json.dumps({"n": self.calls[key]}))
        elif path == "/state":  # {"ready": false} twice, then true
            self.calls[key] = self.calls.get(key, 0) + 1
            self._send(200, json.dumps({"ready": self.calls[key] >= 3}))
        else:
            self._send(404, "unknown", "text/plain")

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _handle


@pytest.fixture(scope="module")
def app():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
def web(app, settings, db):
    return make_ctx(settings, db, base=app)


async def send(ctx: RunContext, **spec: Any) -> str:
    spec.setdefault("as", "anonymous")
    return await steps.request_step(None, ctx, spec)  # type: ignore[arg-type]


async def test_a_get_request_that_answers_200_passes_and_says_so(web, app):
    note = await send(web, path="/ok")
    assert note == "GET /ok → HTTP 200 (signed out)"
    assert web.last_status == 200


async def test_the_method_is_post_when_a_body_is_given_and_is_written_in_capitals(web):
    sent = json.loads((await _echo(web, json={"a": 1}))[0])
    assert sent["method"] == "POST" and json.loads(sent["body"]) == {"a": 1}
    sent = json.loads((await _echo(web, form={"a": "1", "b": "x y"}))[0])
    assert sent["method"] == "POST" and sent["body"] == "a=1&b=x+y"
    assert json.loads((await _echo(web))[0])["method"] == "GET"
    assert json.loads((await _echo(web, method="delete"))[0])["method"] == "DELETE"
    assert json.loads((await _echo(web, method="put", json={"a": 1}))[0])["method"] == "PUT"


async def _echo(ctx: RunContext, **spec: Any) -> tuple[str]:
    spec.update({"path": "/echo", "save": {"seen": "$"}})
    await send(ctx, **spec)
    return (json.dumps(ctx.variables["seen"]),)


async def test_an_error_status_that_was_not_expected_fails_with_the_start_of_the_answer(web, app):
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/missing")
    assert str(caught.value) == (f"GET {app}/missing (signed out) answered HTTP 404: not found here. "
                                 "If that is the expected answer, add expect_status")
    assert type(caught.value) is steps.StepError


async def test_a_long_error_answer_is_cut_to_200_characters(web):
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/boom")
    excerpt = str(caught.value).split("HTTP 500: ")[1].split(". If that")[0]
    assert len(excerpt) == 200 and excerpt.startswith("<h1>Oops Oops")


async def test_an_expected_error_status_passes_and_a_different_one_names_the_expected_list(web, app):
    assert await send(web, path="/missing", expect_status=404) == "GET /missing → HTTP 404 (signed out)"
    assert await send(web, path="/missing", expect_status=[403, "404"]) == "GET /missing → HTTP 404 (signed out)"
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/ok", expect_status=[201, 202])
    assert str(caught.value) == (f"GET {app}/ok (signed out) answered HTTP 200, expected 201 or 202: "
                                 '{"id": 7, "name": "Ada", "tags": ["a", "b"], "nested": {"x": 1}}')
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/missing", expect_status=500)
    assert str(caught.value).startswith(f"GET {app}/missing (signed out) answered HTTP 404, expected 500: not found")


async def test_a_rate_limited_answer_is_an_environment_problem_unless_429_was_expected(web, app):
    with pytest.raises(steps.RequestThrottled) as caught:
        await send(web, path="/limited", expect_status=200)
    message = str(caught.value)
    assert message.startswith(f"GET {app}/limited (signed out) was rate-limited (HTTP 429), so the app's answer was "
                              "not checked: slow down. Run again later")
    assert "network.client_address" in message
    with pytest.raises(steps.RequestThrottled):
        await send(web, path="/limited")
    assert await send(web, path="/limited", expect_status=429) == "GET /limited → HTTP 429 (signed out)"
    assert issubclass(steps.RequestThrottled, steps.StepError)


async def test_a_request_that_cannot_reach_the_app_is_not_sent(settings, db):
    ctx = make_ctx(settings, db, base="http://127.0.0.1:1")
    with pytest.raises(steps.RequestNotSent) as caught:
        await send(ctx, path="/anything")
    assert str(caught.value).startswith("GET http://127.0.0.1:1/anything could not be sent: ")
    assert ctx.last_status is None


async def test_an_address_that_still_holds_a_placeholder_is_not_requested(web, app):
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/orders/{{ order_id }}")
    assert "still holds a placeholder; it was not requested" in str(caught.value)
    assert web.last_status is None


async def test_expected_json_is_compared_by_the_keys_given(web, app):
    note = await send(web, path="/ok", expect_json={"name": "Ada", "tags": ["b"], "nested": {"x": "1"}})
    assert note == "GET /ok → HTTP 200 (signed out)"
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/ok", expect_json={"id": 8})
    assert str(caught.value) == f"GET {app}/ok (signed out): $.id is 7, expected 8"


async def test_a_body_that_is_not_json_is_named_when_json_is_checked_or_saved(web, app):
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/missing", expect_status=404, expect_json={"a": 1})
    assert str(caught.value) == f"GET {app}/missing did not answer JSON: not found here"
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/empty", save={"x": "$.a"})
    assert str(caught.value) == f"GET {app}/empty did not answer JSON: (empty)"


async def test_values_saved_from_the_answer_are_available_to_later_steps(web):
    note = await send(web, path="/ok", save={"order": "$.id", "first_tag": "$.tags[0]", "all": "$.nested"})
    assert note == "GET /ok → HTTP 200 (signed out); saved ${order}, ${first_tag}, ${all}"
    assert web.variables == {"order": 7, "first_tag": "a", "all": {"x": 1}}
    assert steps.expand(web, "/orders/${order}") == "/orders/7"


async def test_saving_a_value_that_is_not_in_the_answer_fails_and_shows_the_answer(web, app):
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/ok", save={"x": "$.missing"})
    assert str(caught.value).startswith(f"GET {app}/ok: nothing at $.missing to save as x; the answer was {{")
    assert web.variables == {}


async def test_a_request_uses_values_saved_earlier_in_its_path_and_body(web):
    web.variables.update({"order": 7, "name": "Ada"})
    await send(web, path="/echo?order=${order}", json={"who": "${name}", "id": "${order}"}, save={"seen": "$"})
    seen = web.variables["seen"]
    assert json.loads(seen["body"]) == {"who": "Ada", "id": 7}


async def test_the_clients_own_address_header_goes_to_the_apps_origin_unless_the_scenario_set_it(web):
    from leanqa.engine.client_address import header_name

    web.client_address = "10.77.0.5"
    name = header_name(web)
    await send(web, path="/echo", save={"seen": "$"})
    assert web.variables["seen"]["headers"][name.lower()] == "10.77.0.5"
    await send(web, path="/echo", headers={name.upper(): "1.2.3.4"}, save={"seen": "$"})
    assert web.variables["seen"]["headers"][name.lower()] == "1.2.3.4"


async def test_requests_to_other_hosts_are_refused_when_outside_hosts_are_blocked(web):
    web.guard = object()  # any guard: the request step only checks that one is set
    with pytest.raises(steps.StepError) as caught:
        await send(web, url="http://other.example/api")
    message = str(caught.value)
    assert message.startswith("other.example was not requested: ")
    assert "outside hosts are blocked by default" in message
    assert 'network.allow in leanqa.yml' in message and '"other.example"' in message


async def test_retry_until_tries_again_until_the_status_holds(web):
    note = await send(web, path="/flaky?key=status", retry_until={"status": 200, "timeout_ms": 5000, "every_ms": 10})
    assert re.fullmatch(r"GET /flaky → HTTP 200 \(signed out\); true after 3 tries in \d+s", note)


async def test_retry_until_can_wait_for_a_json_value(web):
    note = await send(web, path="/state?key=json", retry_until={"json": {"ready": True}, "timeout_ms": 5000,
                                                               "every_ms": 10})
    assert re.fullmatch(r"GET /state → HTTP 200 \(signed out\); true after 3 tries in \d+s", note)


async def test_retry_until_gives_up_with_the_last_failure_and_the_tries(web, app):
    with pytest.raises(steps.StepError) as caught:
        await send(web, path="/missing", retry_until={"status": 200, "timeout_ms": 120, "every_ms": 40})
    message = str(caught.value)
    assert message.startswith(f"GET {app}/missing (signed out) answered HTTP 404, expected 200: not found here (still "
                              "so after ")
    # how many tries fit in 120 ms depends on how busy the machine is: the count is said, whatever it is
    assert re.search(r"after \d+ tr(y|ies) in \d+s; retry_until timeout_ms is 120\)$", message)


async def test_a_request_that_passes_first_time_does_not_mention_retries(web):
    note = await send(web, path="/ok", retry_until={"status": 200, "timeout_ms": 500, "every_ms": 10})
    assert note == "GET /ok → HTTP 200 (signed out)"


# --- the request step as the session (the page's own cookies) ---------------------------------------------------------
class FetchFake:
    def __init__(self, status: int = 200, body: str = "{}", nonce: str = "", ajax: str | None = None,
                 url: str = BASE + "/"):
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self._status, self._body, self._ajax = status, body, ajax
        self.url = url
        self._nonce = nonce
        self.gets: list[str] = []
        self.context = SimpleNamespace(request=SimpleNamespace(fetch=self._fetch, get=self._get))

    async def _fetch(self, url: str, **options: Any):
        self.sent.append((url, options))

        async def text() -> str:
            return self._body

        return SimpleNamespace(status=self._status, text=text)

    async def _get(self, url: str, timeout: int):
        self.gets.append(url)
        if self._ajax is None:
            raise RuntimeError("no such route")
        ajax = self._ajax

        async def text() -> str:
            return ajax

        return SimpleNamespace(ok=True, text=text)

    async def evaluate(self, script: str) -> str:
        return self._nonce


async def test_a_session_request_sends_json_with_a_content_type_and_says_who_it_is(settings, db):
    ctx = make_ctx(settings, db, role="editor")
    page = FetchFake()
    note = await steps.request_step(page, ctx, {"path": "/api/items", "json": {"a": [1]}})  # type: ignore[arg-type]
    (url, options), = page.sent
    assert url == f"{BASE}/api/items"
    assert options["method"] == "POST"
    assert options["data"] == '{"a": [1]}'
    assert options["headers"] == {"content-type": "application/json"}
    assert options["timeout"] == 30000
    assert note == "POST /api/items → HTTP 200 (as editor)"


async def test_a_session_request_sends_form_values_as_text(settings, db):
    ctx = make_ctx(settings, db)
    ctx.signed_in = True
    page = FetchFake()
    note = await steps.request_step(page, ctx, {"path": "/f", "form": {"n": 3, "ok": True}})  # type: ignore[arg-type]
    (_, options), = page.sent
    assert options["form"] == {"n": "3", "ok": "True"}
    assert "data" not in options
    assert note == "POST /f → HTTP 200 (signed in)"


async def test_a_session_request_without_a_sign_in_says_it_used_the_pages_cookies(settings, db):
    ctx = make_ctx(settings, db)
    assert await steps.request_step(FetchFake(), ctx, {"path": "/x"}) == "GET /x → HTTP 200 (with the page's cookies)"  # type: ignore[arg-type]


async def test_a_content_type_the_scenario_sets_replaces_the_default_one(settings, db):
    ctx = make_ctx(settings, db)
    page = FetchFake()
    await steps.request_step(page, ctx, {"path": "/x", "json": {"a": 1},  # type: ignore[arg-type]
                                         "headers": {"Content-Type": "application/vnd.api+json"}})
    headers = page.sent[0][1]["headers"]
    assert [v for k, v in headers.items() if k.lower() == "content-type"] == ["application/vnd.api+json"]


async def test_a_wordpress_rest_call_carries_the_pages_nonce_and_it_is_kept_secret(settings, db):
    ctx = make_ctx(settings, db, role="admin")
    page = FetchFake(nonce="a1b2c3d4e5")
    note = await steps.request_step(page, ctx, {"path": "/wp-json/wp/v2/posts"})  # type: ignore[arg-type]
    assert page.sent[0][1]["headers"] == {"X-WP-Nonce": "a1b2c3d4e5"}
    assert note == "GET /wp-json/wp/v2/posts → HTTP 200 (as admin), with the REST nonce"
    assert ctx.nonces == {"admin": "a1b2c3d4e5"} and "a1b2c3d4e5" in ctx.secrets


async def test_the_nonce_is_left_out_when_asked_or_when_the_scenario_sent_its_own(settings, db):
    ctx = make_ctx(settings, db)
    page = FetchFake(nonce="a1b2c3d4e5")
    await steps.request_step(page, ctx, {"path": "/wp-json/x", "nonce": False})  # type: ignore[arg-type]
    await steps.request_step(page, ctx, {"path": "/index.php?rest_route=/x", "headers": {"x-wp-nonce": "mine"}})  # type: ignore[arg-type]
    await steps.request_step(page, ctx, {"path": "/plain"})  # type: ignore[arg-type]
    assert [options["headers"] for _, options in page.sent] == [{}, {"x-wp-nonce": "mine"}, {}]


async def test_the_nonce_falls_back_to_the_admin_ajax_answer_and_rejects_anything_else(settings, db):
    ctx = make_ctx(settings, db, role="r")
    other_site = FetchFake(nonce="ignored", ajax="0123abcdef\n", url="http://elsewhere.test/")
    assert await steps.wordpress_nonce(other_site, ctx) == "0123abcdef"  # type: ignore[arg-type]
    assert other_site.gets == [f"{BASE}/wp-admin/admin-ajax.php?action=rest-nonce"]
    for answer in ("-1", "0", "<html>sign in</html>", "ABCDEF123456", "abc", "a" * 17):
        fresh = make_ctx(settings, db)
        assert await steps.wordpress_nonce(FetchFake(ajax=answer, url="http://elsewhere.test/"), fresh) == "", answer  # type: ignore[arg-type]
        assert fresh.nonces == {}


async def test_a_known_nonce_is_reused_without_asking_the_page(settings, db):
    ctx = make_ctx(settings, db, role="admin")
    ctx.nonces["admin"] = "known000aa"
    page = FetchFake(nonce="different11")
    assert await steps.wordpress_nonce(page, ctx) == "known000aa"  # type: ignore[arg-type]
    assert page.gets == []


# --- shell commands -------------------------------------------------------------------------------------------------
async def run_command(ctx: RunContext, **spec: Any):
    return await steps.command_step(ctx, spec, spec["run"])


async def test_a_command_runs_in_the_project_folder_and_reports_its_first_line(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    note, record = await run_command(ctx, run="basename $(pwd); echo second")
    assert re.fullmatch(r"`basename \$\(pwd\); echo second` → exit 0 in \d+\.\ds: " + re.escape(tmp_path.name), note)
    assert record == {"run": "basename $(pwd); echo second", "exit": 0, "output": f"{tmp_path.name}\nsecond"}


async def test_a_command_gets_the_base_url_and_values_saved_earlier(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    ctx.variables["who"] = "Ada"
    note, record = await steps.command_step(ctx, {"run": "echo $LEANQA_BASE_URL ${who}"}, "echo $LEANQA_BASE_URL ${who}")
    assert record["run"] == "echo $LEANQA_BASE_URL Ada"
    assert record["output"] == "http://127.0.0.1:9 Ada"


async def test_a_command_folder_inside_the_project_must_exist(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    with pytest.raises(steps.StepError) as caught:
        await run_command(ctx, run="true", cwd="nope")
    assert str(caught.value) == f"the command's folder {tmp_path / 'nope'} does not exist"
    (tmp_path / "sub").mkdir()
    note, record = await run_command(ctx, run="basename $(pwd)", cwd="sub")
    assert record["output"] == "sub"


async def test_a_command_that_is_not_allowed_is_not_run_and_the_answer_is_kept_per_template(settings, db, tmp_path):
    asked: list[str] = []

    async def deny(kind: str, question: str) -> bool:
        asked.append(question)
        return False

    ctx = make_ctx(settings, db, project={"path": str(tmp_path)}, ask=deny)
    marker = tmp_path / "ran"
    for _ in range(2):
        with pytest.raises(steps.StepError) as caught:
            await run_command(ctx, run=f"touch {marker}")
        assert str(caught.value).startswith(f"the command `touch {marker}` was not run: it is not allowed. Allow "
                                            "scenario commands with commands: {allow: true} in leanqa.yml")
    assert not marker.exists()
    assert asked == [f"Run `touch {marker}` in {tmp_path} (a scenario's command step)"]
    assert ctx.command_answers == {f"touch {marker}": False}


async def test_one_permission_covers_every_row_of_a_table_that_changes_the_command(settings, db, tmp_path):
    asked: list[str] = []

    async def allow(kind: str, question: str) -> bool:
        asked.append(question)
        return True

    ctx = make_ctx(settings, db, project={"path": str(tmp_path)}, ask=allow)
    for n in (1, 2, 3):
        ctx.variables["n"] = n
        _, record = await steps.command_step(ctx, {"run": "echo row ${n}"}, "echo row ${n}")
        assert record["output"] == f"row {n}"
    assert asked == [f"Run `echo row ${{n}}` in {tmp_path} (a scenario's command step)"]


async def test_an_unexpected_exit_code_fails_with_the_end_of_the_output_and_keeps_the_record(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    command = "for i in 1 2 3 4 5 6 7 8; do echo line$i; done; exit 3"
    with pytest.raises(steps.StepError) as caught:
        await run_command(ctx, run=command)
    assert str(caught.value) == (f"the command `{command}` exited with 3, expected 0. Its output ended with:\n"
                                 "line3\nline4\nline5\nline6\nline7\nline8")
    assert caught.value.record == {"run": command, "exit": 3, "output": "\n".join(f"line{i}" for i in range(1, 9))}  # type: ignore[attr-defined]


async def test_a_failing_command_without_output_says_so(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    with pytest.raises(steps.StepError) as caught:
        await run_command(ctx, run="exit 2", expect_exit=[0, 1])
    assert str(caught.value) == "the command `exit 2` exited with 2, expected 0 or 1 (no output)"


async def test_a_nonzero_exit_that_was_expected_passes(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    note, record = await run_command(ctx, run="echo no; exit 1", expect_exit=[1])
    assert record["exit"] == 1
    assert note.startswith("`echo no; exit 1` → exit 1 in ") and note.endswith(": no")


async def test_the_output_is_saved_stripped_of_colours_and_the_note_names_the_saved_value(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    note, record = await run_command(ctx, run=r"printf '\033[31mred\033[0m text\n\n'", save="colour")
    assert ctx.variables["colour"] == "red text"
    assert record["output"] == "red text"
    assert note.endswith(": red text; saved ${colour}")


async def test_a_secret_in_the_output_is_masked_in_the_record(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    word = secret_word()
    ctx.add_secret(word)
    _, record = await run_command(ctx, run=f"echo token={word}")
    assert record["output"] == "token=••••"


async def test_only_the_last_four_thousand_characters_of_output_are_recorded(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    _, record = await run_command(ctx, run="head -c 6000 /dev/zero | tr '\\0' x; echo END")
    assert len(record["output"]) == steps.COMMAND_OUTPUT
    assert record["output"].endswith("xEND")


async def test_a_command_that_runs_too_long_is_stopped_with_its_limit_named(settings, db, tmp_path):
    ctx = make_ctx(settings, db, project={"path": str(tmp_path)})
    with pytest.raises(steps.StepError) as caught:
        await run_command(ctx, run="sleep 5", timeout_ms=200)
    assert str(caught.value) == "the command `sleep 5` was stopped after 0.2s (command timeout_ms)"


def test_a_long_command_is_shortened_in_the_note_with_an_ellipsis():
    assert steps._clip("short", 80) == "short"
    assert steps._clip("x" * 80, 80) == "x" * 80
    assert steps._clip("x" * 81, 80) == "x" * 79 + "…"


# --- frames and Stripe ----------------------------------------------------------------------------------------------
def test_frames_are_chosen_by_part_of_their_address_or_their_exact_name():
    frames = [SimpleNamespace(url="https://js.stripe.com/v3/elements-inner-card.html", name="__privateStripeFrame1"),
              SimpleNamespace(url="http://127.0.0.1:9/checkout", name=""),
              SimpleNamespace(url=None, name="payment"),
              SimpleNamespace(url="about:blank", name="payment-extra")]
    page = SimpleNamespace(frames=frames)
    assert steps.frames_matching(page, "elements-inner-card") == [frames[0]]  # type: ignore[arg-type]
    assert steps.frames_matching(page, "payment") == [frames[2]]  # type: ignore[arg-type]
    assert steps.frames_matching(page, "/checkout") == [frames[1]]  # type: ignore[arg-type]
    assert steps.frames_matching(page, "nothing-like-this") == []  # type: ignore[arg-type]


@pytest.mark.parametrize("text", [
    "Sandbox", "You are in TEST MODE", "Test mode", "Testmodus aktiv", "mode test",
])
def test_the_pages_that_say_they_are_in_test_mode_are_recognised(text):
    assert steps.TEST_MODE.search(text) is not None


@pytest.mark.parametrize("text", ["Contest mode", "latest modes", "Pay now", "Live mode"])
def test_other_pages_are_not_taken_for_test_mode(text):
    assert steps.TEST_MODE.search(text) is None


@pytest.mark.parametrize("text, sentence", [
    ("Pay now.\nYour card was declined. Try again.", "Your card was declined"),
    ("Your card has insufficient funds.", "Your card has insufficient funds"),
    ("Please try another card\nThank you", "Please try another card"),
    ("The card number is incorrect.", "The card number is incorrect"),
    ("Card is invalid.", "Card is invalid"),
    ("Payment was not accepted by your bank", "Payment was not accepted by your bank"),
])
def test_a_decline_message_is_found_as_its_own_sentence(text, sentence):
    found = steps.DECLINED.search(text)
    assert found is not None and found.group(0).strip() == sentence


@pytest.mark.parametrize("text", ["Payment successful", "Thank you for your order", "Enter your card details"])
def test_pages_without_a_decline_message_are_not_declined(text):
    assert steps.DECLINED.search(text) is None


async def test_a_card_that_is_not_a_stripe_test_card_is_refused_before_the_page_is_touched():
    with pytest.raises(steps.StepError) as caught:
        await steps.stripe_test_pay(None, SimpleNamespace(variables={}), {"card": "4111 1111 1111 1111"})  # type: ignore[arg-type]
    assert str(caught.value) == "4111… is not one of Stripe's test cards; stripe_test_pay only types test cards"
    with pytest.raises(steps.StepError) as caught:
        await steps.stripe_test_pay(None, SimpleNamespace(variables={}), {"card": "not a number"})  # type: ignore[arg-type]
    assert str(caught.value).startswith("… is not one of Stripe's test cards")


CARD_PAGE = '<input name="cardnumber" style="width:200px">'


@pytest.fixture
async def page():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        yield await browser.new_page()
        await browser.close()


async def test_a_page_that_does_not_show_test_mode_gets_no_card_typed(page, settings, db):
    ctx = make_ctx(settings, db)
    await page.set_content("<h1>Pay Acme</h1>" + CARD_PAGE)
    with pytest.raises(steps.StepError) as caught:
        await steps.stripe_test_pay(page, ctx, {})
    assert str(caught.value).startswith("refused: this page does not show Stripe test mode")
    assert await page.input_value("input[name=cardnumber]") == ""


async def test_in_test_mode_the_card_is_typed_as_digits_and_a_missing_pay_button_is_named(page, settings, db):
    ctx = make_ctx(settings, db)
    await page.set_content("<p>Test mode</p>" + CARD_PAGE)
    with pytest.raises(steps.StepError) as caught:
        await steps.stripe_test_pay(page, ctx, {"card": "4242-4242-4242-4242"})
    assert str(caught.value) == "the card was typed, but no pay or submit button was found"
    assert await page.input_value("input[name=cardnumber]") == "4242424242424242"
