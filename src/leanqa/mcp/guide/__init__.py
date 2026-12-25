"""The guide: how to use LeanQA, served by the MCP server itself, on demand.

A client that has never seen LeanQA reads one topic through the ``get_guide`` tool or the ``leanqa://guide/<topic>``
resource, so the tool descriptions stay short. The topics are the markdown files beside this module. Four prompts
(test_my_site, verify_fix, speed_review, triage_failures) name the exact calls for the most common jobs.
"""

from __future__ import annotations

import json
import logging
from functools import cache
from importlib import resources
from typing import TYPE_CHECKING

from mcp.types import ToolAnnotations

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer

log = logging.getLogger("leanqa.mcp")

MIME_TYPE = "text/markdown"
INDEX_URI = "leanqa://guide"

# topic name -> one line; the order is the order of the index. Each topic is the file <name>.md beside this module.
TOPICS: dict[str, str] = {
    "quickstart": "the shortest path from nothing to a finished run and a list of issues, with real replies",
    "flow": "every run state (STATE line) and the one call to make next; what PROGRESS and NEXT mean",
    "requests": "REQUEST, PERMISSION, SIGNIN and SETUP: the answer shapes, and what you may answer yourself",
    "checks": "every check and its name for checks=[...]; testing only part of a project (paths, selector...)",
    "inspect": "inspect_page and get_artifact: a page's markup, text, outline, requests, console and screenshot",
    "scenarios": "passing your own user journeys: the ways to pass them, the common steps, secrets",
    "load": "load and stress tests: kinds, the consent rule, start, watch, adjust, read",
    "errors": "the failure replies the tools give, grouped by cause, each with what to call next",
    "report-fields": "the keys of get_run_summary and of list_issues(format='json')",
    "recipes": "short call sequences: one page, accessibility, re-test after a fix, sign-in, CI, triage, export",
}


@cache
def _read(name: str) -> str:
    return resources.files(__package__).joinpath(f"{name}.md").read_text(encoding="utf-8")


def _key(name: str) -> str:
    """The topic a client meant: case, spaces and underscores do not matter ("Report_Fields")."""
    return str(name or "").strip().lower().replace("_", "-").replace(" ", "-")


def index_text() -> str:
    """The topics with their summaries, and how to read one."""
    lines = ["LeanQA guide. Topics:"]
    lines += [f"- {name}: {summary}" for name, summary in TOPICS.items()]
    lines.append("Read one with get_guide(topic='quickstart'), or the resource leanqa://guide/quickstart. "
                 "Start with quickstart.")
    return "\n".join(lines)


def topic_text(name: str) -> str:
    """The markdown of one topic; for an unknown name, the list of valid topics (never an exception)."""
    key = _key(name)
    if key not in TOPICS:
        log.debug("guide: unknown topic %r asked for", str(name)[:60])
        return (f"No guide topic named “{str(name)[:60]}”. Valid topics: {', '.join(TOPICS)}.\n"
                "Read one with get_guide(topic='<name>'); get_guide() lists them with a summary.")
    text = _read(key)
    log.debug("guide: served topic %s (%d characters)", key, len(text))
    return text


def get_guide(topic: str = "") -> str:
    """How to use LeanQA, by topic. Empty topic lists them. Read quickstart before your first run."""
    if not str(topic or "").strip():
        log.debug("guide: served the index")
        return index_text()
    return topic_text(topic)


# --- prompts: the exact calls for the most common jobs, in order -------------------------------------------------

def _quote(value: str) -> str:
    """A value inside a call: JSON text, so a quote or a newline in it cannot break the call."""
    return json.dumps(str(value), ensure_ascii=False)


def _prompt_test_my_site(url: str, goal: str = "") -> str:
    goal_arg = f", goal={_quote(goal)}" if goal.strip() else ""
    return (
        f"Test the web app at {url} with LeanQA. Make these calls in order; read get_guide(topic='quickstart') "
        "first if you have not.\n"
        f"1. connect(url={_quote(url)}, capabilities=[...], context=\"3-5 lines on what the app is for\"). "
        "List only the capabilities you really have (read_code, db_query, run_command, seed). Add "
        "project_path=\"/absolute/path/of/the/source\" if you have it.\n"
        f"2. test_website(url={_quote(url)}{goal_arg}). Add approve_side_effects=true only if the person said LeanQA may "
        "submit test data into forms.\n"
        "3. While the report says STATE: running, call wait_run(run_id=\"RUN_ID\", wait_seconds=60) with the number NEXT "
        "gives. STATE needs_agent: answer_request(request_id=\"ID\", answer=\"...\") or decline=true. STATE needs_user: "
        "ask the person, then answer_permission, answer_signin or answer_run_setup (get_guide(topic='requests')).\n"
        "4. STATE done: list_issues(run_id=\"RUN_ID\", min_severity=\"medium\"), then get_issue(issue_id=\"#REF\") for each "
        "one you will fix.\n"
        "5. Read the COVERAGE line before you say anything was tested; get_coverage(run_id=\"RUN_ID\", only_gaps=true) "
        "says what did not run.\n"
        "Tell the person what failed, what was fixed, and what was not tested."
    )


