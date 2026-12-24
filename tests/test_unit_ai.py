"""Direct tests of the model client and the router: request building, response parsing, cost accounting,
budget limits, mode handling, model selection and failure reasons. No real model or outside host is ever called."""

from __future__ import annotations

import base64
import io
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from PIL import Image

from leanqa.ai.client import PERMANENT, AiError, Completion, chat, normalize_base_url
from leanqa.ai.router import SYSTEM, AiRouter, parse_json, shrink_image
from leanqa.config import Settings

KEY = "-".join(["test", "key", "1"])
BASE = "https://models.example.test/v1"


# --- helpers ------------------------------------------------------------------------------------------------------
def reply(text="ok", usage=None, status=200):
    body = {"choices": [{"message": {"content": text}}]}
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(status, json=body)


def client_call(handler, **kwargs):
    """Run ``chat`` against a canned handler; returns (completion, the requests it saw)."""
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    params = {"base_url": BASE, "api_key": KEY, "model": "m1", "prompt": "hello"} | kwargs
    import asyncio

    completion = asyncio.run(chat(transport=httpx.MockTransport(wrapped), **params))
    return completion, seen


def add_model(db, name, price=0.0, kind="text", enabled=True, price_out=None, base_url=BASE):
    db.insert("models", {"name": name, "kind": kind, "base_url": base_url, "api_key": KEY, "model": name,
                         "price_in": price, "price_out": price if price_out is None else price_out, "enabled": enabled})


class Recorder:
    """A router transport that records each question and answers from a table keyed by model name."""

    def __init__(self, answers=None, status=None, usage=None):
        self.answers = answers or {}
        self.status = status or {}
        self.usage = usage if usage is not None else {"prompt_tokens": 1000, "completion_tokens": 100}
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        code = self.status.get(body["model"], 200)
        if code != 200:
            return httpx.Response(code, text="refused")
        return reply(self.answers.get(body["model"], ""), self.usage)

    @property
    def asked(self) -> list[str]:
        return [b["model"] for b in self.bodies]


def router_for(settings, db, recorder, **overrides) -> AiRouter:
    updated = settings.model_copy(update={"ai_mode": "minimal"} | overrides)
    return AiRouter(updated, db, transport=httpx.MockTransport(recorder))


def png(size=(64, 64), mode="RGB") -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, format="PNG")
    return out.getvalue()


# --- normalize_base_url / AiError ----------------------------------------------------------------------------------
def test_blank_and_missing_addresses_normalise_to_an_empty_string():
    assert (normalize_base_url(""), normalize_base_url("   "), normalize_base_url(None)) == ("", "", "")


def test_whitespace_trailing_slashes_and_the_chat_path_are_stripped():
    assert normalize_base_url("  http://127.0.0.1:1234/v1/chat/completions/  ") == "http://127.0.0.1:1234/v1"
    assert normalize_base_url("http://127.0.0.1:1234///") == "http://127.0.0.1:1234"


def test_the_compatibility_suffix_is_added_to_the_default_hosted_address_in_both_version_forms():
    compatible = Settings.model_fields["text_base_url"].default  # the default already ends in /openai
    beta = compatible.removesuffix("/openai")
    root = beta.removesuffix("/v1beta")
    assert beta != compatible and beta.endswith("/v1beta")
    assert normalize_base_url(beta) == compatible
    assert normalize_base_url(compatible) == compatible
    assert normalize_base_url(root + "/v1") == root + "/v1/openai"
    assert normalize_base_url(root) == root  # no version segment: left alone


def test_a_non_hosted_address_that_ends_in_v1beta_is_left_alone():
    assert normalize_base_url("http://127.0.0.1:9/v1beta") == "http://127.0.0.1:9/v1beta"


def test_error_without_status_is_permanent_and_so_are_the_listed_statuses():
    assert AiError("unreachable").permanent is True
    assert {s: AiError("x", s).permanent for s in (400, 401, 403, 404, 408, 429, 500, 503)} == {
        400: False, 401: True, 403: True, 404: True, 408: False, 429: False, 500: False, 503: False}
    assert PERMANENT == {401, 403, 404}


