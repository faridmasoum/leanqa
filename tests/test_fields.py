"""Fields that answer as you type: the requests a field starts are waited for and a suggestion is chosen, so forms
that only accept a picked entry (an id next to the text) are filled the way a person fills them."""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from leanqa.core import LeanQA
from leanqa.engine import fields, js, netwatch
from leanqa.engine.checks import forms
from leanqa.engine.netwatch import NetWatch
from leanqa.engine.testdata import TestData
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "fields" / "server.py"


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("fields_fixture", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    httpd = module.make_server(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", module
    httpd.shutdown()


@pytest.fixture
async def page():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context()
        await context.add_init_script(js.HELPERS)
        tab = await context.new_page()
        yield tab
        await browser.close()


class Memory:
    """The few parts of a run context the field memory uses."""

    def __init__(self) -> None:
        self.project = {"id": "p1"}
        self.rows: dict[str, str] = {}
        self.logs: list[str] = []
        self.db = self

    def one(self, _sql: str, args: list[str]):
        return {"value": self.rows[args[0]]} if args[0] in self.rows else None

    def execute(self, _sql: str, args: list[str]) -> None:
        self.rows[args[0]] = args[1]

    def option(self, _key: str, default=None):
        return default

    def log(self, text: str) -> None:
        self.logs.append(text)


async def value_of(page, selector: str) -> str:
    return await page.locator(selector).input_value()


# --- the network tracker -------------------------------------------------------------------------------------------
async def test_settle_waits_for_a_request_that_starts_after_typing(page, site):
    base, _ = site
    await page.goto(base + "/combo")
    net = NetWatch.of(page)
    mark = net.mark()
    await page.evaluate("() => setTimeout(() => fetch('/api/cities?q=ta'), 200)")  # a debounced search
    began = time.monotonic()
    activity = await net.settle(mark, grace_ms=500, timeout_ms=5000)
    assert activity.started == 1 and "/api/cities?q=ta" in activity.urls[0]
    assert time.monotonic() - began >= 0.55  # 0.2 s debounce + 0.4 s answer
    assert not net.busy()


async def test_settle_returns_after_the_grace_period_when_nothing_starts(page, site):
    base, _ = site
    await page.goto(base + "/plain")
    net = NetWatch.of(page)
    began = time.monotonic()
    activity = await net.settle(net.mark(), grace_ms=150)
    assert not activity and time.monotonic() - began < 0.5


async def test_a_long_poll_does_not_block_waiting(page, site, monkeypatch):
    base, _ = site
    monkeypatch.setattr(netwatch, "LONG_S", 0.1)
    await page.goto(base + "/plain")
    net = NetWatch.of(page)
    await page.evaluate("() => { fetch('/api/cities?q=a'); }")
    await page.wait_for_timeout(50)
    began = time.monotonic()
    await net.idle(3000)
    assert time.monotonic() - began < 0.35


# --- one field ----------------------------------------------------------------------------------------------------
async def test_a_combobox_gets_an_entry_picked_after_its_search_answers(page, site):
    base, _ = site
    await page.goto(base + "/combo")
    outcome = await fields.smart_fill(page, page.locator("#city"), "Tabr", hint={"name": "city_text"})
    assert outcome.kind == "picked" and outcome.picked == "Tabriz", outcome
    assert await value_of(page, "#city_id") == "2"
    assert any("/api/cities?q=Tabr" in u for u in outcome.requests)


async def test_a_made_up_value_that_finds_nothing_is_searched_again_shorter(page, site):
    base, _ = site
    await page.goto(base + "/strict")
    outcome = await fields.smart_fill(page, page.locator("#branch"), "Lake Jessicamouth", hint={"name": "branch_text"})
    assert outcome.kind == "picked" and outcome.query == "Lak", outcome
    assert await value_of(page, "#branch_id") == "9"  # Lakewood


async def test_a_search_with_no_aria_that_listens_to_key_presses(page, site):
    base, _ = site
    await page.goto(base + "/keyup")
    outcome = await fields.smart_fill(page, page.locator("#product"), "Desk", hint={"name": "product_text"})
    assert outcome.kind == "picked" and outcome.picked == "Desk Pro", outcome
    assert await value_of(page, "#product_id") == "p1"


async def test_a_datalist_value_comes_from_its_options(page, site):
    base, _ = site
    await page.goto(base + "/datalist")
    outcome = await fields.smart_fill(page, page.locator("#colour"), "gre")
    assert outcome.kind == "picked" and await value_of(page, "#colour") == "Green"


async def test_values_meant_to_be_wrong_are_not_replaced_by_a_suggestion(page, site):
    base, _ = site
    await page.goto(base + "/combo")
    outcome = await fields.smart_fill(page, page.locator("#city"), "Tab", pick=False)
    assert outcome.kind == "waited" and outcome.requests
    assert await value_of(page, "#city") == "Tab" and await value_of(page, "#city_id") == ""


async def test_a_plain_field_is_learned_and_then_costs_no_wait(page, site):
    base, _ = site
    await page.goto(base + "/plain")
    memory = Memory()
    began = time.monotonic()
    first = await fields.smart_fill(page, page.locator("#n"), "Ada Lovelace", ctx=memory, hint={"name": "name"})
    probe = time.monotonic() - began
    assert first.kind == "plain" and await value_of(page, "#n") == "Ada Lovelace"
    assert any(json.loads(v)["kind"] == "plain" for v in memory.rows.values())
    began = time.monotonic()
    await fields.smart_fill(page, page.locator("#n"), "Grace Hopper", ctx=memory, hint={"name": "name"})
    assert time.monotonic() - began < probe and await value_of(page, "#n") == "Grace Hopper"


async def test_a_select_drawn_by_a_library_is_opened_searched_and_chosen(page, site):
    base, _ = site
    await page.goto(base + "/select2")
    form = (await page.evaluate(js.FORMS, {}))[0]
    region = next(f for f in form["fields"] if f["name"] == "region")
    assert region["widget"] == "select2" and region["opener"]
    outcome = await fields.choose_widget(page, region)
    assert outcome.kind == "picked" and outcome.picked.endswith("North"), outcome
    assert (await value_of(page, "#region")).endswith("North")


async def test_a_dependent_select_is_filled_after_its_options_arrive(page, site):
    base, _ = site
    await page.goto(base + "/cascade")
    form = (await page.evaluate(js.FORMS, {}))[0]
    await forms._fill(page, form, TestData("en_US").valid)
    assert await value_of(page, "#country") == "IR"
    assert await value_of(page, "#state") == "Tehran Province"


# --- a whole run --------------------------------------------------------------------------------------------------
@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def test_form_checks_get_every_suggesting_form_accepted(core, site):
    base, module = site
    module.STATE["saved"].clear()
    project = await core.create_project(base_url=base)
    core.update_project(project["id"], {"settings": {"auto_audit": False, "explore_clicks": False}})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml("name: Forms\nsteps:\n  - fuzz_forms\n")],
                                   options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=600)
    detail = core.run_detail(started["id"])
    saved = {s["page"] for s in module.STATE["saved"]}
    assert {"combo", "keyup", "cascade", "datalist", "select2", "strict", "plain"} <= saved, (saved, detail["summary"])
    titles = [n["title"] for n in detail["summary"].get("notices", [])]
    assert not any("No valid test values" in t for t in titles), titles


async def test_a_list_left_open_is_closed_so_it_does_not_cover_the_button(page, site):
    base, _ = site
    await page.goto(base + "/keyup")
    await fields.smart_fill(page, page.locator("#product"), "Desk", pick=False)
    assert await page.locator(".results .item").count() == 0 or not await page.locator(".results .item").first.is_visible()
    await page.locator("button[type=submit]").click(timeout=2000)  # not covered by the list


async def test_a_list_that_found_nothing_is_closed_too(page, site):
    base, _ = site
    await page.goto(base + "/strict")
    outcome = await fields.smart_fill(page, page.locator("#branch"), "Zzzzzzz Qqqq", explore=False)
    assert outcome.kind == "no_results" and "no results" in outcome.note
    assert await page.locator("#branch-list").is_hidden()
    assert await value_of(page, "#branch") == "Zzzzzzz Qqqq"
