"""Round 23: reading text in images. Local OCR first, then a vision model, then the agent, then a clear 'not read'."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont

from leanqa.ai import ocr

FONTS = ("/System/Library/Fonts/Supplemental/Arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf")


def picture(lines: list[str], size: tuple[int, int] = (720, 200), fmt: str = "PNG") -> bytes:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font: Any = None
    for path in FONTS:
        if Path(path).exists():
            font = ImageFont.truetype(path, 40)
            break
    font = font or ImageFont.load_default(size=40)
    for index, text in enumerate(lines):
        draw.text((24, 24 + index * 70), text, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format=fmt)
    return out.getvalue()


class FakeDb:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def one(self, sql: str, params: list[Any]) -> dict[str, Any] | None:
        return self.rows.get(params[0])

    def insert(self, table: str, row: dict[str, Any]) -> None:
        assert table == "ai_cache"
        self.rows[row["key"]] = row


class FakeRouter:
    """The router's surface that OCR uses: a cache, whether a vision model or a looking agent is there, and asking."""

    def __init__(self, vision: bool = False, look: bool = False, answer: str | None = None) -> None:
        self.db = FakeDb()
        self.vision_enabled = vision
        self.look = look
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    def can_look(self, run_id: str = "") -> bool:
        return self.vision_enabled or self.look

    async def ask_vision(self, purpose: str, question: str, image: bytes, **kw: Any) -> str | None:
        self.asked.append((purpose, question))
        Image.open(io.BytesIO(image))  # what the rung receives is an image it can open
        return self.answer

    def explain_failure(self, run_id: str = "") -> str:
        return "no model gave a usable answer"


local = pytest.mark.skipif(not ocr.local_available(), reason="the ocr extra is not installed")


@local
async def test_local_ocr_reads_the_text_of_a_generated_image_with_its_places():
    result = await ocr.read_text(picture(["Summer Sale 40% off", "Order now"]), FakeRouter())
    assert result.engine == ocr.LOCAL_ENGINE and result.read and not result.cached
    assert "Summer Sale 40% off" in result.text and "Order now" in result.text
    first = result.lines[0]
    assert first["score"] >= ocr.MIN_SCORE and len(first["box"]) == 4 and first["box"][2] > first["box"][0]


@local
async def test_the_same_image_is_read_once_and_then_comes_from_the_cache():
    router = FakeRouter()
    image = picture(["Free shipping today"])
    first = await ocr.read_text(image, router)
    second = await ocr.read_text(image, router)
    assert not first.cached and second.cached and second.text == first.text
    assert len(router.db.rows) == 1
    stored = json.loads(next(iter(router.db.rows.values()))["response"])
    assert stored["text"] == first.text


@local
async def test_a_jpeg_and_a_large_image_are_read_too():
    result = await ocr.read_text(picture(["Checkout"], size=(3600, 900), fmt="JPEG"), FakeRouter())
    assert "Checkout" in result.text


@local
async def test_a_blank_image_is_read_as_no_text_not_as_a_failure():
    result = await ocr.read_text(picture([]), FakeRouter())
    assert result.read and result.text == "" and result.lines == []


async def test_without_the_extra_and_without_models_nothing_is_read_and_the_note_says_how(monkeypatch):
    monkeypatch.setattr(ocr, "local_available", lambda: False)
    router = FakeRouter()
    result = await ocr.read_text(picture(["Hello"]), router)
    assert not result.read and result.text == "" and "leanqa[ocr]" in result.note
    assert router.asked == []  # nobody is asked when nobody can look


async def test_without_the_extra_a_vision_model_reads_the_image(monkeypatch):
    monkeypatch.setattr(ocr, "local_available", lambda: False)
    router = FakeRouter(vision=True, answer="  Hello\n\n  World  \n")
    result = await ocr.read_text(picture(["Hello", "World"]), router, run_id="r1", purpose="expect_image_text")
    assert result.engine == "vision-model" and result.text == "Hello\nWorld"
    assert router.asked and router.asked[0][0] == "expect_image_text" and "Transcribe" in router.asked[0][1]


async def test_without_the_extra_or_a_vision_model_the_agent_that_views_images_reads_it(monkeypatch):
    monkeypatch.setattr(ocr, "local_available", lambda: False)
    router = FakeRouter(look=True, answer="Hello")
    result = await ocr.read_text(picture(["Hello"]), router, run_id="r1")
    assert result.engine == "agent" and result.text == "Hello"


async def test_a_rung_that_gives_no_answer_ends_in_a_note_not_an_error(monkeypatch):
    monkeypatch.setattr(ocr, "local_available", lambda: False)
    result = await ocr.read_text(picture(["Hello"]), FakeRouter(vision=True, answer=None), run_id="r1")
    assert not result.read and "no usable answer" in result.note


async def test_bytes_that_are_not_an_image_are_a_note():
    result = await ocr.read_text(b"not an image", FakeRouter())
    assert not result.read and "not an image" in result.note