# --- chat: building the request -------------------------------------------------------------------------------------
def test_chat_posts_to_the_normalised_chat_path_with_the_expected_body():
    _, seen = client_call(lambda r: reply(), base_url=BASE + "/", system="be brief", max_tokens=77)
    request = seen[0]
    assert (request.method, str(request.url)) == ("POST", BASE + "/chat/completions")
    assert json.loads(request.content) == {
        "model": "m1", "max_tokens": 77, "temperature": 0,
        "messages": [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hello"}],
    }


def test_chat_without_a_system_prompt_sends_only_the_user_message():
    _, seen = client_call(lambda r: reply())
    assert json.loads(seen[0].content)["messages"] == [{"role": "user", "content": "hello"}]


def test_chat_default_max_tokens_is_1500_and_json_mode_adds_a_response_format():
    _, seen = client_call(lambda r: reply(), json_mode=True)
    body = json.loads(seen[0].content)
    assert body["max_tokens"] == 1500 and body["response_format"] == {"type": "json_object"}


def test_chat_attaches_an_image_as_a_base64_data_url_next_to_the_text():
    image = b"\xff\xd8 not really a picture \xff\xd9"
    _, seen = client_call(lambda r: reply(), image_jpeg=image)
    content = json.loads(seen[0].content)["messages"][-1]["content"]
    assert content == [
        {"type": "text", "text": "hello"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode()}},
    ]


def test_chat_sends_a_bearer_header_for_a_real_key_and_none_for_local_or_empty_keys():
    _, seen = client_call(lambda r: reply())
    assert seen[0].headers["authorization"] == "Bearer " + KEY
    for key in ("local", ""):
        _, seen = client_call(lambda r: reply(), api_key=key)
        assert "authorization" not in seen[0].headers
    assert seen[0].headers["content-type"] == "application/json"


# --- chat: reading the answer ---------------------------------------------------------------------------------------
def test_chat_reads_text_and_token_usage():
    completion, _ = client_call(lambda r: reply("done", {"prompt_tokens": 12, "completion_tokens": 3}))
    assert completion == Completion(text="done", tokens_in=12, tokens_out=3)


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": None, "completion_tokens": None}])
def test_chat_treats_missing_or_null_usage_as_zero_tokens(usage):
    handler = lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "x"}}], "usage": usage})  # noqa: E731
    assert client_call(handler)[0] == Completion("x", 0, 0)


def test_chat_turns_null_content_into_an_empty_string():
    completion, _ = client_call(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": None}}]}))
    assert completion.text == ""


def test_chat_joins_content_parts_and_ignores_parts_that_are_not_objects():
    parts = [{"type": "text", "text": "Hello, "}, "stray", {"type": "image"}, {"type": "text", "text": "world"}]
    completion, _ = client_call(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": parts}}]}))
    assert completion.text == "Hello, world"


def test_chat_retries_without_response_format_when_a_server_rejects_it():
    def handler(request):
        if "response_format" in json.loads(request.content):
            return httpx.Response(400, text="unknown field response_format")
        return reply("plain")

    completion, seen = client_call(handler, json_mode=True)
    assert completion.text == "plain" and len(seen) == 2
    assert "response_format" not in json.loads(seen[1].content)


def test_chat_does_not_retry_a_400_when_json_mode_was_not_asked_for():
    with pytest.raises(AiError) as caught:
        client_call(lambda r: httpx.Response(400, text="bad request"))
    assert caught.value.status == 400 and not caught.value.permanent


def test_chat_keeps_the_error_when_the_retry_without_response_format_also_fails():
    with pytest.raises(AiError) as caught:
        client_call(lambda r: httpx.Response(400, text="still bad"), json_mode=True)
    assert "400" in str(caught.value) and "still bad" in str(caught.value)


def test_chat_error_message_has_the_status_and_at_most_300_characters_of_the_body():
    with pytest.raises(AiError) as caught:
        client_call(lambda r: httpx.Response(500, text="e" * 1000))
    assert str(caught.value) == "model endpoint returned 500: " + "e" * 300
    assert (caught.value.status, caught.value.permanent) == (500, False)


@pytest.mark.parametrize("status", [401, 403, 404])
def test_chat_marks_wrong_key_forbidden_and_unknown_model_answers_as_permanent(status):
    with pytest.raises(AiError) as caught:
        client_call(lambda r: httpx.Response(status, text="no"))
    assert caught.value.status == status and caught.value.permanent


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>not json</html>"),
    httpx.Response(200, json={"error": "nothing here"}),
    httpx.Response(200, json={"choices": []}),
    httpx.Response(200, json={"choices": [{"message": {}}]}),
    httpx.Response(200, json=["unexpected", "list"]),
])
def test_chat_rejects_a_success_answer_that_has_no_message_content(response):
    with pytest.raises(AiError, match="unexpected response") as caught:
        client_call(lambda r: response)
    assert caught.value.status == 200


