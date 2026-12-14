import json

import httpx

from leanqa.ai.client import normalize_base_url
from leanqa.ai.router import AiRouter, parse_json
from leanqa.config import Settings


def make(settings: Settings, db, replies: dict[str, str], calls: list[str], **overrides) -> AiRouter:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["model"])
        return httpx.Response(200, json={
            "choices": [{"message": {"content": replies.get(body["model"], "")}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
        })

    s = settings.model_copy(update={"ai_mode": "minimal", **overrides})
    return AiRouter(s, db, transport=httpx.MockTransport(handler))


def add_model(db, name, price, kind="text"):
    db.insert("models", {"name": name, "kind": kind, "base_url": "https://example.test/v1", "api_key": "k",
                         "model": name, "price_in": price, "price_out": price, "enabled": True})


async def test_off_mode_never_calls_a_model(settings, db):
    calls: list[str] = []
    add_model(db, "cheap", 0.1)
    router = make(settings, db, {"cheap": "hi"}, calls, ai_mode="off")
    assert await router.ask_text("t", "question") is None
    assert not router.text_enabled and calls == []


async def test_cheapest_first_then_climbs_only_when_needed(settings, db):
    calls: list[str] = []
    add_model(db, "pricey", 5.0)
    add_model(db, "cheap", 0.1)
    add_model(db, "free-local", 0.0)
    router = make(settings, db, {"free-local": "not json", "cheap": '{"id": "7"}', "pricey": '{"id": "9"}'}, calls)
    assert await router.ask_json("heal", "which one?", run_id="r1") == {"id": "7"}
    assert calls == ["free-local", "cheap"]  # the expensive model was never needed


async def test_identical_question_is_free_the_second_time(settings, db):
    calls: list[str] = []
    add_model(db, "cheap", 1.0)
    router = make(settings, db, {"cheap": "answer"}, calls)
    assert await router.ask_text("t", "same question", run_id="r1") == "answer"
    assert await router.ask_text("t", "same question", run_id="r2") == "answer"
    assert calls == ["cheap"]
    rows = db.query("SELECT run_id, cached, cost_usd FROM ai_usage ORDER BY id")
    assert rows[0]["cost_usd"] > 0 and rows[1] == {"run_id": "r2", "cached": True, "cost_usd": 0.0}


async def test_budget_stops_paid_models_but_not_free_ones(settings, db):
    calls: list[str] = []
    add_model(db, "paid", 1000.0)  # 1000 input tokens cost $1
    add_model(db, "local", 0.0)
    router = make(settings, db, {"paid": "paid answer", "local": ""}, calls, ai_budget_usd=0.5)
    assert await router.ask_text("t", "first", run_id="r1") == "paid answer"
    assert await router.ask_text("t", "second", run_id="r1") is None  # budget spent, local model had no answer
    assert calls == ["local", "paid", "local"]


async def test_agent_is_the_last_rung_and_is_capped(settings, db):
    calls: list[str] = []
    add_model(db, "cheap", 0.1)
    router = make(settings, db, {"cheap": "unusable"}, calls, agent_max_questions=1)
    asked: list[str] = []

    async def agent(purpose: str, question: str) -> str:
        asked.append(question)
        return '{"id": "3"}'

    router.agent_askers["r1"] = agent
    assert await router.ask_json("heal", "q1", run_id="r1") == {"id": "3"}
    assert await router.ask_json("heal", "q2", run_id="r1") is None  # only one question per run allowed here
    assert asked == ["q1"] and calls == ["cheap", "cheap"]


async def test_vision_uses_vision_models_and_shrinks_images(settings, db):
    import io

    from PIL import Image

    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sizes.append(len(body["messages"][-1]["content"][1]["image_url"]["url"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"bad": true}'}}], "usage": {}})

    add_model(db, "text-only", 0.0)
    add_model(db, "eyes", 0.1, kind="vision")
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal", "vision_max_side": 256}), db,
                      transport=httpx.MockTransport(handler))
    big = io.BytesIO()
    Image.effect_noise((2000, 1500), 80).save(big, format="PNG")
    assert await router.ask_vision("quality", "blurry?", big.getvalue()) == '{"bad": true}'
    assert len(sizes) == 1 and sizes[0] < len(big.getvalue()) / 10


def test_parse_json_is_tolerant():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Sure! {"a": [1, 2]} hope that helps') == {"a": [1, 2]}
    assert parse_json("no json here") is None and parse_json(None) is None


async def test_analytics_counts_cached_answers(settings, db):
    from leanqa.core import LeanQA

    calls: list[str] = []
    add_model(db, "cheap", 1.0)
    router = make(settings, db, {"cheap": "answer"}, calls)
    for _ in range(4):
        await router.ask_text("t", "same question", project_id="p1")
    ai = LeanQA(settings, db).analytics("p1")["ai"]
    assert (ai["calls"], ai["cached"], len(calls)) == (4, 3, 1)
    assert ai["by_model"][0]["cached"] == 3 and ai["total_cost_usd"] > 0


async def test_a_model_that_answers_404_is_not_asked_again_in_the_run(settings, db):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["model"])
        if body["model"] == "gone":
            return httpx.Response(404, json={"error": {"message": "This model models/gone is not found"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    add_model(db, "gone", 0.0)
    add_model(db, "works", 0.1)
    router = AiRouter(settings.model_copy(update={"ai_mode": "minimal"}), db, transport=httpx.MockTransport(handler))
    assert await router.ask_text("t", "first", run_id="r1") == "ok"
    assert await router.ask_text("t", "second", run_id="r1") == "ok"
    assert calls == ["gone", "works", "works"]
    assert await router.ask_text("t", "third", run_id="r2") == "ok"  # a new run tries it again
    assert calls[-2:] == ["gone", "works"]


def test_model_addresses_are_normalised():
    google = "https://generativelanguage.googleapis.com/v1beta"
    assert normalize_base_url(google) == google + "/openai"
    assert normalize_base_url(google + "/openai/") == google + "/openai"
    assert normalize_base_url(google + "/openai/chat/completions") == google + "/openai"
    assert normalize_base_url("http://localhost:11434/v1/") == "http://localhost:11434/v1"