async def test_a_local_engine_that_fails_to_start_falls_through_to_the_next_rung(monkeypatch):
    monkeypatch.setattr(ocr, "local_available", lambda: True)
    monkeypatch.setattr(ocr, "_engine", None)
    monkeypatch.setattr(ocr, "_engine_error", "")

    def broken() -> Any:
        ocr._engine_error = "onnxruntime could not load"  # what _build_engine records on a broken install
        return None

    monkeypatch.setattr(ocr, "_build_engine", broken)
    router = FakeRouter(vision=True, answer="Hello")
    result = await ocr.read_text(picture(["Hello"]), router, run_id="r1")
    assert result.engine == "vision-model" and "failed to start" in result.note
    assert ocr.status(router)[0] == "vision"


def test_status_names_the_rung_that_reads_images(monkeypatch):
    monkeypatch.setattr(ocr, "_engine_error", "")
    monkeypatch.setattr(ocr, "local_available", lambda: True)
    assert ocr.status(None)[0] == "local"
    monkeypatch.setattr(ocr, "local_available", lambda: False)
    assert ocr.status(None) == ("none", ocr.status(FakeRouter())[1])
    assert "leanqa[ocr]" in ocr.status(None)[1]
    assert ocr.status(FakeRouter(vision=True))[0] == "vision"
    assert ocr.status(FakeRouter(look=True), run_id="r1")[0] == "agent"
    assert ocr.status(FakeRouter(look=True))[0] == "none"  # an agent is asked only within its own run


async def test_get_ai_status_says_who_reads_text_in_images(settings, db, monkeypatch):
    from leanqa.core import LeanQA
    from leanqa.mcp.server import build_mcp

    monkeypatch.setattr(ocr, "local_available", lambda: False)
    core = LeanQA(settings, db)
    try:
        content = (await build_mcp(core).call_tool("get_ai_status", {})).content
    finally:
        await core.shutdown()
    text = content[0].text
    assert "Text in images (OCR): no local OCR" in text and "leanqa[ocr]" in text


def page_with(text: str, size: tuple[int, int], at: tuple[int, int]) -> bytes:
    page = Image.new("RGB", size, "white")
    page.paste(Image.open(io.BytesIO(picture([text]))), at)
    out = io.BytesIO()
    page.save(out, format="PNG")
    return out.getvalue()


@local
async def test_a_long_page_is_read_in_tiles_and_a_line_across_a_seam_is_kept_once():
    # 1120 is where the second tile starts: the line lies in both tiles
    result = await ocr.read_text(page_with("Checkout", (1280, 3000), (200, ocr.TILE - ocr.OVERLAP + 30)),
                                 FakeRouter())
    assert result.text == "Checkout"
    far = await ocr.read_text(page_with("Checkout", (1280, 6000), (300, 5000)), FakeRouter())
    assert far.text == "Checkout" and far.lines[0]["box"][1] > 4900  # its place on the page, not in its tile


def test_tiles_cover_every_pixel_and_a_huge_page_is_scaled_to_the_tile_cap():
    for length in (1, 1280, 1281, 3000, 6000):
        starts = ocr._starts(length)
        assert starts[0] == 0 and starts[-1] + min(ocr.TILE, length) == length
        assert all(b - a <= ocr.TILE - ocr.OVERLAP for a, b in zip(starts, starts[1:], strict=False))
    huge = ocr._fit(Image.new("RGB", (1280, 60000), "white"))
    assert len(ocr._starts(huge.width)) * len(ocr._starts(huge.height)) <= ocr.MAX_TILES
    wide = ocr._fit(Image.new("RGB", (5000, 800), "white"))
    assert wide.width <= ocr.MAX_WIDTH
    small = Image.new("RGB", (300, 200), "white")
    assert ocr._fit(small) is small  # never scaled up


async def test_a_free_check_stops_after_local_ocr_and_get_artifact_never_asks_the_agent(monkeypatch):
    monkeypatch.setattr(ocr, "local_available", lambda: False)
    router = FakeRouter(vision=True, answer="Hello")
    free = await ocr.read_text(picture(["Hello"]), router, run_id="r1", models=False)
    assert not free.read and "stays free" in free.note and "leanqa[ocr]" in free.note and router.asked == []
    looker = FakeRouter(look=True, answer="Hello")
    asked_by_agent = await ocr.read_text(picture(["Hello"]), looker, run_id="r1", agent=False)
    assert not asked_by_agent.read and "agent is not asked" in asked_by_agent.note and looker.asked == []
    assert (await ocr.read_text(picture(["Hello"]), router, run_id="r1", agent=False)).engine == "vision-model"


def test_two_pieces_of_one_printed_line_are_read_left_to_right_whatever_their_tops():
    # Some fonts make the engine cut one line in two pieces whose tops differ by a pixel: the right half must not
    # come first (a fixed grid of rows put "40% off" before "Summer Sale").
    right = {"text": "40% off", "score": 1.0, "box": [330, 59, 520, 100]}
    left = {"text": "Summer Sale", "score": 1.0, "box": [24, 60, 310, 101]}
    below = {"text": "Ends Friday", "score": 1.0, "box": [24, 120, 300, 160]}
    assert [line["text"] for line in ocr._reading_order([below, right, left])] == [
        "Summer Sale", "40% off", "Ends Friday"]
    # look-alike: two lines one under the other stay two rows, top first, even when the lower one starts further left
    upper = {"text": "Total", "score": 1.0, "box": [200, 10, 300, 40]}
    lower = {"text": "Card declined", "score": 1.0, "box": [20, 44, 300, 74]}
    assert [line["text"] for line in ocr._reading_order([lower, upper])] == ["Total", "Card declined"]