def test_chat_reports_a_network_failure_as_a_permanent_error_without_a_status():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(AiError) as caught:
        client_call(handler)
    assert caught.value.status is None and caught.value.permanent
    assert str(caught.value).startswith("could not reach the model endpoint")


def test_chat_reports_a_timeout_as_an_error_too():
    def handler(request):
        raise httpx.ReadTimeout("too slow")

    with pytest.raises(AiError) as caught:
        client_call(handler)
    assert caught.value.status is None


# --- chat over a real local socket ----------------------------------------------------------------------------------
@pytest.fixture
def local_model():
    """A canned OpenAI-style server on 127.0.0.1 (port chosen by the system)."""
    state = {"requests": [], "status": 200, "payload": {
        "choices": [{"message": {"content": "from the socket"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("content-length", 0))
            state["requests"].append({"path": self.path, "auth": self.headers.get("authorization"),
                                      "body": json.loads(self.rfile.read(length))})
            data = json.dumps(state["payload"]).encode()
            self.send_response(state["status"])
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{server.server_address[1]}/v1"
    yield state
    server.shutdown()
    server.server_close()


async def test_chat_talks_to_a_local_server_and_a_local_key_sends_no_authorization(local_model):
    completion = await chat(base_url=local_model["url"] + "/chat/completions", api_key="local", model="m", prompt="hi")
    assert completion == Completion("from the socket", 5, 2)
    sent = local_model["requests"][0]
    assert (sent["path"], sent["auth"], sent["body"]["model"]) == ("/v1/chat/completions", None, "m")


async def test_the_router_uses_a_local_server_end_to_end_and_records_tokens(settings, db, local_model):
    add_model(db, "local-m", 0.0, base_url=local_model["url"])
    router = AiRouter(settings.model_copy(update={"ai_mode": "full"}), db)
    assert await router.ask_text("t", "what?", run_id="r1") == "from the socket"
    row = db.query("SELECT tokens_in, tokens_out, cost_usd, cached FROM ai_usage")[0]
    assert row == {"tokens_in": 5, "tokens_out": 2, "cost_usd": 0.0, "cached": False}
    assert local_model["requests"][0]["body"]["messages"][0] == {"role": "system", "content": SYSTEM}


async def test_a_closed_local_port_is_a_permanent_failure_that_is_explained(settings, db):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # closed again when the socket is released
    add_model(db, "nobody-home", 0.0, base_url=f"http://127.0.0.1:{port}/v1")
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db)
    assert await router.ask_text("t", "anyone?", run_id="r1") is None
    reason = router.explain_failure("r1")
    assert reason.startswith("nobody-home could not be reached (could not reach the model endpoint")
    assert "it is not asked again in this run" in reason


# --- parse_json -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, expected", [
    ('{"a": 1}', {"a": 1}),
    ('  \n[1, 2, 3]\n ', [1, 2, 3]),
    ('```\n{"a": 1}\n```', {"a": 1}),
    ('Here you go:\n```json\n{"a": {"b": [1]}}\n```\nDone.', {"a": {"b": [1]}}),
    ('Sure! {"a": 1} hope that helps', {"a": 1}),
    ('The ids are [3, 4] as asked', [3, 4]),
    ('"just a string"', "just a string"),
    ("42", 42),
    ("null", None),
])
def test_parse_json_reads_json_wrapped_in_prose_or_code_fences(text, expected):
    assert parse_json(text) == expected


@pytest.mark.parametrize("text", [None, "", "   ", "no json here", "{broken: json}", "```json\nnot json\n```", "} {"])
def test_parse_json_gives_none_when_nothing_parses(text):
    assert parse_json(text) is None


# --- shrink_image ---------------------------------------------------------------------------------------------------
def test_shrink_image_makes_a_jpeg_that_fits_the_longest_side():
    data = shrink_image(png((800, 400)), 100)
    image = Image.open(io.BytesIO(data))
    assert (image.format, image.size) == ("JPEG", (100, 50))


def test_shrink_image_never_enlarges_a_small_image():
    assert Image.open(io.BytesIO(shrink_image(png((30, 20)), 1024))).size == (30, 20)


def test_shrink_image_flattens_transparency_so_jpeg_can_store_it():
    assert Image.open(io.BytesIO(shrink_image(png((40, 40), "RGBA"), 1024))).mode == "RGB"


def test_shrink_image_returns_bytes_it_cannot_read_unchanged():
    assert shrink_image(b"not an image", 100) == b"not an image"


# --- mode handling / model selection --------------------------------------------------------------------------------
@pytest.mark.parametrize("mode", ["minimal", "full"])
def test_models_are_available_in_minimal_and_full_mode(settings, db, mode):
    add_model(db, "only", 0.0)
    router = AiRouter(settings.model_copy(update={"ai_mode": mode}), db)
    assert [m["name"] for m in router.models("text")] == ["only"]
    assert router.mode == mode and router.text_enabled


def test_off_mode_hides_every_model_and_turns_all_asking_off_even_with_an_agent(settings, db):
    add_model(db, "only", 0.0)
    router = AiRouter(settings.model_copy(update={"ai_mode": "off"}), db)

    async def agent(purpose, question):
        return "agent answer"

    router.agent_askers["r1"] = agent
    assert router.models("text") == [] and not router.text_enabled and not router.vision_enabled
    assert not router.can_ask_text("r1") and not router.can_look("r1")


def test_models_are_sorted_by_total_price_then_name_and_disabled_ones_are_left_out(settings, db):
    add_model(db, "zeta", 1.0)
    add_model(db, "alpha", 1.0)
    add_model(db, "split", 0.5, price_out=2.0)   # 2.5 in total
    add_model(db, "tiny", 0.2)                   # 0.4 in total
    add_model(db, "off", 0.0, enabled=False)
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db)
    assert [m["name"] for m in router.models("text")] == ["tiny", "alpha", "zeta", "split"]