def _prompt_verify_fix(run_id: str, changed_files: str = "") -> str:
    files = [line.strip() for line in str(changed_files).replace(",", "\n").splitlines() if line.strip()]
    changed = f", changed_files={json.dumps(files, ensure_ascii=False)}" if files else ""
    return (
        f"Check that your fix worked, starting from LeanQA run {run_id}. Make these calls in order.\n"
        f"1. list_issues(run_id={_quote(run_id)}, min_severity=\"medium\") to see what the earlier run found.\n"
        "2. list_projects() for the project_id of that run's app.\n"
        f"3. run_project(project_id=\"PROJECT_ID\"{changed}, only_changed=true). Without changed files, run_project("
        "project_id=\"PROJECT_ID\") tests everything. Forms are tested on the changed pages: if a PERMISSION comes, ask "
        "the person.\n"
        "4. wait_run(run_id=\"NEW_RUN_ID\", wait_seconds=60) until STATE is done.\n"
        "5. Read the New line: \"fixed\" counts what your fix removed, \"New\" what it broke. Then "
        "list_issues(run_id=\"NEW_RUN_ID\", new_only=true) and get_issue(issue_id=\"#REF\") for each.\n"
        "6. Read the COVERAGE line; get_coverage(run_id=\"NEW_RUN_ID\", only_gaps=true) says what did not run.\n"
        "Report which issues are fixed, which remain and which are new."
    )


def _prompt_speed_review(url: str) -> str:
    return (
        f"Review how fast {url} is, with LeanQA. Make these calls in order.\n"
        f"1. test_website(url={_quote(url)}, checks=[\"perf\", \"slow_network\"]).\n"
        "2. wait_run(run_id=\"RUN_ID\", wait_seconds=60) until STATE is done. On a busy machine timings are filed as "
        "info and the report says HOST: busy; run again when it is idle before you trust them.\n"
        "3. list_issues(run_id=\"RUN_ID\", kind=\"perf\", origin=\"all\", min_severity=\"info\"), then get_issue(issue_id=\"#REF\") for "
        "the slowest.\n"
        "4. Only if the app runs on this machine or a private network: connect(url=" + _quote(url) + ") to get its "
        "PROJECT_ID, then start_load_test(project_id=\"PROJECT_ID\", kind=\"smoke\") and wait_run(run_id=\"RUN_ID\", "
        "wait_seconds=60). Any other host: ask the person first (get_guide(topic='load')).\n"
        "5. Report timings with the page they belong to, and say if the machine was busy."
    )


def _prompt_triage_failures(run_id: str) -> str:
    return (
        f"Triage the failures of LeanQA run {run_id}. Make these calls in order.\n"
        f"1. get_run_summary(run_id={_quote(run_id)}). Read scenarios.failures: each has a cause (app, scenario, tool, "
        "environment, unclear) and an error.\n"
        "2. For each failure, get_issue(issue_id=\"#REF\") (the ref is in the report's issue list) and look at its "
        "screenshot file.\n"
        f"3. When the harness was wrong and not the app (your scenario cannot run as written, LeanQA missed what the "
        f"browser shows, the network failed): set_failure_cause(run_id={_quote(run_id)}, scenario=\"NAME\", "
        "cause=\"scenario\", note=\"why\"). cause is app, scenario, tool or environment. Never move a real app "
        "defect.\n"
        f"4. get_run_summary(run_id={_quote(run_id)}) again: failure_split shows app and harness counts.\n"
        "5. Fix the app defects. For the rest, fix the scenario (validate_scenarios first) or report the LeanQA "
        "problem to the person."
    )


# --- registration -----------------------------------------------------------------------------------------------

def register(mcp: MCPServer) -> None:
    """Add the guide to a server: a resource per topic and for the index, the get_guide tool, and four prompts."""
    def reader(name: str):
        def read() -> str:
            return topic_text(name)
        return read

    for name, summary in TOPICS.items():
        mcp.resource(f"{INDEX_URI}/{name}", name=f"guide-{name}", title=f"LeanQA guide: {name}",
                     description=summary, mime_type=MIME_TYPE)(reader(name))
    mcp.resource(INDEX_URI, name="guide", title="LeanQA guide: index", mime_type=MIME_TYPE,
                 description="The guide topics, one line each, and how to read one.")(index_text)
    mcp.tool(title="Get Guide", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))(get_guide)
    mcp.prompt(name="test_my_site", title="Test my site", description="Test a running web app and list its issues."
               )(_prompt_test_my_site)
    mcp.prompt(name="verify_fix", title="Verify a fix", description="Run again after a change and compare with an "
               "earlier run.")(_prompt_verify_fix)
    mcp.prompt(name="speed_review", title="Speed review", description="Measure page speed and, on a local app, run "
               "a smoke load test.")(_prompt_speed_review)
    mcp.prompt(name="triage_failures", title="Triage failures", description="Sort a run's failed scenarios into app "
               "defects and harness problems.")(_prompt_triage_failures)
    log.debug("guide: registered %d topics, the get_guide tool and 4 prompts", len(TOPICS))
