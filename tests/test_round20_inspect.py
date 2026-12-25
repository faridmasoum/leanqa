"""inspect_page and get_artifact (round 20): one read-only look at a page with what a browser's developer tools show,
and the run's files read through the server instead of through the file system."""

from __future__ import annotations

import importlib.util
import json
import re
import threading
from pathlib import Path

import pytest

from leanqa.core import LeanQA
from leanqa.engine.inspector import PARTS, wanted_parts
from leanqa.mcp import inspecting
from leanqa.mcp.server import FAILURE_CODES, build_mcp

FIXTURE = Path(__file__).parent / "fixtures" / "round20" / "inspect_server.py"


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round20_inspect_server", FIXTURE)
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


async def call(core: LeanQA, tool: str, **args):
    return (await build_mcp(core).call_tool(tool, args)).content


async def inspect(core: LeanQA, url: str, **args) -> tuple[str, str, Path]:
    text = (await call(core, "inspect_page", url=url, wait_seconds=120, **args))[0].text
    run_id = re.search(r"^Run (\w+):", text, re.M).group(1)
    return text, run_id, core.settings.artifacts_dir / run_id


def names(folder: Path) -> list[str]:
    return sorted(f.name for f in folder.iterdir())


# --- inspect_page ----------------------------------------------------------------------------------------------

async def test_one_call_says_what_the_page_is_made_of_and_saves_the_rest(core, site):
    text, run_id, folder = await inspect(core, site[1] + "/look/healthy")
    assert text.startswith(f"Run {run_id}: page inspected."), text
    for line in ("INSPECTED ", "TITLE: “Healthy page” · lang en · UTF-8 · doctype html", "HEADINGS: h1 “Healthy page”; "
                 "h2 “Section one”", "SPEED: first byte ", "NETWORK (whole run): ", "CONSOLE: ", "LOCAL STORAGE: cart (",
                 "SESSION STORAGE: step (1 chars)", "FILES, read with get_artifact("):
        assert line in text, (line, text)
    assert re.search(r"PAGE: \d+ nodes, 1 forms, 1 inputs, 1 buttons, 0 links, 1 images", text), text
    assert "sid (HttpOnly, SameSite=Lax)" in text, text
    assert "1 warning" in text, text  # the whole console is kept for an inspection, not only errors
    saved = names(folder)
    for ending in (".json", ".txt", ".aria.yml", ".html", ".jpg"):
        assert any(n.startswith("inspect-") and n.endswith(ending) for n in saved), (ending, saved)
    assert {"network.jsonl", "network.har", "console.jsonl"} <= set(saved), saved
    visible = next(folder / n for n in saved if n.endswith(".txt")).read_text()
    assert "Visible marker text" in visible
    outline = next(folder / n for n in saved if n.endswith(".aria.yml")).read_text()
    assert "heading" in outline and "Healthy page" in outline, outline


async def test_what_the_browser_stores_is_named_never_shown(core, site):
    module, base = site
    text, _, folder = await inspect(core, base + "/look/healthy")
    everything = text + "".join(f.read_text(errors="replace") for f in folder.iterdir()
                                if f.suffix in (".json", ".txt", ".yml", ".jsonl", ".har"))
    assert module.COOKIE_VALUE not in everything
    assert module.STORED_VALUE not in everything.replace(  # the page's own script names it in the markup: not ours
        json.dumps(module.STORED_VALUE), "")
    record = json.loads(next(f for f in folder.iterdir() if f.name.startswith("inspect-") and f.suffix == ".json")
                        .read_text())
    assert record["cookies"] == [{"name": "sid", "domain": "127.0.0.1", "path": "/", "secure": False,
                                  "http_only": True, "same_site": "Lax", "session": True,
                                  "chars": len(module.COOKIE_VALUE)}]
    assert record["local_storage"] == [{"key": "cart", "chars": len(module.STORED_VALUE)}]


async def test_a_page_whose_script_throws_is_inspected_all_the_same(core, site):
    # was: the step that opens the page failed on the uncaught error, so the inspect step after it never ran
    text, run_id, folder = await inspect(core, site[1] + "/look/broken")
    assert "TITLE: “Broken page”" in text and "pageerror" in text, text
    assert f"list_issues(run_id='{run_id}')" in text.splitlines()[0], text
    assert any(n.startswith("inspect-") and n.endswith(".json") for n in names(folder))


async def test_an_inspection_only_reads(core, site):
    module, base = site
    _, run_id, folder = await inspect(core, base + "/look/writes")
    assert module.writes() == []
    methods = {json.loads(line)["method"] for line in (folder / "network.jsonl").read_text().splitlines()}
    assert methods == {"GET"}, methods
    assert core.db.query("SELECT id FROM permissions WHERE run_id = ?", [run_id]) == []
    assert not [i for i in core.run_detail(run_id)["issues"] if i["kind"] in ("a11y", "seo", "security", "perf")]


async def test_only_the_parts_asked_for_are_saved(core, site):
    text, _, folder = await inspect(core, site[1] + "/look/healthy", parts=["text", "perf"])
    saved = [n for n in names(folder) if n.startswith("inspect-")]
    assert sorted(n.split(".", 1)[1] for n in saved) == ["json", "txt"], saved
    assert "SPEED: " in text and "COOKIES" not in text and "LOCAL STORAGE" not in text, text