def test_a_model_of_kind_both_serves_text_and_vision_but_a_single_kind_does_not_cross_over(settings, db):
    add_model(db, "reads", 0.0, kind="text")
    add_model(db, "sees", 0.0, kind="vision")
    add_model(db, "does-both", 0.0, kind="both")
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db)
    assert [m["name"] for m in router.models("text")] == ["does-both", "reads"]
    assert [m["name"] for m in router.models("vision")] == ["does-both", "sees"]


def test_environment_models_join_the_stored_ones_and_a_missing_key_leaves_a_hosted_one_out(settings, db):
    add_model(db, "stored", 3.0)
    with_key = settings.model_copy(update={"ai_mode": "minimal", "text_model": "env-text-model", "text_api_key": KEY,
                                           "text_price_in": 0.0, "text_price_out": 0.0, "vision_api_key": ""})
    router = AiRouter(with_key, db)
    assert [m["model"] for m in router.models("text")] == ["env-text-model", "stored"]
    assert router.models("vision") == []  # a hosted vision model without a key is not usable
    no_key = AiRouter(with_key.model_copy(update={"text_api_key": ""}), db)
    assert [m["model"] for m in no_key.models("text")] == ["stored"]


def test_an_environment_model_on_a_local_address_needs_no_key(settings, db):
    local = settings.model_copy(update={"ai_mode": "minimal", "text_model": "tiny-local", "text_api_key": "",
                                        "text_base_url": "http://127.0.0.1:11434/v1"})
    [model] = AiRouter(local, db).models("text")
    assert (model["model"], model["api_key"]) == ("tiny-local", "local")


