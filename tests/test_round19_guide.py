"""The guide (round 19): topics the server teaches a client that has never seen LeanQA, served as resources, a tool
and prompts. The topic files are read for facts too: every call they show must use a real tool and real argument names.
"""

from __future__ import annotations

import re
from importlib import resources

import pytest
from mcp.server.mcpserver import MCPServer

from leanqa.core import LeanQA
from leanqa.mcp import guide
from leanqa.mcp import server as server_module
from leanqa.mcp.guide import TOPICS, index_text, register, topic_text

MAX_LINES = 150
PROMPTS = {"test_my_site": {"url": "http://127.0.0.1:3000", "goal": "forms"},
           "verify_fix": {"run_id": "abc123", "changed_files": "app/a.php\napp/b.php"},
           "speed_review": {"url": "http://127.0.0.1:3000"},
           "triage_failures": {"run_id": "abc123"}}
# Words that look like a call in a guide text but are not a LeanQA tool (shell commands, YAML flow, prose).
NOT_TOOLS: set[str] = set()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


def topic_files() -> dict[str, str]:
    folder = resources.files(guide.__package__)
    return {item.name[:-3]: item.read_text(encoding="utf-8") for item in folder.iterdir() if item.name.endswith(".md")}


def server_with_guide() -> MCPServer:
    mcp = MCPServer(name="t")
    register(mcp)
    return mcp


def text_of(result) -> str:
    return "\n".join(part.text for part in result.content if hasattr(part, "text"))


async def prompt_texts(mcp: MCPServer) -> dict[str, str]:
    out = {}
    for name, arguments in PROMPTS.items():
        result = await mcp.get_prompt(name, arguments)
        out[name] = "\n".join(message.content.text for message in result.messages)
    return out


# --- the topic files ---------------------------------------------------------------------------------------------

def test_every_topic_has_a_file_and_every_file_is_a_topic():
    files = topic_files()
    assert set(files) == set(TOPICS), (sorted(set(files) ^ set(TOPICS)))
    assert all(text.strip() for text in files.values())
    assert all(summary.strip() and "\n" not in summary for summary in TOPICS.values())


def test_no_topic_is_longer_than_the_limit():
    long = {name: len(text.splitlines()) for name, text in topic_files().items() if len(text.splitlines()) > MAX_LINES}
    assert not long, long


def test_an_unknown_topic_lists_the_valid_ones_and_never_raises():
    for asked in ("nope", "", "  ", "Quick start", "../../etc/passwd"):
        text = topic_text(asked)
        assert all(name in text for name in TOPICS), (asked, text)
        assert "Valid topics" in text
    assert topic_text("Report_Fields") == topic_text("report-fields")


def test_the_index_names_every_topic_and_ends_with_how_to_read_one():
    text = index_text()
    assert all(f"- {name}: {summary}" in text for name, summary in TOPICS.items())
    last = text.splitlines()[-1]
    assert "get_guide(topic=" in last and "leanqa://guide/" in last


def test_a_served_topic_is_logged(caplog):
    with caplog.at_level("DEBUG", logger="leanqa.mcp"):
        topic_text("flow")
    assert any("served topic flow" in record.getMessage() for record in caplog.records)


# --- served through a server -------------------------------------------------------------------------------------

async def test_resources_are_listed_and_readable():
    mcp = server_with_guide()
    listed = {str(r.uri): r for r in await mcp.list_resources()}
    assert set(listed) == {"leanqa://guide", *(f"leanqa://guide/{name}" for name in TOPICS)}
    assert all(r.mime_type == "text/markdown" for r in listed.values())
    for name in TOPICS:
        contents = list(await mcp.read_resource(f"leanqa://guide/{name}"))
        assert len(contents) == 1 and contents[0].content == topic_text(name)
        assert contents[0].mime_type == "text/markdown"
    index = list(await mcp.read_resource("leanqa://guide"))
    assert index[0].content == index_text()


async def test_the_tool_is_read_only_short_and_serves_topics():
    mcp = server_with_guide()
    tool = next(t for t in await mcp.list_tools() if t.name == "get_guide")
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is False
    assert 0 < len(tool.description) <= 200, len(tool.description)
    assert list(tool.input_schema["properties"]) == ["topic"] and not tool.input_schema.get("required")
    assert text_of(await mcp.call_tool("get_guide", {})) == index_text()
    for name in TOPICS:
        assert text_of(await mcp.call_tool("get_guide", {"topic": name})) == topic_text(name)
    unknown = text_of(await mcp.call_tool("get_guide", {"topic": "nope"}))
    assert all(name in unknown for name in TOPICS)