def test_the_parts_of_an_inspect_step():
    assert wanted_parts(None) == ("", list(PARTS))
    assert wanted_parts("home") == ("home", list(PARTS))
    assert wanted_parts(["text", "nonsense", "HTML"]) == ("", ["html", "text"])
    assert wanted_parts({"name": "x", "parts": ["nonsense"]}) == ("x", list(PARTS))  # nothing valid: all of them


async def test_an_address_that_is_not_one_starts_nothing(core):
    text = (await call(core, "inspect_page", url="localhost:3000"))[0].text
    assert "CODE: invalid_argument" in text and core.db.query("SELECT id FROM runs") == []


# --- get_artifact ----------------------------------------------------------------------------------------------

@pytest.fixture
async def inspected(core, site):
    _, run_id, folder = await inspect(core, site[1] + "/look/healthy")
    return run_id, folder


async def test_the_list_names_every_file_and_what_it_holds(core, inspected):
    run_id, folder = inspected
    text = (await call(core, "get_artifact", run_id=run_id))[0].text
    for name in names(folder):
        assert f"- {name} (" in text, (name, text)
    assert "every request of the run" in text and "screenshot (returned as an image)" in text


async def test_a_screenshot_comes_back_as_an_image(core, inspected):
    run_id, folder = inspected
    shot = next(n for n in names(folder) if n.endswith(".jpg"))
    for name in (shot, f"{run_id}/{shot}"):  # also the form a report shows a path in
        content = await call(core, "get_artifact", run_id=run_id, name=name)
        assert content[0].type == "image" and content[0].mime_type == "image/jpeg" and len(content[0].data) > 1000


@pytest.mark.parametrize("name", ["../x", "../../etc/passwd", "/etc/passwd", "a/b.txt", "..", ".hidden", "..\\x",
                                  "OTHERRUN/network.jsonl"])
async def test_nothing_outside_the_runs_folder_can_be_named(core, inspected, name, tmp_path):
    run_id, folder = inspected
    (folder.parent / "x").write_text("outside")
    (folder / ".hidden").write_text("hidden")
    text = (await call(core, "get_artifact", run_id=run_id, name=name))[0].text
    code = re.search(r"^CODE: (\w+)$", text, re.M)
    assert code and code.group(1) in FAILURE_CODES and "outside" not in text and "hidden\n" not in text, text
    assert f"NEXT: get_artifact(run_id='{run_id}')" in text


async def test_an_unknown_run_and_an_unknown_file_say_so(core, inspected):
    run_id, _ = inspected
    assert "CODE: not_found" in (await call(core, "get_artifact", run_id="nope"))[0].text
    assert "CODE: not_found" in (await call(core, "get_artifact", run_id=run_id, name="nope.txt"))[0].text


async def test_a_line_file_is_read_in_parts_and_searched(core, inspected):
    run_id, folder = inspected
    total = len((folder / "network.jsonl").read_text().splitlines())
    first = (await call(core, "get_artifact", run_id=run_id, name="network.jsonl", limit=2))[0].text
    assert first.startswith(f"network.jsonl: lines 1-2 of {total}\n"), first[:80]
    assert f"NEXT: get_artifact(run_id='{run_id}', name='network.jsonl', offset=2)" in first
    assert len(first.splitlines()) == 4  # the heading, two lines, the next call
    last = (await call(core, "get_artifact", run_id=run_id, name="network.jsonl", offset=total - 1))[0].text
    assert last.startswith(f"network.jsonl: lines {total}-{total} of {total}\n") and "NEXT:" not in last
    found = (await call(core, "get_artifact", run_id=run_id, name="network.jsonl", query="/API/items"))[0].text
    assert "that contain “/API/items”" in found and all("/api/items" in row for row in found.splitlines()[1:]), found
    none = (await call(core, "get_artifact", run_id=run_id, name="network.jsonl", query="no-such-thing"))[0].text
    assert none.startswith("network.jsonl: no line contains “no-such-thing”"), none


async def test_markup_is_read_by_characters_and_a_search_shows_the_places(core, inspected):
    run_id, folder = inspected
    page = next(n for n in names(folder) if n.startswith("inspect-") and n.endswith(".html"))
    size = len((folder / page).read_text())
    part = (await call(core, "get_artifact", run_id=run_id, name=page, limit=100))[0].text
    assert part.startswith(f"{page}: characters 0-100 of {size}\n") and "offset=100)" in part, part[:200]
    places = (await call(core, "get_artifact", run_id=run_id, name=page, query="MARKER"))[0].text
    assert "places 1-" in places and "[at " in places and "Visible marker text" in places, places


def test_long_lines_come_whole_or_not_at_all(tmp_path):
    file = tmp_path / "wide.jsonl"
    file.write_text("\n".join("x" * 9000 for _ in range(20)))
    text = inspecting.read_text_file(file, "r1", limit=20)
    body = text.splitlines()[1:-1]
    assert body and all(len(row) == 9000 for row in body) and len(text) <= inspecting.REPLY_MAX + 400
    assert re.search(r"offset=(\d+)\)", text).group(1) == str(len(body))


def test_a_file_that_is_neither_text_nor_picture_is_named_not_dumped(tmp_path):
    file = tmp_path / "trace.zip"
    file.write_bytes(b"PK\x03\x04binary")
    with pytest.raises(inspecting.ArtifactError) as refused:
        inspecting.read_text_file(file, "r1")
    assert refused.value.code == "not_available" and "binary" not in str(refused.value)