# --- asking: accounting, budget, failures ---------------------------------------------------------------------------
async def test_cost_is_tokens_times_the_per_million_prices_and_is_recorded_with_the_tokens(settings, db):
    add_model(db, "priced", 3.0, price_out=15.0)
    rec = Recorder({"priced": "answer"}, usage={"prompt_tokens": 2000, "completion_tokens": 500})
    router = router_for(settings, db, rec)
    assert await router.ask_text("explain", "q", run_id="r1", project_id="p1") == "answer"
    [row] = db.query("SELECT * FROM ai_usage")
    assert (row["tier"], row["purpose"], row["model"], row["run_id"], row["project_id"]) == (
        "text", "explain", "priced", "r1", "p1")
    assert (row["tokens_in"], row["tokens_out"], row["cached"]) == (2000, 500, False)
    assert row["cost_usd"] == pytest.approx((2000 * 3.0 + 500 * 15.0) / 1_000_000)
    assert router.spent("r1") == pytest.approx(0.0135) and router.spent("other-run") == 0.0


async def test_spend_is_tracked_per_run(settings, db):
    add_model(db, "paid", 1000.0)
    rec = Recorder({"paid": "a"}, usage={"prompt_tokens": 1000, "completion_tokens": 0})  # 1.0 per answer
    router = router_for(settings, db, rec, ai_budget_usd=1.5)
    await router.ask_text("t", "one", run_id="r1")
    assert await router.ask_text("t", "two", run_id="r1") == "a"  # 1.0 spent < 1.5: still allowed
    assert await router.ask_text("t", "three", run_id="r1") is None  # 2.0 spent
    assert await router.ask_text("t", "three", run_id="r2") == "a"  # another run starts with a fresh budget
    assert (router.spent("r1"), router.spent("r2")) == (pytest.approx(2.0), pytest.approx(1.0))


async def test_the_budget_blocks_paid_models_once_spend_reaches_it_exactly(settings, db):
    add_model(db, "paid", 1000.0)  # 1000 input tokens at 1000 per million = 1.0 for the answer's 1000 tokens
    rec = Recorder({"paid": "a"}, usage={"prompt_tokens": 1000, "completion_tokens": 0})
    router = router_for(settings, db, rec, ai_budget_usd=1.0)
    assert await router.ask_text("t", "first", run_id="r1") == "a"
    assert router.spent("r1") == pytest.approx(1.0)
    assert await router.ask_text("t", "second", run_id="r1") is None
    assert rec.asked == ["paid"]
    assert router.explain_failure("r1") == "the AI budget of this run ($1.0) is used up"


async def test_a_zero_budget_never_lets_a_paid_model_answer_but_free_models_still_do(settings, db):
    add_model(db, "paid", 1.0)
    add_model(db, "free", 0.0)
    rec = Recorder({"paid": "paid answer", "free": "free answer"})
    router = router_for(settings, db, rec, ai_budget_usd=0.0)
    assert await router.ask_text("t", "q", run_id="r1") == "free answer"
    assert rec.asked == ["free"]


async def test_questions_outside_any_run_are_not_limited_by_the_budget(settings, db):
    add_model(db, "paid", 1000.0)
    router = router_for(settings, db, Recorder({"paid": "a"}), ai_budget_usd=0.0001)
    assert await router.ask_text("t", "one") == "a"
    assert await router.ask_text("t", "two") == "a"


async def test_an_answer_that_fails_accept_is_charged_but_not_cached_and_the_next_model_is_tried(settings, db):
    add_model(db, "first", 0.1)
    add_model(db, "second", 0.2)
    rec = Recorder({"first": "maybe", "second": "42"})
    router = router_for(settings, db, rec)
    assert await router.ask_text("t", "number?", run_id="r1", accept=str.isdigit) == "42"
    assert rec.asked == ["first", "second"]
    assert db.query("SELECT model, response FROM ai_cache") == [{"model": "second", "response": "42"}]
    assert [r["model"] for r in db.query("SELECT model FROM ai_usage ORDER BY id")] == ["first", "second"]
    assert router.spent("r1") > 0


async def test_a_failed_format_is_explained_with_the_model_name(settings, db):
    add_model(db, "small", 0.0)
    router = router_for(settings, db, Recorder({"small": "chatty"}))
    assert await router.ask_text("t", "q", run_id="r1", accept=lambda t: False) is None
    assert router.explain_failure("r1").startswith("small answered, but not in the requested format")


