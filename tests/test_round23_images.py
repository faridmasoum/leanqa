"""Round 23: what a picture costs the page (weight for its size, format, animation, reserved space, lazy loading) and
the text inside pictures that a screen reader cannot read. One page that must be flagged and a look-alike that must
stay clean for every rule."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import Any

import pytest

from leanqa.ai import ocr
from leanqa.core import LeanQA
from leanqa.engine.checks import page as page_checks
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round23" / "images_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}
needs_ocr = pytest.mark.skipif(not ocr.local_available(), reason="local OCR (leanqa[ocr]) is not installed")


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round23_images_server", FIXTURE)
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


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)])
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def visit(*paths: str) -> str:
    steps = "".join(f"  - goto: {path}\n  - audit: [images]\n" for path in paths)
    return f"name: Pictures\nsteps:\n{steps}"


async def audited(core: LeanQA, base: str, *paths: str) -> dict:
    return await run(core, base, visit(*paths))


def filed(detail: dict, rule: str | None = None) -> list[dict[str, Any]]:
    """The issues of the new picture rules (the older per-image findings carry no rule)."""
    return [i for i in detail["issues"] if i["kind"] == "image" and i["details"].get("rule")
            and (rule is None or i["details"]["rule"] == rule)]


def listed(issue: dict) -> list[str]:
    return [i["src"].rsplit("/", 1)[-1] for i in issue["details"]["images"]]


def log_lines(core: LeanQA, detail: dict) -> list[str]:
    return [e.get("message", "") for e in core.db.run_events(detail["id"])]


# --- weight for the shown size ----------------------------------------------------------------------------------
async def test_a_file_made_for_a_larger_box_is_filed_and_the_same_file_at_its_size_is_not(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/heavy"), "heavy-for-size")
    assert issue["severity"] == "low" and listed(issue) == ["detail.jpg"]
    assert issue["details"]["images"][0]["bytes_per_pixel"] > page_checks.HEAVY_BYTES_PER_PIXEL
    assert "bytes for every pixel" in issue["description"]
    assert filed(await audited(core, base, "/fitting")) == []  # 69 KB, 0.6 byte per pixel: a normal photo


async def test_a_file_the_network_audit_already_flags_is_not_filed_twice(core, site, monkeypatch):
    _, base = site
    monkeypatch.setattr(page_checks.net, "IMAGE_LOW_BYTES", 40 * 1024)  # the 69 KB file is now the network rule's
    assert filed(await audited(core, base, "/heavy"), "heavy-for-size") == []


# --- format ------------------------------------------------------------------------------------------------------
async def test_a_large_png_is_one_info_note_and_the_webp_twin_is_clean(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/oldformat"))
    assert issue["details"]["rule"] == "old-format" and issue["severity"] == "info"
    assert listed(issue) == ["smooth.png"] and issue["details"]["images"][0]["format"] == "PNG"
    assert filed(await audited(core, base, "/newformat")) == []


async def test_an_animated_gif_is_its_own_rule_and_a_still_or_tiny_gif_is_not(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/gif"))
    assert issue["details"]["rule"] == "animated-gif" and issue["severity"] == "low"
    assert listed(issue) == ["anim.gif"] and "video" in issue["description"]
    assert filed(await audited(core, base, "/gif-small")) == []
    (still,) = filed(await audited(core, base, "/gif-still"))  # one frame: only the format is old
    assert still["details"]["rule"] == "old-format" and listed(still) == ["still.gif"]


# --- reserved space ----------------------------------------------------------------------------------------------
async def test_a_picture_with_no_reserved_space_is_filed_and_three_ways_of_reserving_it_are_clean(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/nodims"))
    assert issue["details"]["rule"] == "no-dimensions" and issue["severity"] == "low"
    assert listed(issue) == ["soft.jpg"]
    assert filed(await audited(core, base, "/dims")) == []  # attributes, aspect-ratio and a fixed box


async def test_the_measured_layout_shift_is_named_when_the_speed_audit_ran(core, site):
    _, base = site
    detail = await run(core, base, "name: Pictures\nsteps:\n  - goto: /nodims\n  - audit: [perf, images]\n")
    (issue,) = filed(detail, "no-dimensions")
    assert "layout shift of" in issue["description"] and issue["details"]["cls"] is not None
    plain = await audited(core, base, "/nodims")
    assert "layout shift of" not in filed(plain, "no-dimensions")[0]["description"]


# --- lazy loading ------------------------------------------------------------------------------------------------
async def test_a_heavy_picture_far_below_the_fold_with_no_lazy_loading_is_info_and_the_lazy_one_is_clean(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/eager-far"))
    assert issue["details"]["rule"] == "eager-below-fold" and issue["severity"] == "info"
    assert len(issue["details"]["images"]) == 1 and issue["details"]["images"][0]["top"] > 3000
    assert filed(await audited(core, base, "/lazy-far")) == []  # lazy, and a 9 KB eager one too light to matter
    assert filed(await audited(core, base, "/small-far")) == []


async def test_a_lazy_picture_in_the_first_screen_is_filed_and_an_eager_one_is_not(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/lazy-hero"))
    assert issue["details"]["rule"] == "lazy-first-screen" and issue["severity"] == "low"
    assert listed(issue) == ["detail.jpg"] and "largest paint" in issue["description"]
    assert filed(await audited(core, base, "/lazy-far")) == []  # eager hero, lazy far picture


# --- text inside pictures ----------------------------------------------------------------------------------------
@needs_ocr
async def test_text_in_a_picture_with_no_alternative_is_low_and_medium_when_the_picture_is_a_link(core, site):
    _, base = site
    (plain,) = filed(await audited(core, base, "/text"), "text-in-image")
    assert plain["severity"] == "low" and plain["title"] == "Text inside an image has no text alternative"
    item = plain["details"]["images"][0]
    assert "summer sale" in item["text"].lower() and len(item["text"]) <= 80 and item["score"] >= 0.8
    assert "Summer sale" in plain["description"] or "summer sale" in plain["description"].lower()
    (empty,) = filed(await audited(core, base, "/text-empty-alt"), "text-in-image")
    assert empty["severity"] == "low"
    (link,) = filed(await audited(core, base, "/text-link"), "text-in-image")
    assert link["severity"] == "medium" and link["details"]["images"][0]["control"] == "link"
    assert "inside a link" in link["description"]


@needs_ocr
@pytest.mark.parametrize("path", ["/text-alt", "/text-label", "/text-caption", "/text-named-link",
                                  "/text-decorative", "/text-none", "/text-small"])
async def test_a_picture_with_an_alternative_or_without_text_or_hidden_from_readers_stays_clean(core, site, path):
    _, base = site
    assert filed(await audited(core, base, path), "text-in-image") == []


@needs_ocr
async def test_text_in_a_background_picture_is_found_and_a_plain_or_labelled_one_is_not(core, site):
    _, base = site
    (issue,) = filed(await audited(core, base, "/text-background"), "text-in-image")
    assert issue["details"]["images"][0]["kind"] == "background" and issue["severity"] == "low"
    assert filed(await audited(core, base, "/text-background-plain"), "text-in-image") == []
    assert filed(await audited(core, base, "/text-background-labelled"), "text-in-image") == []


@needs_ocr
async def test_a_page_reads_at_most_six_pictures_and_says_how_many_it_left(core, site, monkeypatch):
    _, base = site
    reads: list[int] = []
    real = ocr.read_text

    async def spy(image, *args, **kwargs):
        reads.append(len(image))
        assert kwargs["models"] is False and kwargs["purpose"] == "image_text"  # local only: it stays free
        return await real(image, *args, **kwargs)

    monkeypatch.setattr(ocr, "read_text", spy)
    detail = await audited(core, base, "/many")
    assert len(reads) == page_checks.TEXT_PER_PAGE == 6
    (issue,) = filed(detail, "text-in-image")
    assert len(issue["details"]["images"]) == 6
    assert any("3 picture(s) not read" in line for line in log_lines(core, detail))


@needs_ocr
async def test_a_run_reads_at_most_its_limit_and_a_picture_seen_twice_is_read_once(core, site, monkeypatch):
    _, base = site
    reads: list[int] = []
    real = ocr.read_text

    async def spy(image, *args, **kwargs):
        reads.append(len(image))
        return await real(image, *args, **kwargs)

    monkeypatch.setattr(ocr, "read_text", spy)
    monkeypatch.setattr(page_checks, "TEXT_PER_RUN", 7)
    detail = await audited(core, base, "/many", "/many-again")
    # six on the first page; the second page has promo-4 and promo-5 (read already), 6, 7, 8 and a new banner
    # picture: only one more read fits under the run's limit of 7
    assert len(reads) == 7
    assert any("not read: the limit is" in line for line in log_lines(core, detail))


# --- without the extra --------------------------------------------------------------------------------------------
async def test_without_local_ocr_the_rule_is_not_run_the_coverage_says_why_and_no_model_is_asked(
        core, site, monkeypatch):
    _, base = site
    monkeypatch.setattr(ocr, "local_available", lambda: False)

    async def forbidden(*args, **kwargs):
        raise AssertionError("no text is read without the local engine")

    monkeypatch.setattr(ocr, "read_text", forbidden)
    detail = await audited(core, base, "/text", "/text-link")
    assert filed(detail, "text-in-image") == []
    coverage = detail["summary"]["coverage"]["pages"]
    skipped = [p for p in coverage if "image-text" in str(p.get("skipped", ""))]
    assert len(skipped) == 2 and all("leanqa[ocr]" in str(p["skipped"]) for p in skipped), coverage
    notes = [line for line in log_lines(core, detail) if "was not read" in line and "leanqa[ocr]" in line]
    assert len(notes) == 1  # once per run, however many pages


def test_the_reading_is_judged_on_words_letters_and_confidence():
    line = {"text": "Summer sale starts now", "score": 0.95}
    assert page_checks.text_in_image([line]) is not None
    assert page_checks.text_in_image([{"text": "Summer sale starts now", "score": 0.7}]) is None  # not sure enough
    assert page_checks.text_in_image([{"text": "Sale", "score": 0.99}]) is None  # one word of four letters
    assert page_checks.text_in_image([{"text": "Registration", "score": 0.99}]) is not None  # twelve letters
    assert page_checks.text_in_image([{"text": "A 1 7 | -", "score": 0.99}]) is None  # no word at all
    assert page_checks.text_in_image([]) is None