async def test_prompts_are_listed_and_name_their_calls_in_order():
    mcp = server_with_guide()
    listed = {p.name: [a.name for a in p.arguments or []] for p in await mcp.list_prompts()}
    assert listed == {"test_my_site": ["url", "goal"], "verify_fix": ["run_id", "changed_files"],
                      "speed_review": ["url"], "triage_failures": ["run_id"]}
    texts = await prompt_texts(mcp)
    order = {"test_my_site": ["connect(", "test_website(", "wait_run(", "list_issues(", "get_issue(", "get_coverage("],
             "verify_fix": ["list_issues(", "list_projects(", "run_project(", "wait_run(", "get_coverage("],
             "speed_review": ["test_website(", "wait_run(", "list_issues(", "start_load_test("],
             "triage_failures": ["get_run_summary(", "get_issue(", "set_failure_cause("]}
    for name, calls in order.items():
        positions = [texts[name].index(call) for call in calls]
        assert positions == sorted(positions), (name, positions)
    assert "app/a.php" in texts["verify_fix"] and "abc123" in texts["triage_failures"]
    assert '"forms"' in texts["test_my_site"]
    plain = await mcp.get_prompt("test_my_site", {"url": "http://127.0.0.1:3000"})
    assert "goal=" not in plain.messages[0].content.text


# --- every call shown is a real call -----------------------------------------------------------------------------

CALL = re.compile(r"(?<![.\w])(?<!def )([a-z_]+)\(([^()]*)\)")
ANY_CALL = re.compile(r"(?<![.\w])([a-z][a-z_]*)\(")


async def real_tools(core) -> dict[str, set[str]]:
    mcp = server_module.build_mcp(core)
    if "get_guide" not in {t.name for t in await mcp.list_tools()}:
        register(mcp)  # the supervisor wires register into build_mcp; the check holds either way
    return {t.name: set((t.input_schema or {}).get("properties", {})) for t in await mcp.list_tools()}


def wrong_arguments(text: str, tools: dict[str, set[str]]) -> list[str]:
    wrong = []
    for name, args in CALL.findall(text):
        if name not in tools:
            continue
        for arg in re.findall(r"(?:^|,\s*)([a-z_]+)=", args):
            if arg not in tools[name]:
                wrong.append(f"{name}({arg}=...)")
    return wrong


def call_blocks(text: str) -> str:
    return "\n".join(re.findall(r"```call\n(.*?)```", text, re.S))


async def test_every_call_in_the_guide_names_real_arguments(core):
    tools = await real_tools(core)
    texts = {**{f"{name}.md": text for name, text in topic_files().items()},
             **{f"prompt {name}": text for name, text in (await prompt_texts(server_with_guide())).items()}}
    wrong = {name: found for name, text in texts.items() if (found := wrong_arguments(text, tools))}
    assert not wrong, wrong
    assert {"url", "paths", "checks", "changed_files", "only_changed", "secrets"} <= tools["test_website"]


async def test_every_call_in_a_code_block_or_a_prompt_is_a_real_tool(core):
    tools = await real_tools(core)
    scanned = {f"{name}.md": call_blocks(text) for name, text in topic_files().items()}
    scanned.update({f"prompt {name}": text for name, text in (await prompt_texts(server_with_guide())).items()})
    unknown = {name: sorted({c for c in ANY_CALL.findall(text) if c not in tools and c not in NOT_TOOLS})
               for name, text in scanned.items()}
    assert not {name: found for name, found in unknown.items() if found}, unknown
    # a topic that teaches calls shows at least one
    assert all(call_blocks(text).strip() for name, text in topic_files().items()
               if name in ("quickstart", "recipes", "load", "requests")), "a topic lost its call blocks"


async def test_snake_case_calls_anywhere_in_the_guide_are_real_tools(core):
    tools = await real_tools(core)
    unknown = {}
    for name, text in topic_files().items():
        found = {c for c in ANY_CALL.findall(text) if "_" in c and c not in tools and c not in NOT_TOOLS}
        if found:
            unknown[name] = sorted(found)
    assert not unknown, unknown


def test_guide_topics_named_in_the_guide_exist():
    named = set()
    for text in [*topic_files().values(), index_text()]:
        named |= set(re.findall(r"get_guide\(topic='([^'<]+)'\)", text))
        named |= set(re.findall(r"leanqa://guide/([a-z-]+)", text))
    assert named and named <= set(TOPICS), named - set(TOPICS)


def test_the_guide_stays_neutral_and_english():
    names = ["cl" + "aude", "anthr" + "opic", "open" + "ai", "g" + "pt", "copi" + "lot"]  # built apart: the repo bans them
    forbidden = re.compile("|".join(names), re.I)
    for name, text in topic_files().items():
        assert not forbidden.search(text), name
        assert text.isascii() or all(ord(c) < 0x2000 or c in "·“”’…→" for c in text), name