async def test_a_blank_answer_is_unusable_even_without_an_accept_check(settings, db):
    add_model(db, "silent", 0.0)
    router = router_for(settings, db, Recorder({"silent": "  \n"}))
    assert await router.ask_text("t", "q", run_id="r1") is None
    assert db.query("SELECT * FROM ai_cache") == []


async def test_an_unreachable_model_is_not_a_crash_and_a_transient_failure_is_asked_again(settings, db):
    add_model(db, "flaky", 0.0)
    rec = Recorder({"flaky": "fine"}, status={"flaky": 500})
    router = router_for(settings, db, rec)
    assert await router.ask_text("t", "q", run_id="r1") is None
    assert router.explain_failure("r1").startswith("flaky could not be reached (model endpoint returned 500: refused)")
    assert "not asked again" not in router.explain_failure("r1")
    rec.status.clear()
    assert await router.ask_text("t", "q", run_id="r1") == "fine"
    assert rec.asked == ["flaky", "flaky"]  # a 500 is not remembered as dead


async def test_a_permanent_failure_is_remembered_for_the_run_and_reported_each_time(settings, db):
    add_model(db, "gone", 0.0)
    rec = Recorder(status={"gone": 404})
    router = router_for(settings, db, rec)
    assert await router.ask_text("t", "first", run_id="r1") is None
    assert await router.ask_text("t", "second", run_id="r1") is None
    assert rec.asked == ["gone"]
    reason = router.explain_failure("r1")
    assert "returned 404" in reason and "it is not asked again in this run" in reason


async def test_forgetting_a_run_lets_a_dead_model_be_tried_again(settings, db):
    add_model(db, "gone", 0.0)
    rec = Recorder(status={"gone": 403})
    router = router_for(settings, db, rec)
    await router.ask_text("t", "q", run_id="r1")
    router.forget_run("r1")
    assert router.explain_failure("r1") == "no model gave a usable answer"
    await router.ask_text("t", "q", run_id="r1")
    assert rec.asked == ["gone", "gone"]


async def test_failure_reasons_say_whether_ai_is_off_or_no_model_exists(settings, db):
    off = router_for(settings, db, Recorder(), ai_mode="off")
    assert await off.ask_text("t", "q", run_id="r1") is None
    assert off.explain_failure("r1") == "AI is off"
    empty = router_for(settings, db, Recorder())
    assert await empty.ask_text("t", "q", run_id="r1") is None
    assert empty.explain_failure("r1") == "no text model is configured"
    assert empty.explain_failure("never-asked") == "no model gave a usable answer"


async def test_the_failure_reasons_of_the_last_question_replace_those_of_the_one_before(settings, db):
    add_model(db, "m", 0.0)
    rec = Recorder({"m": "good"}, status={"m": 500})
    router = router_for(settings, db, rec)
    await router.ask_text("t", "q", run_id="r1")
    assert "500" in router.explain_failure("r1")
    rec.status.clear()
    assert await router.ask_text("t", "q", run_id="r1") == "good"
    assert router.explain_failure("r1") == "no model gave a usable answer"


async def test_the_cache_is_per_model_and_per_json_mode_and_per_question(settings, db):
    add_model(db, "a", 0.0)
    add_model(db, "b", 0.1)
    rec = Recorder({"a": "x", "b": "y"})
    router = router_for(settings, db, rec)
    await router.ask_text("t", "q")           # a answers
    await router.ask_text("t", "q")           # cached
    await router.ask_text("t", "q", json_mode=True)  # different mode: asked again
    await router.ask_text("t", "other")       # different question: asked again
    assert rec.asked == ["a", "a", "a"]
    assert [b.get("response_format") for b in rec.bodies] == [None, {"type": "json_object"}, None]


async def test_a_cached_answer_is_recorded_as_free_with_no_tokens(settings, db):
    add_model(db, "a", 5.0)
    router = router_for(settings, db, Recorder({"a": "x"}))
    await router.ask_text("t", "q", run_id="r1")
    await router.ask_text("t", "q", run_id="r1")
    first, second = db.query("SELECT tokens_in, tokens_out, cost_usd, cached FROM ai_usage ORDER BY id")
    assert (first["tokens_in"], first["cached"]) == (1000, False)
    assert second == {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "cached": True}


async def test_a_cached_answer_that_this_caller_would_reject_is_not_returned(settings, db):
    add_model(db, "a", 0.0)
    router = router_for(settings, db, Recorder({"a": "not a number"}))
    assert await router.ask_text("t", "q") == "not a number"  # accepted by a caller with no format requirement
    assert await router.ask_text("t", "q", accept=str.isdigit) is None  # the same text must fail this caller's check


async def test_the_system_prompt_and_max_tokens_reach_the_model(settings, db):
    add_model(db, "a", 0.0)
    rec = Recorder({"a": "x"})
    await router_for(settings, db, rec).ask_text("t", "the question", max_tokens=321)
    body = rec.bodies[0]
    assert body["max_tokens"] == 321
    assert body["messages"] == [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "the question"}]


async def test_ask_json_returns_parsed_data_and_requires_the_accept_check_to_pass_on_the_parsed_value(settings, db):
    add_model(db, "weak", 0.0)
    add_model(db, "strong", 0.1)
    rec = Recorder({"weak": '{"id": 1}', "strong": 'Result: {"id": 2, "ok": true}'})
    router = router_for(settings, db, rec)
    found = await router.ask_json("t", "q", accept=lambda data: data.get("ok") is True)
    assert found == {"id": 2, "ok": True}
    assert rec.asked == ["weak", "strong"]
    assert rec.bodies[0]["response_format"] == {"type": "json_object"}


async def test_ask_json_gives_none_when_no_model_returns_json(settings, db):
    add_model(db, "a", 0.0)
    assert await router_for(settings, db, Recorder({"a": "prose only"})).ask_json("t", "q") is None


# --- the agent rung ---------------------------------------------------------------------------------------------------
async def test_the_agent_answer_is_checked_with_accept_and_recorded_as_a_free_agent_call(settings, db):
    router = router_for(settings, db, Recorder())
    questions: list[tuple[str, str]] = []

    async def agent(purpose, question):
        questions.append((purpose, question))
        return "7"

    router.agent_askers["r1"] = agent
    assert router.can_ask_text("r1") and not router.text_enabled
    assert await router.ask_text("pick", "which?", run_id="r1", accept=str.isdigit) == "7"
    assert questions == [("pick", "which?")]
    [row] = db.query("SELECT tier, model, cost_usd, tokens_in FROM ai_usage")
    assert row == {"tier": "agent", "model": "coding-agent", "cost_usd": 0.0, "tokens_in": 0}


async def test_an_agent_answer_that_fails_accept_is_not_returned_but_still_counts_as_a_question(settings, db):
    router = router_for(settings, db, Recorder(), agent_max_questions=2)

    async def agent(purpose, question):
        return "words"

    router.agent_askers["r1"] = agent
    assert await router.ask_text("t", "q", run_id="r1", accept=str.isdigit) is None
    assert router._agent_questions["r1"] == 1
    assert router.explain_failure("r1") == "no text model is configured"


async def test_an_agent_that_has_no_answer_gives_none(settings, db):
    router = router_for(settings, db, Recorder())

    async def agent(purpose, question):
        return None

    router.agent_askers["r1"] = agent
    assert await router.ask_text("t", "q", run_id="r1") is None


async def test_the_agent_is_skipped_when_the_caller_forbids_it_or_help_is_off_or_the_cap_is_reached(settings, db):
    asked: list[str] = []

    async def agent(purpose, question):
        asked.append(question)
        return "answer"

    router = router_for(settings, db, Recorder(), agent_max_questions=1)
    router.agent_askers["r1"] = agent
    assert await router.ask_text("t", "q1", run_id="r1", ask_agent=False) is None
    assert asked == []
    assert await router.ask_text("t", "q2", run_id="r1") == "answer"
    assert not router.can_ask_text("r1")  # the cap of one question is used
    assert await router.ask_text("t", "q3", run_id="r1") is None
    assert asked == ["q2"]
    helpless = router_for(settings, db, Recorder(), agent_help=False)
    helpless.agent_askers["r1"] = agent
    assert not helpless.can_ask_text("r1") and await helpless.ask_text("t", "q4", run_id="r1") is None


async def test_the_agent_question_count_is_per_run_and_forget_run_resets_it(settings, db):
    async def agent(purpose, question):
        return "yes"

    router = router_for(settings, db, Recorder(), agent_max_questions=1)
    router.agent_askers["r1"] = agent
    router.agent_askers["r2"] = agent
    await router.ask_text("t", "q", run_id="r1")
    assert not router.can_ask_text("r1") and router.can_ask_text("r2")
    router.forget_run("r1")
    assert "r1" not in router.agent_askers and not router.can_ask_text("r1")  # the agent itself is gone
    assert router._agent_questions == {}


# --- vision -----------------------------------------------------------------------------------------------------------
async def test_vision_questions_go_only_to_vision_capable_models_with_a_small_jpeg(settings, db):
    add_model(db, "reads-only", 0.0, kind="text")
    add_model(db, "looks", 0.1, kind="vision")
    rec = Recorder({"looks": "a red square"})
    router = router_for(settings, db, rec, vision_max_side=32)
    assert await router.ask_vision("look", "what is it?", png((200, 100)), run_id="r1") == "a red square"
    assert rec.asked == ["looks"]
    content = rec.bodies[0]["messages"][-1]["content"]
    assert content[0] == {"type": "text", "text": "what is it?"}
    url = content[1]["image_url"]["url"]
    sent = Image.open(io.BytesIO(base64.b64decode(url.removeprefix("data:image/jpeg;base64,"))))
    assert (sent.format, sent.size) == ("JPEG", (32, 16))
    assert db.query("SELECT tier FROM ai_usage") == [{"tier": "vision"}]


async def test_vision_without_a_model_or_agent_gives_none_and_off_mode_never_looks(settings, db):
    add_model(db, "reads-only", 0.0)
    assert await router_for(settings, db, Recorder()).ask_vision("t", "q", png()) is None
    add_model(db, "looks", 0.0, kind="vision")
    rec = Recorder({"looks": "seen"})
    off = router_for(settings, db, rec, ai_mode="off")
    assert await off.ask_vision("t", "q", png(), run_id="r1") is None
    assert rec.bodies == []


async def test_the_same_image_and_question_is_answered_from_the_cache_but_another_image_is_not(settings, db):
    add_model(db, "looks", 0.0, kind="vision")
    rec = Recorder({"looks": "seen"})
    router = router_for(settings, db, rec)
    await router.ask_vision("t", "q", png((20, 20)))
    await router.ask_vision("t", "q", png((20, 20)))
    await router.ask_vision("t", "q", png((30, 30)))
    assert rec.asked == ["looks", "looks"]


async def test_an_agent_that_can_view_images_is_shown_a_downscaled_file_when_no_vision_model_exists(settings, db):
    router = router_for(settings, db, Recorder(), vision_max_side=40)
    shown: list[tuple[str, str, str]] = []

    async def looker(purpose, question, path):
        shown.append((purpose, question, path))
        return "a button"

    router.look_askers["r1"] = looker
    router.agent_askers["r1"] = looker  # availability needs the run to have an agent registered
    assert router.can_look("r1") and not router.can_look("r2")
    assert await router.ask_vision("look", "what?", png((400, 200)), run_id="r1") == "a button"
    [(purpose, question, path)] = shown
    assert (purpose, question) == ("look", "what?")
    assert path == str(settings.artifacts_dir / "r1" / "look-1.jpg")
    assert Image.open(path).size == (40, 20)
    assert db.query("SELECT tier, model FROM ai_usage") == [{"tier": "agent", "model": "coding-agent"}]


async def test_the_image_agent_is_capped_like_the_text_agent_and_its_answer_goes_through_accept(settings, db):
    router = router_for(settings, db, Recorder(), agent_max_questions=2)

    async def looker(purpose, question, path):
        return "maybe"

    router.look_askers["r1"] = looker
    router.agent_askers["r1"] = looker
    assert await router.ask_vision("t", "q", png(), run_id="r1", accept=lambda a: a == "yes") is None
    assert await router.ask_vision("t", "q", png(), run_id="r1") == "maybe"
    assert await router.ask_vision("t", "q", png(), run_id="r1") is None  # two questions used
    assert sorted(p.name for p in (settings.artifacts_dir / "r1").iterdir()) == ["look-1.jpg", "look-2.jpg"]
