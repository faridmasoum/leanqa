"""MCP server: lets coding agents hand their browser testing to LeanQA.

Design goal: an agent should spend as few tokens as possible. Tool results are short plain text,
details are fetched on demand, and anything LeanQA can decide locally it decides without asking.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from mcp.server.mcpserver import Context, Image, MCPServer
from mcp.types import ToolAnnotations
from pydantic import WithJsonSchema

from .. import __version__, projectfile
from ..analyzer.ai_resolve import SAFE_COMMAND
from ..core import ACTIVE, LeanQA, NotFound
from ..engine.context import ISSUE_HTML_KEY, issue_origin
from ..load.model import Kind as LoadKind
from ..scenarios import generator
from ..scenarios.model import Scenario, ScenarioError
from ..scenarios.reference import DSL_REFERENCE
from . import guide, inspecting, protocol

log = logging.getLogger("leanqa.mcp")

INSTRUCTIONS = f"""\
LeanQA tests web applications in a real Chromium browser and reports defects with screenshots.
Hand it your browser testing instead of driving a browser yourself: it costs you a few hundred tokens.
LeanQA does the work in plain Python; you are only asked for what it cannot find by itself.
New here: get_guide() lists short how-to topics with real replies (quickstart, flow, requests, checks,
recipes, errors, inspect); a failed call ends with CODE: and NEXT: lines that say what to call instead.
To look inside one page without testing it (markup, requests, console, storage, screenshot): inspect_page(url);
get_artifact(run_id) reads any run's saved files, screenshots as images.
Over HTTP (POST /mcp, JSON-RPC) the server is stateless: it issues no Mcp-Session-Id and needs none; each call
stands alone, and runs are followed by their run_id.

Protocol {protocol.PROTOCOL_VERSION}, when the user says "connect to LeanQA":
1. connect(project_path, url, capabilities, context). capabilities = what you can do for LeanQA:
   read_code, db_query (read-only queries on the dev database), run_command, seed, view_images (you can look
   at a screenshot file). context = 3-5 lines on
   what the app is for and its main user journeys. Fill what the reply lists as missing with
   set_project_context. Everything is remembered for later runs.
2. Start a run with test_website or run_project. Every report has a STATE and a NEXT line, and a PROGRESS line while the run is going:
   STATE: running | needs_agent | needs_user | paused | interrupted | done
   PROGRESS: percent, scenario and step, issues so far, time left
   NEXT: the exact call to make now.
3. While STATE is running, call wait_run(run_id, wait_seconds) with the number NEXT suggests. The call
   returns only when the run finishes, needs you, or the time is up: waiting costs no tokens. With a shell
   you can instead run `leanqa wait RUN_ID` in the background (exit 0 passed, 1 problems, 2 needs input or paused, 5 interrupted, 6 incomplete).
4. STATE needs_agent: answer each REQUEST #id with answer_request (several at once: answer_requests), or
   decline=true when you cannot. Kinds: question, plan, project_info, test_account, db_query, seed, command,
   look (a screenshot to look at).
   Never invent data: a declined request is better than a wrong answer.
5. STATE needs_user: ask the user, then relay with answer_permission or answer_signin
   (sign-in details only from the user, never invented; send every detail in one answer_signin call;
   answer_signin skip=true continues without).
6. STATE paused: a person paused the run (the bar in the tested page, the panel, or by closing the test window).
   You are told once, with who and where the run stopped. Do nothing unless the user asks: they resume it
   themselves; on their word use resume_run or cancel_run. A run a person cancelled ends with CANCELLED BY.
   Every report lists USER ACTIONS: what a person did (paused, resumed, stopped, closed the window, hid the bar,
   answered or refused something in the panel, changed settings), where the run was, and the effect on the
   results. wait_run returns as soon as a person acts. Tell your user each NEW one; never undo it or restart the
   run on your own.
7. STATE interrupted: the run stopped from the inside (the LeanQA server stopped or was restarted, the browser
   could not start, a crash). The report says why (Reason:), which scenarios finished and which are left; call
   resume_run(run_id) to run only the unfinished ones in the same run (pass the same secrets again). A run ends
   with one outcome word everywhere: passed | failed | incomplete (no app defect, but some scenarios could not
   be judged) | interrupted | cancelled. Only one LeanQA server runs per
   data folder: a second `leanqa up` says which process holds it.
8. STATE done: read issues with list_issues / get_issue (grouped by rule; min_severity to narrow; format='json'
   or GET /api/runs/RUN_ID/issues for a machine-readable list), fix the code, run again to verify. Read the COVERAGE and SCOPE lines before you say something was tested: SCOPE
   INCOMPLETE means some checks did not run on some pages; get_coverage(run_id) says which and why. Never
   report a part as tested when the coverage says it was not.

Testing one part: when the user asks to test a page, a feature or a component, pass paths=[...] (and
checks=[...], selector="...", follow_links) to test_website or run_project. Exactly that part is opened and
exactly those checks run; get_capabilities lists every check and what LeanQA does not test.
Settings per project: get_settings(project_id) and update_project_settings(project_id, {{...}}) (AI mode, budget,
pace, which checks, real mouse input, opening pages by clicking links, timeouts...). Other projects keep theirs.
Pages are used like a person would: the mouse moves to what it clicks, pages scroll with the wheel, links are
clicked rather than their address opened (settings real_input and click_links turn this off).
No model configured in LeanQA (connect and get_ai_status say so): tell the user once that adding a cheap or local
model in the panel (Settings > Models) saves your tokens, and meanwhile answer LeanQA's REQUESTs yourself.

Each project gets one Chrome window, kept open between runs; a bar in the page shows the progress.

Unattended runs (no person in the loop): the project declares its answers in leanqa.yml in its root
(get_project_file_format): how LeanQA starts the app on a throwaway database (env, setup, start, ready_url,
teardown; teardown also runs after a failure or a cancel), test accounts per role (their values come from
`secrets` passed to run_project / test_website for that run only, from the file signin.env_file names, or from
LeanQA's environment; scenarios write them as ${{NAME}}; none is ever stored; an authenticator secret for mandatory
two-step verification goes in LEANQA_SIGNIN_TOTP_SECRET or a role's totp_env, and LeanQA makes a fresh code at each
sign-in), whether forms may be submitted, which outside hosts the browser may reach,
values for route parameters, the minimum severity to report. For Laravel, routes come from
`php artisan route:list` when PHP and vendor/ are there (full URIs and middleware), else from the route files. With `unattended: true` a run never waits: one run_project call returns the finished report.
The same keys can be passed as `settings` to run_project / test_website.
After a change, pass changed_files (output of `git diff --name-only`) to test the affected pages first, or only
them with only_changed=true. Reports list only issues that are new since the baseline: accept_baseline(run_id)
once accepts what is there now (and how the pages look). list_untested(run_id) says why each route was not
tested. In scripts: `leanqa run --project ID --fail-on high` exits 1 on new issues at that severity or worse
(install the command once with `uv tool install leanqa` or `pipx install leanqa`; connect prints how to call it).
Side effects, one rule for all: what leanqa.yml declares wins (also a "no"); approve_side_effects=true allows what
the file leaves open; an unattended run takes "no" for the rest; otherwise the run asks once before it starts.

Pass or fail: a scenario fails when its page crashes (an uncaught exception from the app's own scripts while a step
runs, or an empty main area after loading), even if its own checks passed. A signed-in page that suddenly shows the
sign-in form is reported as "the session ended during the run", with the request just before it. LeanQA never
opens links that change state (sign out, delete, a nonce or CSRF token in the address) and checks links without the
session's cookies; routes.exclude and audits.links (false, or {{exclude: [...]}}) narrow it further.
Scope: every issue has an origin: own | third_party | site, and third_party: true|false in every export. With
scope.scripts in leanqa.yml (e.g. ["/wp-content/plugins/my-plugin/"]), errors from any other script (other plugins,
trackers, CDNs) are third_party; with scope.selectors (e.g. ["#my-plugin-root"]), accessibility, layout, image,
link and interaction findings outside those elements are third_party too; findings about the whole site (headers,
cookies, SEO, speed) are site. Only own issues are in the default report and count for pass/fail;
list_issues(run_id, origin='third_party'|'site'|'all') shows the rest.
WordPress: connect on a plugin or theme folder reads add_menu_page / add_submenu_page (admin screens, signed in),
register_rest_route and add_shortcode from the code; with the site's URL it also reads the live REST index
(/wp-json/: routes registered in loops too), and during a run the signed-in admin menu adds screens the code did not
show. The check api_access calls every REST route of the plugin as each identity below its owner (signed out, other
roles, the owner with no or a wrong nonce): an answer other than 401/403 is an issue, one per route
(audits.api_access in leanqa.yml: methods read|all, owner, public). LeanQA does not start WordPress: run one (`npx
@wordpress/env start`, or Docker) and give its URL. leanqa.yml `signin.preset: wordpress` signs in at
/wp-login.php; get_project_file_format(project_path, base_url) suggests the whole file. A captcha on the sign-in
screen is reported as "sign-in blocked by a captcha" and that role's scenarios are skipped. Without a password: a
role with `via: wp-cli, cookie_user: NAME` signs in with cookies wp-cli prints (commands.wp: how wp-cli runs, e.g.
over ssh). A site several testers share: leanqa.yml `shared:` (lock, snapshot of options and plugin-table rows,
restore). A per-IP rate limit: network.client_address gives each conversation its own X-Forwarded-For.
Failures are split into app defects and harness problems (scenario, tool, environment); after checking one, move it
with set_failure_cause. Not seeing LeanQA's tools in a session: `leanqa doctor` says why; `leanqa install-mcp`
registers it.
Scenario steps beyond clicks (get_scenario_format): goto {{path, expect_status: 403}} and expect_status for pages
that must refuse; request (an HTTP call with the session or anonymous, expect_status, expect_json, save values as
${{name}}; the WordPress nonce is added on /wp-json/); frame: on a target for fields inside iframes; and
stripe_test_pay (Stripe test cards on test-mode pages only; expect: success|declined). After a goto only cookie and
similar consent popups are closed; a failed expect_* says what LeanQA did on the page before the check.
A crawl step inside a scenario starts at the page the scenario is on, keeps its session, and with max_pages: 1 only
clicks that page's controls; stay_under: "/wp-admin/admin.php?page=my-plugin" (or "here") keeps it in one area.

Load and stress tests (get_load_test_format): start_load_test(project_id, kind=smoke|load|stress|spike|soak|burst,
users, duration_s, paths or targets, thresholds) runs simulated visitors as a run of its own: wait_run,
pause_run, resume_run and cancel_run control it like any run. get_load_stats(run_id) gives live numbers (visitors,
requests/s, p50/p95/p99, failures, stage); adjust_load(run_id, users=, rps=, extend_s=, next_stage=) changes it
while it runs. The report gives the breaking point (stress), where rate limiting starts and who sent the 429,
recovery after a spike, slowdown over time (soak), and races (burst: identical writes at the same instant). Load is
sent only to this machine and private networks unless the user agrees (load.allow_hosts or user_confirmed=true);
writes (POST...) need the user's consent too.

Testing tips: test_website(url, goal) takes plain goals ("everything", "forms", "accessibility on mobile").
For a user journey, write it yourself as `scenarios` (get_scenario_format): exact, and free. A scenario
step `ask_agent` hands you a check LeanQA cannot do, such as a database query after a purchase.

What LeanQA does without any AI: crawls and audits every page (console errors, failed requests,
accessibility, layout on desktop/tablet/phone, images, links, SEO, security headers, encoding, visual
regression); attacks every form (empty, invalid, hostile, repeated); keyboard navigation, unknown
addresses, slow network, back/forward/reload; reads a project folder in any language (stack, routes,
how to start it, seeded test accounts) and converts Playwright / Cypress / Selenium tests.
"""

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}

# --- failures: the same two closing lines on every reply that did not do what was asked ------------------------------
FAILURE_CODES = {
    "not_found": "the run, project, scenario, issue or request id is not known",
    "missing_argument": "a required argument is missing or empty",
    "invalid_argument": "an argument has a value the tool cannot use",
    "invalid_scenario": "the scenario is not valid",
    "invalid_settings": "a setting, a load setting or a project file block is not valid",
    "needs_user_consent": "the call needs the user's word: ask them, then repeat it with the consent flag it names",
    "not_allowed": "a safety rule or the project file refuses it",
    "wrong_state": "the run or request is not in a state this call applies to",
    "nothing_to_do": "the call would change or start nothing",
    "not_available": "the feature needs something that is not set up",
}
RUN_ID_NEXT = "use the run id from the reply of test_website or run_project (its first line says \"Run <id>\")."
PROJECTS_NEXT = "list_projects() shows the project ids."
SCENARIO_NEXT = ("validate_scenarios(scenarios=<the fixed scenarios>) checks them without a run; "
                 "get_scenario_format() lists every step.")


def failed(text: str, code: str, next_step: str) -> str:
    """A reply that did not do what was asked: ``text`` unchanged, then ``CODE:`` (one of FAILURE_CODES) and the one
    ``NEXT:`` call or action that resolves it. A text that already has a NEXT line keeps it (never two) and gets
    only the CODE line; a text that already has a CODE line is returned as it is."""
    lines = text.splitlines()
    if any(line.startswith("CODE:") for line in lines):
        return text
    if code not in FAILURE_CODES:
        log.warning("failure reply with a code that is not in FAILURE_CODES: %s", code)
    log.info("failure reply: %s (%s)", code, FAILURE_CODES.get(code, "unlisted code"))
    has_next = any(line.startswith("NEXT:") for line in lines)
    return text.rstrip("\n") + f"\nCODE: {code}" + ("" if has_next else f"\nNEXT: {next_step}")


def _no_such(exc: Exception, run_id: str = "", text: str = "") -> str:
    """The reply for a NotFound raised by core: its text (or ``text``), a code and the call that resolves it."""
    cause = str(exc)
    text = text or cause
    held = run_id or "<run_id>"
    if cause.startswith("project "):
        return failed(text, "not_found", PROJECTS_NEXT)
    if cause.startswith("run ") and cause.endswith("does not exist"):
        return failed(text, "not_found", RUN_ID_NEXT)
    if cause.startswith("run "):  # not running, run by another process, not waiting for setup answers
        return failed(text, "wrong_state", f"get_run(run_id='{held}') shows the state the run is in.")
    if "no longer waiting" in cause:
        return failed(text, "wrong_state", f"wait_run(run_id='{held}') shows what the run waits for now.")
    return failed(text, "not_found", f"wait_run(run_id='{held}') lists the open requests with their ids "
                                     "(REQUEST #id, PERMISSION #id, SIGNIN #id).")


def _folder_failure(text: str, call: str) -> str:
    """A refused project folder (create_project / bind_project raised ValueError); ``call`` is the call to repeat."""
    if "outside the projects root" in text:
        return failed(text, "not_allowed", f"{call} with a folder inside the projects root the message names.")
    if text.startswith("give a project folder"):
        return failed(text, "missing_argument", f"{call} with the absolute path of the source folder.")
    return failed(text, "invalid_argument", f"{call} with the absolute path of an existing folder.")


def _invalid_scenario(text: str) -> str:
    return failed(text, "invalid_scenario", SCENARIO_NEXT)


def _load_failure(exc: Exception, project_id: str) -> str:
    """The reply for an error that stopped a load test (core.start_load_test) from starting."""
    from ..load.run import LoadRefused

    text = f"Not started: {exc}"
    cause = str(exc)
    if isinstance(exc, NotFound):
        return _no_such(exc, text=text)
    if isinstance(exc, LoadRefused):
        if "user_confirmed=true" in cause:
            return failed(text, "needs_user_consent", "ask the user; if they agree, repeat "
                          f"start_load_test(project_id='{project_id}', user_confirmed=true) with the same other "
                          "arguments.")
        if "no URL to send load to" in cause:
            return failed(text, "not_available", f"set_project_context(project_id='{project_id}', "
                          "base_url='http://localhost:3000') says where the app runs.")
        return failed(text, "not_allowed", "get_load_test_format() lists the safety rules; change the targets "
                      f"(paths=[...]) and call start_load_test(project_id='{project_id}') again.")
    if "no URL yet" in cause:
        return failed(text, "not_available", f"set_project_context(project_id='{project_id}', "
                      "base_url='http://localhost:3000') says where the app runs.")
    if cause.startswith("no load profile"):
        return failed(text, "invalid_argument", f"start_load_test(project_id='{project_id}', profile='<a listed "
                      "profile>'), or leave profile out.")
    return failed(text, "invalid_settings", "get_load_test_format() lists the kinds, stages, thresholds and limits; "
                  f"fix the load settings and call start_load_test(project_id='{project_id}') again.")


def _start_failure(exc: Exception, project_id: str) -> str:
    """The reply for an error that stopped a run (core.start_run) from starting."""
    from ..scenarios.scope import ScopeError

    text = str(exc)
    if isinstance(exc, NotFound):
        return _no_such(exc)
    if isinstance(exc, projectfile.ProjectFileError):
        if "needs the user's consent" in text:
            return failed(text, "needs_user_consent", "ask the user; if they agree, call "
                          f"update_project_settings(project_id='{project_id}', changes=<that setting>, "
                          "user_confirmed=true), then run again without it in settings.")
        return failed(text, "invalid_settings", "get_project_file_format() shows the leanqa.yml keys; fix the file "
                      "or the settings you passed and call again.")
    if isinstance(exc, ScopeError):
        return failed(text, "invalid_argument", "get_capabilities() lists the check names for checks=[...].")
    if isinstance(exc, ScenarioError):
        return _invalid_scenario(text)
    if "no URL yet" in text:
        return failed(text, "not_available", f"set_project_context(project_id='{project_id}', "
                      "base_url='http://localhost:3000') says where the app runs.")
    if text.startswith("there is nothing to run"):
        return failed(text, "nothing_to_do", f"list_scenarios(project_id='{project_id}') shows the saved ones; "
                      f"add_scenario(project_id='{project_id}', scenario_yaml=...) saves one.")
    return failed(text, "invalid_argument", "check the arguments (get_capabilities() lists the checks and settings) "
                  "and call again.")


def _path(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _issue_line(issue: dict[str, Any]) -> str:
    return f"[{issue['severity']}] {issue['kind']}: {issue['title'][:150]} ({_path(issue['url'])}) #{issue.get('ref') or issue['id']}"


def _access_counts(access: dict[str, Any]) -> str:
    """How many routes answered below their owner, with those only to review (signed out, no public list) apart."""
    opened, review = int(access.get("open") or 0), int(access.get("review") or 0)
    if not review:
        return f"{opened} answer a caller below their owner."
    leaks = opened - review
    return (f"{leaks} answer a caller below their owner, {review} to review (they answer signed out and the public "
            "list audits.api_access.public is empty: a shop's cart, or a leak).")


def new_count_text(compare: dict[str, Any]) -> str:
    """The new findings as list_issues shows them: groups first (one per rule), then the findings in them, then
    what the default list leaves out. "New: 9 groups (76 findings)" when they differ, "New: 3" when not."""
    shown, groups = len(compare["shown"]), compare.get("groups", len(compare["shown"]))
    text = f"{groups} group{'s' if groups != 1 else ''} ({shown} findings)" if groups != shown else str(shown)
    hidden = [f"{compare['below']} below {compare['min_severity']}"] if compare.get("below") else []
    if compare.get("other"):
        hidden.append(f"{compare['other']} third-party or site-wide: list_issues(origin='all')")
    return text + (f" ({'; '.join(hidden)} not shown)" if hidden else "")


def _group_lines(issues: list[dict[str, Any]], limit: int) -> list[str]:
    """One line per rule: the same finding on several pages is one line with its pages, not one line per page."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for issue in issues:
        groups.setdefault(issue.get("rule") or issue["fingerprint"], []).append(issue)
    lines = []
    for members in list(groups.values())[:limit]:
        first = members[0]
        pages: list[str] = []
        for issue in members:
            for url in [issue["url"], *((issue.get("details") or {}).get("pages") or [])]:
                path = _path(url) if url else ""
                if path and path not in pages:
                    pages.append(path)
        title = (first["title"][:120] if len(members) == 1 else
                 (first.get("rule") or "").split(":", 1)[-1][:120] or first["title"][:120])
        where = pages[0] if len(pages) == 1 else (f"{len(pages)} pages: {', '.join(pages[:3])}"
                                                 + ("…" if len(pages) > 3 else "")) if pages else ""
        lines.append(f"[{first['severity']}] {first['kind']}: {title}" + (f" ({where})" if where else "")
                     + f" #{first.get('ref') or first['id']}")
    return lines


def _ai_line(ai: dict[str, Any], tokens: int) -> str:
    """Model calls with their tokens, kept apart from cached answers and questions to the agent (which spend none)."""
    cached, agent = int(ai.get("cached") or 0), int(ai.get("agent") or 0)
    model = max(0, int(ai.get("calls") or 0) - cached - agent)
    parts = [f"{model} model call{'s' if model != 1 else ''} ({tokens} tokens, ${float(ai.get('cost_usd') or 0):.4f})"]
    if cached:
        parts.append(f"{cached} answered from cache (0 tokens)")
    if agent:
        parts.append(f"{agent} question{'s' if agent != 1 else ''} to you")
    return ", ".join(parts)


def _setup_line(run_id: str, permission: dict[str, Any]) -> str:
    return (f"SETUP #{permission['id']}: {permission['detail']}. Ask the user once, then answer_run_setup('{run_id}', "
            "start_app=true|false, submit_forms=true|false, signin='skip'|'ask'). Declaring these in leanqa.yml "
            "avoids the question next time.")


def clip(text: str, limit: int) -> str:
    """At most ``limit`` characters, cut after a whole sentence when one fits, else at a word, with "…"."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(". "), head.rfind("; "))
    if end >= limit // 4:
        return head[:end + 1].rstrip(";") + " …"
    return head[:head.rfind(" ")].rstrip(",;:( ") + " …"


def _short_why(why: str) -> str:
    """A role's sign-in problem in a few words, for the verdict line."""
    if "captcha" in why:
        return "sign-in blocked by a captcha"
    if "not set" in why:
        return "its sign-in secrets were not given"
    return "it could not sign in"


def _why_failed(summary: dict[str, Any]) -> str:
    """Which verdict made a run FAILED: its scenarios, its audit (critical/high issues), or both."""
    verdicts = summary.get("verdicts")
    if verdicts is None:  # a run summarized before verdicts were kept
        by_severity = (summary.get("issues") or {}).get("by_severity") or {}
        blocking = int(by_severity.get("critical", 0)) + int(by_severity.get("high", 0))
        failed = int((summary.get("scenarios") or {}).get("failed") or 0)
        verdicts = {"scenarios": "failed" if failed else "passed", "audit": "failed" if blocking else "passed",
                    "blocking": blocking}
    blocking = int(verdicts.get("blocking") or 0)
    audit = f"audit: {blocking} blocking issue{'s' if blocking != 1 else ''} (critical/high)"
    parts = []
    if verdicts.get("roles") == "failed":
        failed = summary.get("roles_failed") or {}
        untested = summary.get("roles_not_tested") or {}
        for role, info in untested.items():
            parts.append(f"{role}: NOT TESTED ({_short_why(info['why'])})")
        rest = [r for r in failed if r not in untested]
        if rest:
            parts.append(f"role{'s' if len(rest) != 1 else ''} {', '.join(rest)} could not sign in as themselves")
    if verdicts.get("scenarios") == "failed":
        parts.append("scenarios failed")
    if verdicts.get("audit") == "failed":
        parts.append(audit)
    if not parts:
        return "scenarios failed; audit passed"
    if verdicts.get("scenarios") != "failed":
        parts.append("scenarios passed")
    elif verdicts.get("audit") != "failed":
        parts.append("audit passed")  # said, so high issues listed beside the run are not read as its cause
    return "; ".join(parts)


def _issue_pages(issue: dict[str, Any]) -> list[str]:
    return list(dict.fromkeys(_path(u) for u in [issue["url"], *((issue.get("details") or {}).get("pages") or [])]
                              if u))


def split_by_change(issues: list[dict[str, Any]], paths: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Issues seen only on pages the change touches, and the rest: on other pages too (the shared shell, a layout)
    or only elsewhere. Without changed pages, everything is "rest"."""
    if not paths:
        return [], list(issues)
    touched, rest = [], []
    for issue in issues:
        pages = _issue_pages(issue)
        inside = bool(pages) and all(any(projectfile.path_matches(p, page.split("?")[0]) for p in paths)
                                     for page in pages)
        (touched if inside else rest).append(issue)
    return touched, rest


CAUSES = {"app": "app defects (the app did not do what the scenario checks)",
          "scenario": "scenario problems (the scenario cannot run as written: fix the scenario, not the app)",
          "tool": "LeanQA problems (the browser shows what the check looked for, but LeanQA missed it: not the "
                  "app's fault, please report it)",
          "environment": "environment problems (the address did not answer fully twice: a gateway, tunnel or "
                         "network, not the app's code; run again)",
          "unclear": "unclear (look at the step's error)"}


def failure_cause(result: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Why a failed scenario failed (app | scenario | unclear), and its failed step."""
    step = next((s for s in result.get("steps") or [] if s.get("status") == "failed"), {})
    return str(step.get("cause") or "unclear"), step


HARNESS_CAUSES = ("scenario", "tool", "environment")


def failure_split(failures: list[dict[str, Any]]) -> dict[str, int]:
    """How many failures the app caused, how many the harness did (and of what kind), how many are unclear."""
    counts = {cause: sum(1 for f in failures if f["cause"] == cause)
              for cause in ("app", "scenario", "tool", "environment", "unclear")}
    return {"app": counts["app"], "harness": sum(counts[c] for c in HARNESS_CAUSES), **{
        c: counts[c] for c in (*HARNESS_CAUSES, "unclear")}}


def split_line(split: dict[str, int]) -> str:
    """App defects N · Harness problems M (scenario a, tool b, environment c) · Unclear k"""
    kinds = ", ".join(f"{c} {split[c]}" for c in HARNESS_CAUSES if split[c])
    return (f"App defects {split['app']} · Harness problems {split['harness']}" + (f" ({kinds})" if kinds else "")
            + (f" · Unclear {split['unclear']}" if split["unclear"] else ""))


def run_json(core: LeanQA, run_id: str) -> dict[str, Any]:
    """The run for a program: verdicts, failed scenarios, and new findings split into those on pages the change
    touches and the rest, so a caller never parses the text report."""
    run = core.run_detail(run_id)
    summary = run.get("summary") or {}
    compare = core.compare(run_id) if summary else None
    paths = ((run.get("options") or {}).get("impact") or {}).get("paths") or []
    new = compare["shown"] if compare is not None else run["issues"]
    touched, rest = split_by_change(new, paths)

    def item(issue: dict[str, Any]) -> dict[str, Any]:
        details = issue.get("details") or {}
        return {"id": issue["id"], "severity": issue["severity"], "kind": issue["kind"], "title": issue["title"],
                "pages": _issue_pages(issue), "occurrences": int(details.get("occurrences") or 1),
                **({"after_step": details["after_step"]} if details.get("after_step") else {})}

    from ..scenarios.scope import coverage_verdict

    verdicts = summary.get("verdicts") or {}
    failures = []
    for result in run["results"]:
        if result["status"] != "failed":
            continue
        cause, step = failure_cause(result)
        failures.append({"name": result["name"], "error": result["error"], "cause": cause,
                         **({"reclassified": step["reclassified"]} if step.get("reclassified") else {}),
                         **({"host": result["host"]} if result.get("host") else {}),
                         **({"step": step["index"]} if step.get("index") else {}),
                         **({"element": step["element"]} if step.get("element") else {})})
    return {
        "run_id": run_id, "status": run["status"],
        "verdicts": {"scenarios": verdicts.get("scenarios"), "audit": verdicts.get("audit"),
                     "blocking_issues": verdicts.get("blocking")} if verdicts else None,
        "scenarios": {**(summary.get("scenarios") or {}), "failures": failures},
        "app_defects": [f["name"] for f in failures if f["cause"] == "app"],
        "scenario_problems": [f["name"] for f in failures if f["cause"] == "scenario"]
        + [i["title"] for i in new if i["kind"] == "locator"],
        "leanqa_problems": [f["name"] for f in failures if f["cause"] == "tool"],
        "environment_problems": [f["name"] for f in failures if f["cause"] == "environment"],
        # the harness was wrong (scenario, LeanQA, environment), apart from the app being wrong (app_defects)
        "harness_problems": [f["name"] for f in failures if f["cause"] in HARNESS_CAUSES],
        "unclear": [f["name"] for f in failures if f["cause"] == "unclear"],
        "failure_split": failure_split(failures),
        "findings": {"new_on_changed_pages": [item(i) for i in touched], "new_elsewhere": [item(i) for i in rest],
                     "new_groups": len({i.get("rule") or i["fingerprint"] for i in new}), "new_findings": len(new),
                     "known": compare["open"] if compare is not None else None,
                     "fixed": len(compare["fixed"]) if compare is not None else None,
                     "partly_fixed": (compare or {}).get("changed") or [],
                     "baseline_from": (compare or {}).get("baseline_from")},
        "changed_pages": paths,
        "blocked_hosts": [{"host": b["host"], "count": b["count"], "related": bool(b.get("related"))}
                          for b in summary.get("blocked") or []],
        "resolved_plan": _resolved_plan(run, summary),
        "untested_routes": (summary.get("untested") or {}).get("total", 0),
        "scope": summary.get("scope"),
        "coverage": coverage_verdict(summary, f"get_coverage('{run_id}')"),
        "notices": [{"title": n["title"], "detail": n["detail"], "level": n.get("level", "attention")}
                    for n in summary.get("notices") or []],
        "artifacts_dir": str(core.settings.artifacts_dir / run_id),
        "screenshots": core.run_screenshots(run_id, run),
    }


def _blocked_lines(run: dict[str, Any], summary: dict[str, Any]) -> list[str]:
    """Outside requests the run blocked: hosts and how to allow them only when one may explain an error or a failed
    step; otherwise one short line, as they had nothing to do with the result."""
    blocked = summary.get("blocked") or []
    if not blocked:
        return []
    related = [b for b in blocked if b.get("related")]
    if not related:
        count = sum(int(b.get("count") or 0) for b in blocked)
        return [f"Blocked outside requests: {count} to {len(blocked)} host{'s' if len(blocked) != 1 else ''} "
                "(no error followed them; list in summary.blocked)."]
    from ..engine.network import how_to_allow, why_blocked

    source = str(((run.get("options") or {}).get("spec") or {}).get("source") or "")
    others = len(blocked) - len(related)
    return ["Blocked outside requests that may explain an error: "
            + ", ".join(f"{b['host']} x{b['count']}" for b in related[:4])
            + (f" (and {others} other host{'s' if others != 1 else ''})" if others else "")
            + f". {why_blocked(source)[0].upper()}{why_blocked(source)[1:]}; "
            + how_to_allow([b["host"] for b in related]) + "."]


def _resolved_plan(run: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    """What the run was set to do, for a program: the scenarios (and which LeanQA added), the pages and checks."""
    options = run.get("options") or {}
    added = set(options.get("added") or [])
    scope = options.get("scope") or {}
    from ..scenarios.scope import DEFAULT_CHECKS, scenarios_only

    checks = ([] if scenarios_only(scope.get("checks")) else list(scope.get("checks") or DEFAULT_CHECKS))
    return {"scenarios": [{"name": item["name"], "added": item["name"] in added} for item in run.get("plan") or []],
            "paths": scope.get("paths") or [], "checks": checks, "goal_used": bool(options.get("goal"))
            and any(item["name"] in added for item in run.get("plan") or []),
            "pages_opened": summary.get("visited") or []}


def _reclassified(result: dict[str, Any]) -> str:
    step = failure_cause(result)[1]
    moved = step.get("reclassified") or {}
    return (f" [reclassified from {moved.get('from')}: {clip(moved.get('note') or '', 120)}]" if moved else "")


def _run_facts(summary: dict[str, Any]) -> list[str]:
    """What the run was tested against and what it did: the build, who each role really was, the steps it never
    reached, and every write it sent to the app."""
    lines: list[str] = []
    if summary.get("project_file"):
        lines.append(f"Project file: {summary['project_file']}")
    elif summary.get("project_folder"):  # a folder without leanqa.yml, or a run bound to another checkout
        lines.append("Project file: none (no leanqa.yml was read: its audits, scope and sign-in did not apply)")
    build = summary.get("build") or {}
    if build.get("label") and (not build["label"].startswith("unknown") or build.get("unconfirmed")):
        lines.append(f"Build: {build['label']}" + (" (same build as the previous run)" if build.get("same_as_previous")
                                                   else ""))
    for role, who in (summary.get("identities") or {}).items():
        if who.get("status") == "confirmed":
            lines.append(f"Role {role}: signed in as {who.get('shown')} (confirmed by the {who.get('where')}).")
        elif who.get("status") == "mismatch":
            lines.append(f"Role {role}: WRONG ACCOUNT, {who.get('problem')}; its pages were not tested.")
        else:
            lines.append(f"Role {role}: signed in; the account could not be confirmed (set identity_url).")
    for role, why in (summary.get("roles_failed") or {}).items():
        if (summary.get("identities") or {}).get(role, {}).get("status") != "mismatch":
            skipped = ((summary.get("roles_not_tested") or {}).get(role) or {}).get("scenarios") or []
            lines.append(f"Role {role}: NOT TESTED, {_short_why(why)} ({clip(why, 200)}); its pages were not tested"
                         + (f", and its {len(skipped)} scenario{'s' if len(skipped) != 1 else ''} were skipped: "
                            + ", ".join(skipped[:5]) if skipped else "") + ".")
    not_reached = summary.get("not_reached") or {}
    if not_reached:
        total = sum(len(v) for v in not_reached.values())
        named = "; ".join(f"{name}: {len(steps)}" for name, steps in list(not_reached.items())[:4])
        lines.append(f"Not reached: {total} step{'s' if total != 1 else ''} never ran ({named}).")
    writes = summary.get("writes") or {}
    beacons = int(writes.get("beacons") or 0)  # analytics beacons record a visit, they change no data
    changes = int(writes.get("total") or 0) - int(writes.get("signin") or 0) - beacons  # nor does signing in
    if changes > 0:
        shown = ", ".join(f"{w['method']} {w['path']}" + (f" ×{w['count']}" if w.get("count", 1) > 1 else "")
                          for w in (writes.get("grouped") or []) if not w.get("signin") and not w.get("beacon"))[:300]
        public = int(writes.get("public") or 0)
        lines.append(f"Writes: {changes} request{'s' if changes != 1 else ''} that may change data ({shown})"
                     + (f", {public} of them sent by a signed-out visitor (public)" if public else "")
                     + (f"; and {beacons} analytics beacon{'s' if beacons != 1 else ''}" if beacons else "")
                     + "; all in summary.writes.")
    elif beacons:
        lines.append(f"Writes: none that change data; {beacons} analytics beacon{'s' if beacons != 1 else ''} "
                     "(summary.writes).")
    held, left = list(writes.get("blocked") or []), int(writes.get("left_alone") or 0)
    if held or left:
        lines.append(f"WRITES HELD BACK: {left} button(s) not clicked because their label says they change data, "
                     f"{len(held)} request(s) blocked (approve_side_effects=true lets them through).")
    if summary.get("not_started"):
        lines.append(f"Shared site: NOT STARTED, {summary['not_started']}; nothing was tested (not an app defect).")
    site = summary.get("site_state") or {}
    if site.get("summary"):
        restored = site.get("restored")
        lines.append(f"Site state: this run changed {site['summary']}"
                     + (f"; restored: {restored if isinstance(restored, str) else json.dumps(restored)}"
                        if restored is not None else "; not restored (shared.restore: report)")
                     + " (summary.site_state).")
    elif site.get("error"):
        lines.append(f"Site state: not recorded after the run ({clip(site['error'], 160)}).")
    return lines


def _healed_steps(run: dict[str, Any]) -> int:
    count = 0
    for result in run.get("results") or []:
        steps = result.get("steps")
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except ValueError:
                steps = []
        count += sum(isinstance(step, dict) and step.get("status") == "healed" for step in steps or [])
    return count


def run_report(core: LeanQA, run_id: str, panel_url: str, max_issues: int = 10) -> str:
    """A compact, token-frugal description of a run: what is new since the baseline, and only that."""
    run = core.run_detail(run_id)
    status = run["status"]
    lines = [f"Run {run_id}: {status.upper()}"]
    summary = run.get("summary") or {}
    if summary and status == "failed":
        lines[0] += f" ({_why_failed(summary)})"
    if summary:
        sc, ai = summary["scenarios"], summary["ai"]
        tokens = int(ai.get("tokens_in") or 0) + int(ai.get("tokens_out") or 0)
        roles = summary.get("roles") or []
        lines[0] += (
            f" in {summary['duration_ms'] / 1000:.0f}s"
            + (f" (of which {protocol.duration(summary['waited_ms'] / 1000)} waiting for an answer)"
               if (summary.get("waited_ms") or 0) > 0 else "")
            + f". Scenarios: {sc['passed']}/{sc['total']} passed"
            + (f" ({sc['skipped']} skipped)" if sc.get("skipped") else "")
            + (f", {sc['incomplete']} incomplete (no check after their last action: "
               f"{', '.join(sc.get('incomplete_names') or [])[:120]})" if sc.get("incomplete") else "")
            + (f" (+ added by LeanQA: {sc['added']['passed']}/{sc['added']['total']} passed, "
               f"{', '.join(sc['added']['names'][:2])})" if sc.get("added") else "")
            + (f", {healed} step{'s' if healed != 1 else ''} healed (a click or fill target matched by similarity;"
               f" see the 'Test target changed' issues)" if (healed := _healed_steps(run)) else "")
            + f". Pages: {summary['pages']}" + (f" (roles: {', '.join(roles)})" if roles else "")
            + f". AI: {_ai_line(ai, tokens)}."
        )
    if run.get("reason"):
        lines.append(f"Reason: {run['reason']}")
    elif run.get("error"):
        lines.append(f"Reason: {run['error']}")
    if status == "interrupted":
        left = core.remaining(run_id)
        planned = len(run.get("plan") or []) or len((run.get("options") or {}).get("scenarios") or [])
        finished = sum(r["status"] != "cancelled" for r in run["results"])
        names = ", ".join(f"“{item['name']}”" for item in left[:8]) + (f" and {len(left) - 8} more" if len(left) > 8
                                                                         else "")
        lines.append(f"INTERRUPTED: {finished} of {planned} scenarios finished and are kept below. "
                     + (f"Left ({len(left)}): {names}. resume_run('{run_id}') runs only those, in this run."
                        if left else "Nothing is left to run."))
    stopped = summary.get("stopped") or {}
    if status == "cancelled" and stopped:
        lines.append(f"CANCELLED BY: {protocol.who(stopped.get('by', ''))}, at "
                     f"{protocol.where_line(stopped.get('progress') or {})}. The results below cover what ran before.")
    options = run.get("options") or {}
    if options.get("scope"):
        from ..scenarios.scope import describe

        lines.append(f"SCOPE: {describe(options['scope'], summary.get('visited'), summary.get('audits'))}.")
    not_opened = summary.get("requested_not_opened") or {}
    if not_opened:
        lines.append(f"NOT OPENED: {not_opened['path']} was never opened ({not_opened['why']}), so this run says "
                     "nothing about it.")
    not_tested = summary.get("requested_not_tested") or []
    if not_tested:
        shown = ", ".join(item["path"] for item in not_tested[:6])
        lines.append(f"NOT TESTED: {len(not_tested)} requested page(s) only showed the sign-in page ({shown}"
                     + (f" and {len(not_tested) - 6} more" if len(not_tested) > 6 else "") + "), so this run says "
                     "nothing about them. Run them as a signed-in role: role='NAME' with signin.roles in leanqa.yml, "
                     "or answer_signin.")
    if summary.get("unverified_expectations"):
        lines.append(f"UNVERIFIED: {summary['unverified_expectations']} expectation(s) written by a model failed "
                     "without ever having held; they are listed as unverified, not as app defects.")
    host = summary.get("host") or {}
    if host.get("busy"):
        lines.append(f"HOST: this machine was busy during the run (load up to {host['load_max']:g} on "
                     f"{host['cpus']} CPUs); timings were filed as info only.")
    load = summary.get("maybe_load") or {}
    if load:
        why = []
        if load.get("succeeded_elsewhere"):
            why.append("the same request answered successfully at another time in this run")
        if load.get("concurrent_runs"):
            why.append(f"{load['concurrent_runs']} other run(s) tested the same app at the same time")
        lines.append(f"NOTE: {load['count']} server error(s) may come from load, not from a bug in the app ("
                     + "; ".join(why) + "). Run again when the app is idle before treating them as defects.")
    lines += _user_action_lines(core, run_id)
    state = protocol.state_of(status)
    if status in ACTIVE:
        progress = run["progress"]
        lines.append(f"Panel: {panel_url}/runs/{run_id}")
        lines.append(f"STATE: {state}")
        lines.append(protocol.progress_line(progress, len(run["issues"])))
        if options.get("kind") == "load":
            lines += live_load_lines(core, run_id)
        for question in run["questions"]:
            lines += protocol.request_lines(question)
        asked: dict[tuple[str, str], int] = {}  # the same question is one line, with how often it was asked
        for permission in run["permissions"]:
            if permission["kind"] != "run_setup":
                key = (str(permission["kind"]), str(permission["detail"]))
                asked[key] = asked.get(key, 0) + 1
        said: set[tuple[str, str]] = set()
        for permission in run["permissions"]:
            if permission["kind"] == "run_setup":
                lines.append(_setup_line(run_id, permission))
            else:
                key = (str(permission["kind"]), str(permission["detail"]))
                if key in said:
                    continue
                said.add(key)
                call = f"answer_permission(permission_id='{permission['id']}', allow=true|false)"
                lines.append(f"PERMISSION #{permission['id']} needs the user's consent ({call}): "
                             f"{permission['detail']}" + (f" (asked {asked[key]} times)" if asked[key] > 1 else ""))
                lines += _still_unanswered(core, str(permission["id"]), call)
        signins = run.get("signin_requests") or []
        for request in signins:
            lines.append(signin_line(request))
            lines += _still_unanswered(core, str(request["id"]), f"answer_signin(request_id='{request['id']}', "
                                       "identifier=..., password=...) or skip=true")
        wait = f"wait_run('{run_id}', wait_seconds={protocol.suggest_wait(progress['eta_s'], _wait_limit(core))})"
        paused = run.get("paused")
        if state == "paused" and paused:
            core.pause_told(run_id, paused)  # said once: later waits hold quietly until it resumes or ends
            lines.append(f"PAUSED BY: {protocol.who(paused['by'])}"
                         + (f" ({paused['reason']})" if paused.get("reason") else "")
                         + f", at {protocol.where_line(paused.get('progress') or progress)}.")
            lines.append(f"NEXT: do nothing unless the user tells you to. They resume it from the test bar or the "
                         f"panel; on their word use resume_run('{run_id}') or cancel_run('{run_id}'). "
                         f"wait_run('{run_id}', wait_seconds={_wait_limit(core)}) holds until it resumes or ends.")
        elif state == "needs_agent":
            lines.append(f"NEXT: answer the requests above, then {wait}.")
        elif state == "needs_user" and signins and not run["permissions"]:
            lines.append(f"NEXT: answer the SIGNIN request with a working account you know (seeders, the development "
                         f"database), or ask the user for one; then {wait}.")
        elif state == "needs_user":
            lines.append(f"NEXT: ask the user, relay the answer, then {wait}.")
        else:
            lines.append(f"NEXT: {wait}.")
        return "\n".join(lines)

    compare = core.compare(run_id) if summary else None
    if compare is not None:
        line = f"New: {new_count_text(compare)} · fixed: {len(compare['fixed'])} · still open: {compare['open']}"
        if compare.get("previous"):
            line += (f" (compared with the previous run {compare['previous']}, as no baseline is accepted; "
                     "accept_baseline(run_id) fixes what counts as known)")
        elif not compare["baseline"]:
            line += " (no baseline yet; accept_baseline(run_id) stops reporting these again)"
        elif compare.get("baseline_from"):
            line += (f" (baseline of project {compare['baseline_from']['id']} “{compare['baseline_from']['name']}”, "
                     "another checkout of the same git repository; accept_baseline(run_id) gives this one its own)")
        lines.append(line)
        for change in (compare.get("changed") or [])[:5]:
            fixed, remaining = len(change["fixed_elements"]), len(change["remaining"])
            lines.append(f"Partly fixed: #{change['ref']} {change['title']} on {_path(change['url'])}: "
                         f"{fixed} element{'s' if fixed != 1 else ''} fixed, {remaining} remain"
                         + (f", {len(change['added'])} new" if change["added"] else "")
                         + (f" (now: {', '.join(change['remaining'][:3])})" if remaining else ""))
    impact = (run.get("options") or {}).get("impact") or {}
    if impact:
        lines.append(f"Changed files: {impact.get('files', 0)} -> {len(impact.get('paths') or [])} pages tested first"
                     + (f"; {len(impact['unmapped'])} could affect every page (e.g. {impact['unmapped'][0]}), so all "
                        "were tested" if impact.get("unmapped") else ""))
    untested = summary.get("untested") or {}
    if untested.get("total"):
        reasons = ", ".join(f"{k} {v}" for k, v in sorted(untested["by_reason"].items(), key=lambda kv: -kv[1]))
        lines.append(f"Routes not opened: {untested['total']} of the pages known from the code and from links "
                     f"({reasons}): list_untested('{run_id}').")
    lines += _blocked_lines(run, summary)
    lines += _coverage_lines(summary, run_id)
    lines += load_lines(summary.get("load"), run_id)
    third = (summary.get("issues") or {}).get("third_party") or {}
    if third.get("total"):
        sources = ", ".join(f"{k} ×{v}" for k, v in sorted(third["by_source"].items(), key=lambda kv: -kv[1])[:3])
        lines.append(f"Third-party: {third['total']} issues from outside scope.scripts / scope.selectors "
                     f"({sources}); not in this report or in pass/fail: list_issues('{run_id}', origin='third_party').")
    site = (summary.get("issues") or {}).get("site") or {}
    if site.get("total"):
        kinds = ", ".join(f"{k} ×{v}" for k, v in sorted(site["by_kind"].items(), key=lambda kv: -kv[1])[:4])
        lines.append(f"Site: {site['total']} issues about the site as a whole ({kinds}), not the project under test; "
                     f"out of pass/fail: list_issues('{run_id}', origin='site').")
    access = summary.get("api_access") or {}
    if access.get("routes"):
        lines.append(f"REST access: {access['routes']} routes × {len(access.get('identities') or [])} identities "
                     f"({', '.join(access.get('identities') or [])}) from {access.get('source', '')}; "
                     + _access_counts(access))
    lines += _run_facts(summary)
    notices = summary.get("notices") or []
    for notice in [n for n in notices if n.get("level", "attention") != "info"][:3]:
        hint = " [a text model would decide this]" if notice.get("needs_model") else ""
        lines.append(f"Note: {notice['title']}{hint}. {clip(notice['detail'], 320)}")
    for notice in [n for n in notices if n.get("level") == "info"][:2]:  # expected behaviour, kept short
        lines.append(f"Info: {notice['title']}.")
    if any(re.search(r"^\s*- audit\b", str(item.get("yaml") or ""), re.M) for item in run.get("plan") or []):
        lines.append("Audit steps checked the page as it was at that step, without reloading it; each finding "
                     "names the step it was taken after (get_issue).")
    failed = [r for r in run["results"] if r["status"] == "failed"]
    by_cause: dict[str, list[dict[str, Any]]] = {}
    for result in failed:
        by_cause.setdefault(failure_cause(result)[0], []).append(result)
    if failed and set(by_cause) != {"app"}:  # the harness's mistakes apart from the app's, before any detail
        split = failure_split([{"cause": cause} for cause, group in by_cause.items() for _ in group])
        lines.append("FAILURES: " + split_line(split) + (
            ": the harness was wrong, not the app (status incomplete, not failed)"
            if summary.get("harness_only") else ""))
    for cause in ("app", "scenario", "tool", "environment", "unclear"):
        group = by_cause.get(cause) or []
        if not group:
            continue
        lines.append(f"Failed scenarios, {CAUSES[cause]}:" if len(by_cause) > 1 or cause != "app"
                     else "Failed scenarios:")
        lines += [f"- {r['name']}: {clip(r['error'] or '', 400)}" + _reclassified(r)
                  + (" [unverified expectation, not an app defect]" if failure_cause(r)[1].get("unverified") else "")
                  for r in group[:5]]
    lines.append(f"Panel: {panel_url}/runs/{run_id}")
    lines.append(f"STATE: {state}")
    shown = compare["shown"] if compare is not None else run["issues"]
    # The header, navigation and footer every page shares: listed apart, never as one page's content.
    layout = [i for i in shown if (i.get("details") or {}).get("layout")]
    shown = [i for i in shown if not (i.get("details") or {}).get("layout")]
    if layout:
        lines.append(f"Shared layout (header, navigation, footer; on every page, so once each) ({len(layout)}):")
        lines += _group_lines(layout, max(2, max_issues // 3))
    if shown:
        touched, rest = split_by_change(shown, impact.get("paths") or [])
        if touched:
            lines.append(f"New issues on the pages your change touches ({len(touched)}):")
            lines += _group_lines(touched, max_issues)
            if rest:
                lines.append(f"New issues elsewhere ({len(rest)}; on other pages too, e.g. the shared layout):")
                lines += _group_lines(rest, max(3, max_issues - len(touched)))
        else:
            lines.append("New issues (worst first):" if compare is not None else "Issues (worst first):")
            lines += _group_lines(shown, max_issues)
        lines.append(f"NEXT: get_issue(issue_id='#...') for detail and screenshot; list_issues('{run_id}', "
                     f"new_only=true) for every new one; "
                     "fix, then run again.")
    elif compare is not None and status == "failed" and not failed:
        lines.append(f"No new issues, but the run failed on blocking issues already in the baseline: "
                     f"list_issues('{run_id}', min_severity='high').")
    elif status in ("passed", "incomplete") and not layout:
        lines.append("No new issues." if compare is not None and compare["baseline"] else
                     ("No issues found." if not run["issues"] else "No new issues above the minimum severity."))
    if not any(line.startswith("NEXT:") for line in lines):
        lines.append(_next_when_finished(run_id, status, bool(failed)))
        log.debug("run %s: finished report closes with %s", run_id, lines[-1][:60])
    lines += _screenshot_lines(core, run_id, run) if summary else []
    lines += _no_model_lines(core, summary, run.get("project_id") or "")
    return "\n".join(lines)


def _next_when_finished(run_id: str, status: str, failed: bool) -> str:
    """The NEXT line of a finished run that lists no new issue: every report names one next call, or says none."""
    if status in ("interrupted", "error"):
        return f"NEXT: resume_run('{run_id}') runs the scenarios that are left, in this run."
    if status == "cancelled":
        return "NEXT: nothing. The run was cancelled; start a new one when the user asks."
    if failed:
        return "NEXT: read the failed scenarios above; fix, then run again."
    if status == "failed":
        return f"NEXT: list_issues('{run_id}', min_severity='high') for what blocks the run; fix, then run again."
    return f"NEXT: nothing to fix; get_coverage('{run_id}') says what was tested."


def _screenshot_lines(core: LeanQA, run_id: str, run: dict[str, Any], limit: int = 20) -> list[str]:
    """The screenshots of the steps (screenshot steps and failures), name -> path, and where the rest are."""
    shots = core.run_screenshots(run_id, run)
    steps = [s for s in shots if s["source"] in ("step", "failure")]
    if not steps:  # issue screenshots: get_issue gives each, get_run_summary lists them all
        return []
    lines = [f"SCREENSHOTS of steps (all {len(shots)} with paths: get_run_summary; folder "
             f"{core.settings.artifacts_dir / run_id}):"]
    lines += [f"- {s['name']}{' (failure)' if s['source'] == 'failure' else ''} → {s['path']}"
              for s in steps[:limit]]
    if len(steps) > limit:
        lines.append(f"- and {len(steps) - limit} more: get_run_summary lists every one")
    return lines


def _user_action_lines(core: LeanQA, run_id: str) -> list[str]:
    """What people did during the run, so the agent can tell its user and never acts against them. New ones are
    marked; each is reported as new exactly once."""
    actions = core.user_actions(run_id)
    if not actions:
        return []
    new = {a.get("n") for a in core.untold_user_actions(run_id)}
    core.user_actions_told(run_id)
    lines = ["USER ACTIONS (done by a person, not by you; tell your user, and do not undo them or restart the run "
             "unless they ask):"]
    for action in actions[-12:]:
        where = protocol.where_line(action.get("progress") or {})
        lines.append(f"- {'NEW ' if action.get('n') in new else ''}{protocol.who(action.get('by', ''))} "
                     f"{protocol.action_text(action.get('kind', ''))}"
                     + (f" ({action['detail']})" if action.get("detail") else "")
                     + f" at {where}" + (f". Effect: {action['effect']}" if action.get("effect") else "") + ".")
    if len(actions) > 12:
        lines.insert(1, f"- ({len(actions) - 12} earlier actions: get_user_actions('{run_id}'))")
    return lines


def _coverage_lines(summary: dict[str, Any], run_id: str) -> list[str]:
    coverage = summary.get("coverage") or {}
    lines = []
    from ..scenarios.scope import coverage_verdict

    verdict = coverage_verdict(summary, f"get_coverage('{run_id}')")
    if verdict:
        lines.append(verdict["text"])
    if coverage.get("inert_links"):
        lines.append(f"Links that did nothing when clicked: {len(coverage['inert_links'])} (reported as issues).")
    api = summary.get("api") or {}
    if api.get("called") or api.get("untested"):
        lines.append(f"API: {len(api.get('called') or [])} endpoint(s) called by the pages and checked"
                     + (f"; {len(api['untested'])} documented endpoint(s) no page called, so not tested "
                        f"(get_coverage('{run_id}'))" if api.get("untested") else "") + ".")
    return lines


def _no_model_lines(core: LeanQA, summary: dict[str, Any], project_id: str) -> list[str]:
    """No model configured: the full advice once per project (connect also gives it), then one short line."""
    if not summary or core.router().text_enabled:
        return []
    if project_id and core.db.get_knowledge(project_id, "told:no_model") is None:
        core.db.set_knowledge(project_id, "told:no_model", "1")
        return ["AI: no model in LeanQA; tell the user once a model saves your tokens (get_ai_status)."]
    return ["AI: no model in LeanQA (get_ai_status)."]


NO_MODEL_TIP = (
    "LeanQA still ran every local check (they need no AI) and sent the few decisions it could not make to you as "
    "REQUESTs. TELL THE USER: adding a cheap or local model in the LeanQA panel (Settings > Models; Ollama or any "
    "OpenAI-compatible API) lets LeanQA answer those itself, so this agent spends fewer tokens. Until then you save "
    "tokens by: waiting with wait_run (free), testing only what changed (paths=[...] or changed_files with "
    "only_changed=true), asking only the checks needed (checks=[...]), list_issues with min_severity, accept_baseline "
    "so only new issues are reported, and writing journeys yourself as scenarios instead of a goal.")


def _wait_limit(core: LeanQA) -> int:
    return max(1, int(core.settings.agent_wait_max_s))


def _capped_note(core: LeanQA, run_id: str, capped: bool) -> str:
    """Say so when a wait was cut to the most one call may wait, and the run is still going."""
    if not capped or core.run(run_id)["status"] not in ACTIVE:
        return ""
    return (f"Waited {_wait_limit(core)}s, the most one call waits (LEANQA_AGENT_WAIT_MAX_S); the run is still going. "
            "Call wait_run again to keep waiting.\n")


def _secrets(raw: Any) -> dict[str, str] | None:
    """The ``secrets`` argument: {NAME: value}, or JSON text of it."""
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict):
        return None
    return {str(k): str(v) for k, v in raw.items() if v is not None}


def _literal_secret_warning(scenario_yaml: str) -> str:
    """A password typed into a saved scenario is stored with it: point to ${NAME} instead."""
    from ..scenarios.model import SECRET_FIELD

    try:
        scenarios = parse_scenarios(scenario_yaml)
    except ScenarioError:
        return ""
    for scenario in scenarios:
        for step in scenario.steps:
            if step.action == "fill" and step.target is not None and isinstance(step.value, str) and step.value \
                    and "${" not in step.value and SECRET_FIELD.search(step.target.describe()):
                return ("\nWARNING: a password-like field is filled with a literal value, which is now stored with "
                        "the scenario. Write ${QA_ADMIN_PASSWORD} (any NAME) instead and pass the value as "
                        "run_project(secrets={...}) or in signin.env_file; update_scenario to replace it.")
    return ""


def answers_text(statuses: dict[str, int] | None) -> str:
    """Status codes as `200×1840, 409×35, 503×2`, sorted by code; empty when nothing answered."""
    def code(item: tuple[str, int]) -> tuple[int, str]:
        return (int(item[0]), "") if str(item[0]).isdigit() else (10**9, str(item[0]))

    return ", ".join(f"{key}×{count}" for key, count in sorted((statuses or {}).items(), key=code))


def live_load_lines(core: LeanQA, run_id: str, full: bool = False) -> list[str]:
    """The LOAD line of a running load test."""
    try:
        stats = core.load_stats(run_id)
    except (ValueError, NotFound):
        return []
    live = stats.get("live")
    if not live:
        return ["LOAD: starting (signing in or waiting for the app)."]
    recent = live.get("last_10s") or {}
    line = (f"LOAD: {live['kind']}, stage {live['stage']}/{live['stages']}, {live['users']} visitors"
            + (f" (held at {live['manual_users']} by adjust_load)" if live.get("manual_users") is not None else "")
            + f", {recent.get('rps', 0)} req/s, p95 {recent.get('p95_ms')}ms, "
            f"{recent.get('error_rate', 0):.1%} failed, {recent.get('limited', 0)} rate-limited (last 10s); "
            f"{protocol.duration(live['elapsed_s'])} of {protocol.duration(live['planned_s'])}"
            + (", PAUSED" if live.get("paused") else ""))
    lines = [line]
    if full:
        total = live.get("total") or {}
        lines.append(f"So far: {total.get('requests', 0)} requests, p50 {total.get('p50_ms')}ms, p95 "
                     f"{total.get('p95_ms')}ms, p99 {total.get('p99_ms')}ms, answers {total.get('statuses')}"
                     + (f", errors {total.get('errors')}" if total.get("errors") else ""))
        here = live.get("this_stage") or {}
        if answers_text(here.get("statuses")):
            lines.append(f"Stage {live['stage']}/{live['stages']} so far: {here.get('requests', 0)} requests, "
                         f"answers: {answers_text(here.get('statuses'))}")
        if live.get("broke"):
            lines.append(f"Broke at stage {live['broke']['stage']}: {live['broke']['why']}")
        lines.append(f"NEXT: adjust_load('{run_id}', users=..|rps=..|extend_s=..|next_stage=true), "
                     f"pause_run / resume_run / cancel_run('{run_id}'), or wait_run('{run_id}').")
    return lines


def load_lines(result: dict[str, Any] | None, run_id: str, full: bool = False) -> list[str]:
    """What a finished load test found: totals, the breaking point, rate limiting, and per stage when ``full``."""
    if not result:
        return []
    total = result.get("total") or {}
    lines = [f"LOAD {result['kind']}: {total.get('requests', 0)} requests, peak {total.get('users', 0)} visitors, "
             f"{total.get('rps', 0)} req/s average, p50 {total.get('p50_ms')}ms / p95 {total.get('p95_ms')}ms / "
             f"p99 {total.get('p99_ms')}ms, {total.get('error_rate', 0):.1%} failed"
             + (f", {total.get('limited')} rate-limited" if total.get("limited") else "")
             + (f". {result['aborted']}" if result.get("aborted") and result["aborted"] != "stopped" else "") + "."]
    if result.get("broke"):
        broke = result["broke"]
        lines.append(f"Breaking point: {broke['users']} visitors ({broke['why']}, {broke['rps']} req/s).")
    limited = result.get("rate_limited")
    if limited:
        headers = ", ".join(f"{k}: {v}" for k, v in (limited.get("headers") or {}).items())
        lines.append(f"Rate limiting from {limited['at_s']}s at about {limited['rps_before']} req/s"
                     + (f" ({headers})" if headers else "") + ".")
    burst = result.get("burst")
    if burst:
        lines.append(f"Burst {burst['target']}: " + "; ".join(
            f"round {r['round']}: {r['accepted']}/{r['sent']} accepted {r['statuses']}" for r in burst["rounds"]))
    if full:
        for stage in result.get("stages") or []:
            lines.append(f"- stage {stage['index']}: {stage['users']} visitors, {stage['rps']} req/s, p95 "
                         f"{stage['p95_ms']}ms, {stage['error_rate']:.1%} failed, {stage['limited']} limited"
                         + (f", answers: {answers_text(stage.get('statuses'))}" if stage.get("statuses") else ""))
        for probe in (result.get("browser") or [])[:10]:
            lines.append(f"- browser at {probe['t']}s with {probe['users']} visitors: "
                         + (f"page loaded in {probe.get('load_ms')}ms (TTFB {probe.get('ttfb_ms')}ms)"
                            if "load_ms" in probe else f"failed: {probe.get('error')}"))
    elif result.get("stages"):
        lines.append(f"Per stage and over time: get_load_stats('{run_id}').")
    return lines


SCENARIO_SHAPES = ("YAML text (one scenario, or `scenarios:` with a list), an object {name, steps}, a list of "
                   "those objects or of YAML strings, or a bare list of steps")
SCENARIO_EXAMPLE = "name: Sign in\nsteps:\n  - goto: /login\n  - fill: {target: {label: Email}, value: a@b.c}\n  - click: Sign in"


_SCENARIO_OBJECT = {"type": "object", "required": ["name", "steps"],
                    "properties": {"name": {"type": "string"},
                                   "steps": {"type": "array", "items": {"type": "object"},
                                             "description": "one action per item, e.g. {\"goto\": \"/login\"}"}}}
# The real shape of `scenarios` for callers (the value itself is checked by parse_scenarios, whose errors say what
# was wrong in one line rather than a validation dump).
ScenariosArg = Annotated[Any, WithJsonSchema({
    "description": "User journeys: " + SCENARIO_SHAPES + ". Checks: expect_text, expect_no_text, expect_url, "
                   "expect_title, expect_visible, expect_hidden, expect_value, expect_count, expect_status, "
                   "expect_response (alias expect_request) and wait_for (there is no assert_*); a check passes only on what it names. "
                   "Call get_scenario_format once for every step and value.",
    "anyOf": [{"type": "string"}, _SCENARIO_OBJECT,
              {"type": "array", "items": {"anyOf": [{"type": "string"}, _SCENARIO_OBJECT]}}, {"type": "null"}],
    "examples": [SCENARIO_EXAMPLE, [SCENARIO_EXAMPLE],
                 [{"name": "Home", "steps": [{"goto": "/"}, {"expect_text": "Welcome"}]}]],
    "default": None,
})]


# The values a tool takes, as a schema an agent can read. Each list is kept equal to the code that consumes it by
# tests/test_round19.py (SEVERITY_ORDER, CAUSES, load.model.Kind, the formats render_report knows).
Severity = Literal["", "critical", "high", "medium", "low", "info"]  # "" = no filter
Origin = Literal["own", "third_party", "site", "all"]
IssueFormat = Literal["text", "json"]
ReportFormat = Literal["json", "xml", "junit", "junit.xml", "html"]
FailureCause = Literal["app", "scenario", "tool", "environment", "unclear"]
InspectPart = Literal["html", "text", "outline", "perf", "storage", "screenshot"]
SigninSetup = Literal["", "skip", "ask"]  # "" = not answered
# test_website's signin is read without regard to case or spaces, so the enum is shown but nothing is rejected.
SigninArg = Annotated[str, WithJsonSchema({"type": "string", "enum": ["", "skip", "ask"], "default": ""})]
# settings: an object of leanqa.yml / project keys, or its JSON or YAML text; changed_files and routes: a list of paths,
# or one text with a path per line.
SettingsArg = Annotated[Any, WithJsonSchema({
    "anyOf": [{"type": "object"}, {"type": "string"}, {"type": "null"}], "default": None})]
PathListArg = Annotated[Any, WithJsonSchema({
    "anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "string"}, {"type": "null"}],
    "default": None})]


def _shape(value: Any) -> str:
    """A short name for what a caller passed: "a number", "a list of numbers"..."""
    names = {str: "text", dict: "an object", list: "a list", int: "a number", float: "a number", bool: "true/false",
             type(None): "null"}
    if isinstance(value, list):
        plural = {str: "YAML strings", dict: "objects", list: "lists", int: "numbers", float: "numbers",
                  bool: "booleans", type(None): "nulls"}
        kinds = sorted({plural.get(type(v), type(v).__name__) for v in value})
        return f"a list of {' and '.join(kinds)}" if kinds else "an empty list"
    return names.get(type(value), type(value).__name__)


def parse_scenarios(raw: Any) -> list[Scenario]:
    """Accept YAML text, one scenario object, or a list of objects or YAML strings. Raises ScenarioError with one
    line that names what was received and what is expected."""
    from ..scenarios.model import load_yaml

    if raw in (None, "", []):
        return []
    received = _shape(raw)
    if isinstance(raw, str):
        raw = load_yaml(raw)
    if isinstance(raw, dict) and "scenarios" in raw:
        raw = raw["scenarios"]
    items: list[Any] = []
    for item in raw if isinstance(raw, list) else [raw]:
        if isinstance(item, str) and item.strip():
            item = load_yaml(item)  # a list of YAML strings, one scenario (or a `scenarios:` list) each
            if isinstance(item, dict) and "scenarios" in item:
                item = item["scenarios"]
            items += item if isinstance(item, list) else [item]
        else:
            items.append(item)
    if items and all(isinstance(i, dict) and "name" not in i and len(i) == 1 for i in items):
        items = [{"name": "Agent scenario", "steps": items}]  # a bare list of steps
    wrong = [i for i in items if not isinstance(i, dict)]
    if wrong:
        raise ScenarioError(f"got {received} (an item is {_shape(wrong[0])}); expected {SCENARIO_SHAPES}")
    return [Scenario.from_dict(item) for item in items]


def scenario_error(exc: Exception) -> str:
    """One line for invalid scenarios, with a pointer to the format instead of the whole guide."""
    first, _, rest = str(exc).partition("\n")  # a YAML error keeps its line and caret below
    return (f"The scenarios are not valid: {first.rstrip('.')}. See get_scenario_format for the steps and an "
            "example." + (f"\n{rest}" if rest else ""))


# A goal that only asks to run scenarios: with none given it must not turn into "explore every page".
SCENARIOS_ONLY_GOAL = re.compile(
    r"\b(run|execute|test|check)\s+(only\s+)?(these|those|my|the|our|following|given|attached|provided|below)"
    r"(\s+(given|following|attached|provided))?\s+scenarios?\b|\bonly\s+(the\s+)?(given\s+|my\s+|these\s+)?"
    r"scenarios?\b|^\s*scenarios?(\s+only)?\s*\.?\s*$", re.IGNORECASE)


def _scope(paths: Any, checks: Any, selector: str, follow_links: bool) -> dict[str, Any] | None:
    """The part of the project an agent asked to test; None for the whole thing with every check. Raises
    ScopeError for an unknown check."""
    from ..scenarios import scope as scoping

    paths = scoping.clean_paths(_as_list(paths) if isinstance(paths, str) else paths)
    named = _as_list(checks) if isinstance(checks, str) else (checks or [])
    if isinstance(checks, list | tuple) and not checks:
        named = [scoping.NONE]  # an explicit checks=[]: the given scenarios only, no audits
    if not paths and not named and not selector:
        return None
    known, unknown = scoping.split_checks(named)
    return {"paths": paths, "checks": known, "selector": (selector or "").strip(),
            "follow_links": bool(follow_links), **({"ignored": unknown} if unknown else {})}


async def delegate_test(core: LeanQA, *, url: str, goal: str = "", scenarios: Any = None, project_path: str = "",
                        wait_seconds: int = 45, approve_side_effects: bool = False, panel_url: str = "",
                        settings: Any = None, unattended: bool = False, paths: Any = None, checks: Any = None,
                        selector: str = "", follow_links: bool = False, secrets: dict[str, str] | None = None,
                        changed_files: Any = None, only_changed: bool = False, include_json: bool = False,
                        save_scenarios: bool = False, signin: str = "", skip_checks: Any = None) -> str:
    """Shared by the MCP tool and the REST endpoint for agents without MCP."""
    if not url or not url.startswith(("http://", "https://")):
        return failed("Give the URL where the app is running, including http:// (for example http://localhost:3000).",
                      "invalid_argument" if url else "missing_argument",
                      "test_website(url='http://localhost:3000') with the address where the app runs.")
    url = url.rstrip("/")
    try:
        custom = parse_scenarios(scenarios)
    except ScenarioError as exc:
        text = scenario_error(exc)
        if SCENARIO_SHAPES in text:
            return text  # a wrong shape is answered in one line, and that line already names the next call
        return _invalid_scenario(text)
    from .. import serverlock
    from ..scenarios import intent
    from ..scenarios import scope as scoping
    from ..scenarios.scope import CHECKS, ScopeError

    try:
        scope = _scope(paths, checks, selector, follow_links)
    except ScopeError as exc:  # no known check at all: nothing to run
        return failed(str(exc).split(" Known: ")[0] + " Nothing was started. Each check: "
                      + "; ".join(f"{k}: {v}" for k, v in CHECKS.items())
                      + ". Or \"scenarios\" (also \"none\") to run only the given scenarios.",
                      "invalid_argument", f"test_website(url='{url}', checks=[...]) with names from the list above.")
    try:
        signin_mode = scoping.signin_choice(signin, goal)
        skipped, skip_unknown = scoping.split_skipped(skip_checks)
    except ScopeError as exc:  # a value that means nothing must not start a run that does the opposite
        return failed(str(exc).split(" Known: ")[0].rstrip(".") + ". Nothing was started. Checks: "
                      + ", ".join(CHECKS) + ".", "invalid_argument",
                      f"test_website(url='{url}', signin='skip', skip_checks=[...]) with the values the message names.")
    wants = intent.read_goal(goal)
    named_checks = [str(c).strip().lower() for c in (_as_list(checks) if isinstance(checks, str) else checks or [])]

    base = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}"
    try:
        project, bound = await core.bind_project(path=project_path, base_url=base)
    except ValueError as exc:
        return _folder_failure(str(exc), f"test_website(url='{url}', project_path='<absolute folder>')")

    if not custom and not scope and SCENARIOS_ONLY_GOAL.search(goal or ""):
        return failed("No scenarios arrived, and the goal asks to run only scenarios, so nothing was started (LeanQA "
                      "would otherwise have explored the whole site). Pass them as `scenarios` (YAML text or a list "
                      "of objects; get_scenario_format shows the format), or say what to test in the goal.",
                      "missing_argument", f"test_website(url='{url}', scenarios=<your YAML>); get_scenario_format() "
                      "shows the format.")
    # Given scenarios are the selection: a goal never adds pages or packs to them (it stays the run's description).
    planned, needs_flow = generator.scenarios_for_goal(goal) if not custom and not scope else ([], False)
    notes: list[str] = [f"Note: {bound}."] if bound else []
    if skip_unknown:
        notes.append(f"Note: unknown check name {scoping.unknown_text(skip_unknown)} in skip_checks left out; the "
                     "others were skipped.")
        serverlock.log(core.settings.home, f"test_website: unknown skip_checks left out: {skip_unknown}")
    if signin_mode == "skip":
        why = "signin=\"skip\"" if str(signin).strip().lower() == "skip" else "your goal says so"
        notes.append(f"PLAN: sign-in is skipped ({why}); pages that need it are reported as not tested. "
                     "Pass signin=\"ask\" to be asked for an account instead.")
        serverlock.log(core.settings.home, f"test_website: sign-in skipped ({why})")
    # Forms need permission to submit test data: not planned unless the caller named them or approved the side
    # effects, and never when the goal says no form is to be submitted (round 18).
    named_forms = "forms" in named_checks or bool(re.search(generator.FORMS_PATTERN, intent.without_negated(goal), re.I))
    if wants["forms"] is False:
        drop_forms = "the goal says no form is to be submitted"
    elif not approve_side_effects and not named_forms and not _declared_submit(project, settings, base):
        drop_forms = ("approve_side_effects is false. Pass approve_side_effects=true to run it, or "
                      "checks=[..., \"forms\"] to be asked first")
    else:
        drop_forms = ""
    leave_out = [*skipped, *(["forms"] if drop_forms else [])]
    if planned and leave_out:
        before = [s.name for s in planned]
        planned = generator.drop_checks(planned, leave_out)
        gone = [n for n in before if n not in [s.name for s in planned]]
        if gone:
            serverlock.log(core.settings.home, f"test_website: left out of the plan: {gone} ({leave_out})")
        if drop_forms and any(generator.pack_key(n) == "forms" for n in gone):
            notes.append(f"PLAN: the forms check was left out: {drop_forms}.")
        if skipped and gone:
            notes.append("PLAN: skip_checks left out: " + ", ".join(gone) + ".")
        if not planned and not custom and not needs_flow:
            return failed("skip_checks (and the forms rule) left out every check this run would have run, so "
                          "nothing was started. Skipped: " + ", ".join(leave_out) + ".", "nothing_to_do",
                          f"test_website(url='{url}', skip_checks=[...]) naming fewer checks, or checks=[...] to say "
                          "what to run.")
    if skipped and custom and not scope:
        notes.append("PLAN: skip_checks changes nothing here: only your scenarios run.")
    pruned = False

    def prune_scope() -> str:
        """The scope's checks without what was skipped and without forms the run may not submit; run once, after
        the checks, the defaults and the goal's additions are worked out. A message when nothing is left."""
        nonlocal pruned
        if pruned or not scope or scoping.scenarios_only(scope["checks"]):
            return ""
        pruned = True
        dropped = [c for c in skipped if c in scope["checks"]]
        if dropped:
            scope["checks"] = [c for c in scope["checks"] if c not in dropped]
            notes.append(f"PLAN: skip_checks left out {', '.join(dropped)}.")
            serverlock.log(core.settings.home, f"test_website: skip_checks left {dropped} out of the scope")
        if drop_forms and "forms" in scope["checks"]:
            scope["checks"] = [c for c in scope["checks"] if c != "forms"]
            notes.append(f"PLAN: the forms check was left out: {drop_forms}.")
            serverlock.log(core.settings.home, f"test_website: the forms check was left out: {drop_forms}")
        if not scope["checks"]:
            return failed("skip_checks (and the forms rule) left out every check of this run, so nothing was "
                          "started. Skipped: " + ", ".join(leave_out) + ".", "nothing_to_do",
                          f"test_website(url='{url}', skip_checks=[...]) naming fewer checks, or checks=[...] to say "
                          "what to run.")
        return ""
    if scope and scope.get("ignored"):
        from ..scenarios.scope import unknown_text

        notes.append(f"Note: unknown check name {unknown_text(scope['ignored'])} left out; the other checks ran.")
        from .. import serverlock

        serverlock.log(core.settings.home, f"test_website: unknown checks left out: {scope['ignored']}")
    if custom and goal:  # said only when a goal came with them: without one there is nothing to misread
        rows = sum(len(s.expand_rows()) for s in custom)
        notes.append(f"PLAN: only your {rows} scenario{'s' if rows != 1 else ''} (the goal adds nothing to them).")
    elif goal and scope:
        # paths decide the pages; the goal may name checks that were left out of `checks`, and those are added.
        if scoping.scenarios_only(scope["checks"]):
            notes.append("PLAN: checks asks for scenarios only and none were given, so the goal added nothing.")
        else:
            added = [c for c in generator.checks_for_goal(goal) if c not in scope["checks"]]
            scope["checks"] = [*scope["checks"], *added]
            notes.append("PLAN: paths/checks decide what runs; your goal also names "
                         + (f"{', '.join(added)}, added to the checks." if added else
                            "no check beyond them, so it added nothing (it stays the run's description)."))
            if message := prune_scope():
                return message
        if generator.FLOW_HINT.search(intent.without_negated(goal)) and not scoping.scenarios_only(scope["checks"]):
            # The goal names a journey: plan it inside the paths, or stop before anything runs with a stub.
            from .. import serverlock

            openable = [p for p in scope.get("paths") or [] if ":" not in p and "*" not in p] or [_path(url)]
            router = core.router()
            flows = (await generator.plan_with_ai(router, project, goal, paths=openable)
                     if router.text_enabled else [])
            if not flows:
                serverlock.log(core.settings.home, "test_website: a journey in the goal with paths and no model; "
                               "returned a stub instead of starting")
                return ("STATE: needs_agent (request kind: plan)\n"
                        "Your goal names a journey (" + clip(goal, 120) + ") and LeanQA has no text model to plan its "
                        "steps, so nothing was started: the paths alone would only run the page checks. Fill in "
                        "this scenario and pass it with the same paths:\n\n"
                        + generator.journey_stub(goal, openable[0])
                        + f"\n\nNEXT: test_website(url='{url}', paths={scope.get('paths') or [openable[0]]}, "
                        "scenarios=<your YAML>). To run only the page checks, drop the journey from the goal. "
                        "get_scenario_format lists every step.")
            planned = flows + scoping.scenarios_for_scope(
                scope["paths"], scope["checks"], follow_links=scope["follow_links"], selector=scope["selector"],
                start=_path(url) if urlsplit(url).path not in ("", "/") else "")
            serverlock.log(core.settings.home, f"test_website: planned {len(flows)} journey(s) inside the paths")
            notes.append(f"PLAN: {len(flows)} journey scenario(s) planned from your goal inside the paths ("
                         + ", ".join(f.name for f in flows) + "), beside the requested checks.")
    elif goal and [s.name for s in planned] == [generator.START_PAGE_ONLY["name"]]:
        notes.append("PLAN: your goal names no known check and no journey, so only the start page is audited. "
                     "An empty goal audits the whole site; checks=[...] picks checks by name.")
    elif goal:
        notes.append("PLAN: your goal was read as: " + (", ".join(s.name for s in planned) or "a user journey")
                     + (" + a user journey" if needs_flow and planned else "")
                     + ". For an exact selection pass paths=[...] and/or checks=[...] instead of a goal.")
    if message := prune_scope():  # a scope without a goal, or with given scenarios: the same rules
        return message
    if needs_flow and not custom:
        router = core.router()
        flows = await generator.plan_with_ai(router, project, goal) if router.text_enabled else []
        if flows:
            planned = flows + planned
            notes.append(f"Planned {len(flows)} journey scenario(s) from your goal with the cheapest configured model.")
        elif not planned:
            return (
                "STATE: needs_agent (request kind: plan)\n"
                "Your goal describes a user journey. LeanQA has no text model configured, so it will not guess the "
                "steps, and nothing was started. Fill in this scenario, written from your goal:\n\n"
                + generator.journey_stub(goal, _path(url)) + "\n\nThe step format:\n" + DSL_REFERENCE
                + f"\nNEXT: test_website(url='{url}', scenarios=<your YAML>). To run only the page checks, drop the "
                "journey from the goal."
            )
        else:
            notes.append("The journey in your goal was not tested (no text model configured). Pass it as "
                         "`scenarios` (see get_scenario_format) to cover it.")
    if urlsplit(url).path not in ("", "/"):
        for scenario in custom + planned:  # start journeys and crawls from the page the agent pointed at
            if scenario.steps and scenario.steps[0].action == "crawl":
                value = dict(scenario.steps[0].value or {})
                value["start"] = [_path(url), *value.get("start", [])]
                area = urlsplit(url).path.rstrip("/").rsplit("/", 1)[0]
                if "goal" in scenario.tags and area and not value.get("stay_under"):
                    # A crawl a goal asked for stays in the part of the site the goal points at (round 14).
                    value["stay_under"] = area + "/"
                scenario.steps[0].value = value
    if scope and urlsplit(url).path not in ("", "/"):
        scope["start"] = _path(url)  # every pass over the scope (desktop, phone, tablet) starts at the page given
    start = _path(url) if urlsplit(url).path not in ("", "/") else ""
    if start:  # the run opens this page first, whatever scenarios it plans or was given (round 18)
        serverlock.log(core.settings.home, f"test_website: the page {start} is the run's start page")
    try:
        run = await core.start_run(project["id"], scenarios=custom + planned, options={
            "agent": True, "goal": goal, "auto_approve": approve_side_effects,
            "bound_by": "folder" if project_path else "address",
            **({"start": start} if start else {}), **({"signin": "skip"} if signin_mode == "skip" else {}),
            **({"no_forms": True} if wants["forms"] is False else {}),
            **({"given_only": True} if custom and not scope else {}),
            **({"planned_only": True} if not custom and not scope else {}),  # only_changed may replace the plan
            "settings": _with_unattended(settings, unattended), **({"scope": scope} if scope else {}),
            **({"changed_files": _as_list(changed_files), "only_changed": only_changed} if changed_files else {}),
        }, secrets=_secrets(secrets))
    except ValueError as exc:
        return _start_failure(exc, project["id"])
    kept = ""
    if custom and save_scenarios:
        saved = _save_given(core, project["id"], custom)
        kept = f"Saved {saved} scenario{'s' if saved != 1 else ''} to the project (run_project runs them)."
    elif custom:
        kept = "Scenarios not saved (save_scenarios=true)."
    await _wait(core, run["id"], wait_seconds)
    report = run_report(core, run["id"], panel_url)
    if kept:  # after the report: its first line carries the run id
        report += "\n" + kept
    if include_json and core.run(run["id"])["status"] not in ACTIVE:
        report += "\nJSON: " + json.dumps(run_json(core, run["id"]), ensure_ascii=False)
    return "\n".join([*notes, report]) if notes else report


def _save_given(core: LeanQA, project_id: str, scenarios: list[Any]) -> int:
    """Keep the scenarios an agent passed in the project: one with the same name is replaced, not doubled."""
    from .. import serverlock

    known = {row["name"]: row for row in core.scenarios(project_id) if row["source"] == "agent"}
    for scenario in scenarios:
        row = known.get(scenario.name)
        core.save_scenario(project_id, scenario.to_yaml(), source="agent", scenario_id=row["id"] if row else None)
    serverlock.log(core.settings.home, f"test_website: saved {len(scenarios)} given scenario(s) to {project_id}")
    return len(scenarios)


def _when(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError):
        return "unknown time"


def issue_text(core: LeanQA, issue: dict[str, Any], panel_url: str) -> str:
    """get_issue's answer: one occurrence of an issue, from the run it was found in."""
    details = {k: v for k, v in (issue.get("details") or {}).items()
               if k in ("rule", "elements", "html", "resource", "status", "form", "payload", "link", "missing",
                        "metrics", "step", "selector", "healed", "occurrences", "viewport", "ratio")}
    raw = issue.get("details") or {}
    lines = [
        f"[{issue['severity']}] {issue['kind']}: {issue['title']}",
        f"URL: {issue['url']}", f"Scenario: {issue['scenario']}",
        f"Run: {issue['run_id']} ({_when(issue.get('created_at'))})",
    ]
    if raw.get("after_step"):
        lines.append(f"Captured after: {raw['after_step']} (the page as it was then; an audit step checks the "
                     "open page without reloading it)")
    if int(raw.get("occurrences") or 1) > 1:
        pages = raw.get("pages") or []
        steps = raw.get("seen_after") or []
        lines.append(f"Seen {raw['occurrences']} times in this run: the same finding"
                     + (f" on {len(pages)} pages" if len(pages) > 1 else " on the same page")
                     + (f", after {'; '.join(steps[:5])}" if steps else "") + ".")
    lines += ["", issue["description"]]
    if details:
        lines += ["", "Details:"] + [f"- {key}: {str(value)[:400]}" for key, value in details.items()]
    if raw.get("call_log"):  # the browser's own account of what it tried, whole
        lines += ["", "Browser call log:", str(raw["call_log"])]
    by_page = raw.get("elements_by_page") or {}
    if by_page:
        lines += ["", "Elements per page:"] + [f"- {_path(url)}: {', '.join(map(str, found))[:300]}"
                                               for url, found in by_page.items()]
    if issue.get("rule"):  # the same rule on other pages is a separate issue: list them with their elements
        others = core.db.query("SELECT * FROM issues WHERE run_id = ? AND rule = ? AND id != ? "
                               "ORDER BY created_at LIMIT 10", [issue["run_id"], issue["rule"], issue["id"]])
        if others:
            lines += ["", f"Same rule on {len(others)} other page(s):"]
            for other in others:
                found = (other.get("details") or {}).get("elements") or []
                lines.append(f"- {_path(other['url'])} #{other.get('ref') or other['id']}"
                             + (f": {', '.join(map(str, found[:5]))[:300]}" if found else ""))
    if issue["screenshot"]:
        when = ("taken right after the failing step, once its check had failed" if issue["kind"] == "assertion"
                else "of the page when the issue was found")
        lines += ["", f"Screenshot ({when}): {panel_url}/artifacts/{issue['screenshot']}",
                  f"Screenshot file: {core.settings.artifacts_dir / issue['screenshot']}"]
    if raw.get(ISSUE_HTML_KEY):  # the page's markup when the issue was found, a file an agent can read
        lines.append(f"HTML file: {core.settings.artifacts_dir / raw[ISSUE_HTML_KEY]}")
    history = core.issue_history(issue)
    older = [h for h in history if (h.get("created_at") or 0) < (issue.get("created_at") or 0)]
    before = (older[0].get("details") or {}).get("all_elements") if older else None
    now = raw.get("all_elements")
    if before is not None and now is not None:  # what changed since the run before, element by element
        fixed = [e for e in before if e not in now]
        added = [e for e in now if e not in before]
        if fixed or added:
            lines += ["", f"Since run {older[0]['run_id']}: {len(fixed)} element(s) fixed, {len(now)} remain"
                      + (f", {len(added)} new" if added else "") + "."]
            lines += [f"- fixed: {e}" for e in fixed[:10]] + [f"- remains: {e}" for e in now[:10]]
            lines += [f"- new: {e}" for e in added[:10]]
    if history:  # the same id in other runs: each its own step and screenshot, so never mixed into this one
        lines += ["", f"Also seen in {len(history)} other run(s), newest first (get_issue with run_id for one):"]
        for other in history:
            step = (other.get("details") or {}).get("step")
            lines.append(f"- run {other['run_id']} ({_when(other.get('created_at'))})"
                         + (f": step {step}" if step else "") + f": {other['title'][:120]}")
    return "\n".join(lines)


def _declared_submit(project: dict[str, Any], settings: Any, base: str) -> bool:
    """Does the project file (or the run's settings) say that test data may be submitted into forms? That counts
    as the approval approve_side_effects would give."""
    try:
        for_file, _ = projectfile.split_settings(settings)
        stored = (project.get("settings") or {}).get("project_file") or {}
        if stored:
            for_file = projectfile._merge(stored, for_file)
        spec = projectfile.resolve(project.get("path") or "", for_file or None)
    except Exception:  # a broken file is reported by start_run, with its own message
        return False
    return spec is not None and spec.decided("submit_forms", base) is True


def _with_unattended(settings: Any, unattended: bool) -> Any:
    if not unattended:
        return settings
    merged = projectfile.coerce_settings(settings)
    return {**merged, "unattended": True}


def _as_list(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [line.strip() for line in value.replace(",", "\n").splitlines() if line.strip()]
    return [str(v) for v in value]


TICK_S = 5.0  # while waiting, how often progress is reported to a client that asked for it


async def _wait(core: LeanQA, run_id: str, seconds: float,
                on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> bool:
    """Hold until the run finishes, needs the agent or the user, or ``seconds`` pass. It sleeps on the run's change
    signal instead of polling, so a long wait costs nothing; ``on_progress`` gets a snapshot every few seconds.
    Returns True when ``seconds`` was more than one call may wait (LEANQA_AGENT_WAIT_MAX_S) and it was cut."""
    capped = float(seconds) > _wait_limit(core)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, min(float(seconds), float(_wait_limit(core))))
    while True:
        status = core.run(run_id)["status"]
        if status not in ACTIVE or _needs_input(core, run_id, status) or core.untold_user_actions(run_id):
            return False  # also when a person did something: the agent hears about it at once
        left = deadline - loop.time()
        if left <= 0:
            return capped
        await core.wait_for_change(run_id, min(left, TICK_S))
        if on_progress is not None:
            try:
                await on_progress(core.progress(run_id))
            except Exception:
                pass  # a client that cannot take progress notifications must not break the wait


def _needs_input(core: LeanQA, run_id: str, status: str) -> bool:
    """Is something actually waiting for an answer? Right after an answer the status still says "waiting" until
    the run picks the answer up; a wait that returned then would only make the agent call again."""
    if status == "waiting_agent":
        return bool(core.db.one("SELECT id FROM questions WHERE run_id = ? AND status = 'pending'", [run_id]))
    if status == "waiting_permission":
        return bool(core.db.one("SELECT id FROM permissions WHERE run_id = ? AND status = 'pending'", [run_id]))
    if status == "waiting_signin":
        return bool(core.signin_requests(run_id))
    if status == "paused":
        return not core.pause_was_told(run_id)  # tell the agent once, then hold quietly
    return False


def _reporter(ctx: Context | None) -> Callable[[dict[str, Any]], Awaitable[None]] | None:
    """MCP progress notifications for clients that sent a progress token (a no-op for the others)."""
    if ctx is None:
        return None

    async def report(progress: dict[str, Any]) -> None:
        message = f"{progress['percent']}%"
        if progress.get("scenario"):
            message += f" {progress['scenario']}"
        if progress.get("eta_s") is not None:
            message += f", about {protocol.duration(progress['eta_s'])} left"
        await ctx.report_progress(progress["percent"], 100, message)

    return report


# --- the handshake ----------------------------------------------------------------------------------------------
async def agent_connect(core: LeanQA, *, project_path: str = "", url: str = "", capabilities: Any = None,
                        context: str = "", agent_name: str = "", home: Path | None = None) -> str:
    """Find or register the project, record what the agent can do, and list what LeanQA still lacks."""
    if not project_path and not url:
        return failed("Give project_path (the source folder), url (where the app runs), or both.",
                      "missing_argument", "connect(project_path='<absolute folder>', url='http://localhost:3000').")
    if url and not url.startswith(("http://", "https://")):
        return failed("The url needs http:// or https:// (for example http://localhost:3000).", "invalid_argument",
                      "connect(url='http://localhost:3000') with the address where the app runs.")
    base = f"{urlsplit(url).scheme}://{urlsplit(url).netloc}" if url else ""
    try:
        project, bound = await core.bind_project(path=project_path, base_url=base)
    except ValueError as exc:
        return _folder_failure(str(exc), "connect(project_path='<absolute folder>')")
    caps = protocol.clean_capabilities(capabilities)
    profile = core.set_agent_profile(project["id"], capabilities=caps, name=agent_name or None,
                                     context=context.strip()[:4000] or None, protocol=protocol.PROTOCOL_VERSION)
    project = core.project(project["id"])
    analysis = project.get("analysis") or {}
    # the same routes a run reports as untested when it does not open them: pages, not API calls
    routes = [r for r in analysis.get("routes") or [] if isinstance(r, dict) and r.get("method", "GET") in
              ("PAGE", "GET", "ANY")]
    with_params = sum(bool(re.search(r"[:*{]", str(r.get("path") or ""))) for r in routes)
    stored = core.scenarios(project["id"])
    from_tests = sum(r["source"] == "project-test" for r in stored)
    generated = sum(r["source"] == "smart" for r in stored)
    own = len(stored) - from_tests - generated
    accounts = len(((analysis.get("data") or {}).get("accounts")) or [])
    lines = [
        f"Connected to LeanQA (protocol {protocol.PROTOCOL_VERSION}). Project {project['id']}: {project['name']}"
        + (f" ({project['path']})" if project.get("path") else ""),
        *([f"Note: {bound}."] if bound else []),
        f"App: {project['base_url'] or 'URL unknown'}"
        + (f" (start: `{project['start_command']}`)" if project["start_command"] else
           " (already running there, so LeanQA will not start or stop it; set_project_context(start_command=...) "
           "if it should)" if (project.get("settings") or {}).get("running_at_connect") else ""),
        f"LeanQA found by itself: {len(routes)} page routes in the code ({with_params} need parameters; API "
        f"routes not counted); {len(stored)} scenarios ({from_tests} imported from the project's own tests, "
        f"{generated} generated standard checks" + (f", {own} saved earlier" if own else "") + "); "
        f"{accounts} test accounts in the code"
        + (", stack " + ", ".join(analysis["frameworks"][:4]) if analysis.get("frameworks") else "") + ".",
        "You declared: " + (", ".join(caps) if caps else
                            "no capabilities (LeanQA will only ask plain questions; declare read_code, db_query, "
                            "run_command or seed to let it hand you more)."),
    ]
    missing = _gaps(project, profile)
    if missing:
        lines.append(f"Missing (fill once with set_project_context('{project['id']}', ...); it is remembered):")
        lines += [f"- {gap}" for gap in missing]
    if not core.router().text_enabled:
        core.db.set_knowledge(project["id"], "told:no_model", "1")
        lines.append("AI: no model is configured in LeanQA, so the few decisions it cannot make alone come to you. "
                     + NO_MODEL_TIP)
    lines.append(_project_file_line(project))
    wordpress = analysis.get("wordpress")
    if wordpress:
        from ..analyzer.wordpress_live import rest_routes

        pages = [r["path"] for r in analysis.get("routes") or [] if r.get("framework") == "WordPress admin"]
        rest, rest_source = await asyncio.to_thread(rest_routes, project["base_url"] or "", analysis)
        lines.append(f"WordPress {wordpress['kind']} “{wordpress.get('name', '')}”: {len(pages)} admin screens "
                     f"in the code (add_menu_page / add_submenu_page; a run adds the ones its admin menu shows), "
                     f"{len(rest)} REST routes from {rest_source}, checked by the api_access audit (an access "
                     "matrix per role). LeanQA does not start WordPress: run a site with it active (`npx "
                     "@wordpress/env start` -> http://localhost:8888, or Docker) and give its URL. "
                     "get_project_file_format(project_path) suggests a leanqa.yml with signin.preset: wordpress, the "
                     "admin screens, scope.scripts and audits.api_access.")
    lines.append(cli_line(project["id"]))
    from .. import agents
    from ..doctor import not_registered_line

    # the CLI agent's user file, read where `home` says (default: this machine's); the project's own folder or none
    hint = not_registered_line(core.settings.host, core.settings.port, Path(project["path"] or home or Path.home()),
                               home)
    if hint:
        lines.append(hint)
        from .. import serverlock

        serverlock.log(core.settings.home, f"connect: LeanQA is not registered with "
                       f"{agents.BY_ID[agents.CLI_AGENT_ID].label} (no entry in its user file): gave the command "
                       f"to paste for project {project['id']}")
    target = project["base_url"] or "URL"
    lines.append(f"NEXT: test_website(url='{target}', goal='everything') or run_project('{project['id']}'); "
                 "for one part: test_website(url, paths=[...], checks=[...]).")
    return "\n".join(lines)


def _file_overlay(project: dict[str, Any], blocks: dict[str, Any]) -> dict[str, Any]:
    """The project's stored leanqa.yml blocks with ``blocks`` merged in (null removes a block), checked as a project
    file: no secrets, valid keys and values (ProjectFileError, a ValueError, says what is wrong)."""
    overlay = dict((project.get("settings") or {}).get("project_file") or {})
    for key, value in blocks.items():
        if value is None:
            overlay.pop(key, None)
        else:
            overlay = projectfile._merge(overlay, {key: value})
    projectfile.parse(overlay, "settings: ")
    return overlay


def _project_file_line(project: dict[str, Any]) -> str:
    """Which leanqa.yml every run of this project reads, and the parts of it that change a verdict."""
    if not project.get("path"):
        return ("Project file: none (this project has no folder, so no leanqa.yml is read; give project_path to "
                "connect, or pass its keys as settings)")
    try:
        spec = projectfile.resolve(project["path"], (project.get("settings") or {}).get("project_file") or None)
    except projectfile.ProjectFileError as exc:
        return f"Project file: invalid, so runs will stop: {exc}"
    if spec is None:
        return f"Project file: none in {project['path']} (runs use only the settings they are given)"
    public = spec.audits.api_access_spec().public
    parts = [f"forms.submit: {spec.forms.submit if spec.forms.submit is not None else 'not set'}",
             f"sign-in roles: {', '.join(spec.signin.roles) or 'none'}",
             f"scope.scripts: {len(spec.scope.scripts)}", f"audits.api_access.public: {len(public)} routes"]
    log.info("connect: project file %s (%s)", spec.source, "; ".join(parts))
    return f"Project file: {spec.source}, read at the start of every run ({'; '.join(parts)})"


def cli_line(project_id: str) -> str:
    """How to call LeanQA from a script, with the command that is installed here (or how to install it)."""
    import shutil
    import sys

    found = shutil.which("leanqa")
    if found:
        command = "leanqa"
    else:
        local = Path(sys.executable).with_name("leanqa")
        command = str(local) if local.exists() else ""
    if command:
        return (f"CLI: `{command} run --project {project_id} --fail-on high` (exit 1 on new issues; --secret "
                "NAME=value or --env-file for passwords)."
                + ("" if found else " It is not on PATH: `uv tool install leanqa` or `pipx install leanqa` "
                   "puts it there."))
    return "CLI: not installed on PATH; `uv tool install leanqa` or `pipx install leanqa` puts `leanqa` there."


def _gaps(project: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    """What LeanQA could not work out from the files, found without any AI."""
    analysis = project.get("analysis") or {}
    settings = project.get("settings") or {}
    gaps = []
    if not project["base_url"]:
        gaps.append("base_url: where the app runs (LeanQA could not tell from the files).")
    elif project["path"] and settings.get("base_url_source", "auto") == "auto" and \
            (analysis.get("runtime") or {}).get("confidence") in ("low", "none"):
        gaps.append(f"base_url / start_command: LeanQA guessed {project['base_url']} but is not sure. Confirm or "
                    "correct them.")
    routes = " ".join(str(r.get("path", "")) for r in analysis.get("routes") or [])
    signin_routes = bool(re.search(r"log-?in|sign-?in|auth", routes, re.I))
    has_account = bool(((analysis.get("data") or {}).get("accounts")) or (settings.get("signin") or {}).get("identifier"))
    if signin_routes and not has_account:
        gaps.append("account_identifier + account_password: the app has a sign-in page and no test account was found "
                    "in its code. Give one that exists in the development database.")
    if not profile.get("context"):
        gaps.append("notes: 3-5 lines on what the app is for and its main user journeys (optional, helps choose "
                    "what to test).")
    return gaps


def safe_start_command(command: str) -> str:
    """The command with its white space made single spaces when it is an ordinary way to start a dev server
    (the allow-list the AI answer goes through, analyzer/ai_resolve.py: SAFE_COMMAND and no shell operators), else
    an empty string. A newline would otherwise chain a second command past the allow-list's character class."""
    command = re.sub(r"\s+", " ", str(command or "").strip())
    if command and SAFE_COMMAND.match(command) and not re.search(r"[;|&`$<>]", command.replace(" && ", " ")):
        return command
    return ""


def set_context(core: LeanQA, project_id: str, *, base_url: str = "", start_command: str = "",
                account_identifier: str = "", account_password: str = "", notes: str = "",
                capabilities: Any = None, user_confirmed: bool = False) -> str:
    try:
        project = core.project(project_id)
    except NotFound as exc:
        return _no_such(exc)
    values: dict[str, Any] = {}
    saved = []
    refused = ""
    if base_url:
        if not base_url.startswith(("http://", "https://")):
            return failed("base_url needs http:// or https://.", "invalid_argument",
                          f"set_project_context(project_id='{project_id}', base_url='http://localhost:3000').")
        values["base_url"] = base_url
        saved.append("base_url")
    if start_command:
        # LeanQA runs this string in a shell, so only an ordinary dev-server command is taken on an agent's word.
        safe = safe_start_command(start_command)
        if safe:
            log.info("project %s: start_command saved, it matches the allow-list of start commands", project_id)
            values["start_command"] = safe
            saved.append("start_command")
        elif user_confirmed:
            log.info("project %s: start_command outside the allow-list saved, the user confirmed it", project_id)
            values["start_command"] = start_command.strip()
            saved.append("start_command")
        else:
            log.warning("project %s: start_command not saved, it is outside the allow-list of start commands "
                        "(or has shell operators) and the user has not confirmed it", project_id)
            refused = (f"start_command was not saved: `{start_command.strip()[:120]}` is not an ordinary dev-server "
                       "command (LeanQA runs it in a shell, and this one is outside the allowed forms or has shell "
                       "operators). Ask the user; if they agree, call again with user_confirmed=true.")
    if values:
        project = core.update_project(project_id, values)
    if account_identifier or account_password:
        settings = dict(project.get("settings") or {})
        signin = dict(settings.get("signin") or {})
        signin.update({k: v for k, v in (("identifier", account_identifier), ("password", account_password)) if v})
        settings["signin"] = signin
        core.update_project(project_id, {"settings": settings})
        saved.append("test account")
    profile: dict[str, Any] = {}
    if notes:
        profile["context"] = notes.strip()[:4000]
        saved.append("notes")
    if capabilities is not None:
        profile["capabilities"] = protocol.clean_capabilities(capabilities)
        saved.append("capabilities: " + (", ".join(profile["capabilities"]) or "none"))
    if profile:
        core.set_agent_profile(project_id, **profile)
    if not saved:
        if refused:
            return failed(refused, "needs_user_consent", "ask the user; if they agree, call "
                          f"set_project_context(project_id='{project_id}', start_command=..., user_confirmed=true).")
        return failed("Nothing to save: give base_url, start_command, account_identifier/account_password, notes or "
                      "capabilities.", "missing_argument",
                      f"set_project_context(project_id='{project_id}', base_url='http://localhost:3000').")
    remaining = _gaps(core.project(project_id), core.agent_profile(project_id))
    return (f"Saved {', '.join(saved)}." + (" Still missing: " + " ".join(remaining) if remaining else " Nothing missing.")
            + (f" {refused}" if refused else ""))


def _still_unanswered(core: LeanQA, request_id: str, call: str) -> list[str]:
    """From the second report of the same open request: say no answer was recorded (an answer whose arguments the
    tool refused never reached the run, and the agent may think it did)."""
    shown = core.request_shown(request_id)
    if shown < 2:
        return []
    from .. import serverlock

    serverlock.log(core.settings.home, f"request #{request_id} still unanswered after {shown} reports")
    return [f"#{request_id} is still unanswered after {shown} reports: your last answer was not recorded (no "
            f"answer reached the run). Call {call}."]


def signin_line(request: dict[str, Any]) -> str:
    """A SIGNIN request as the agent reads it: what the screen asks for, and why it is asked (a refused account)."""
    wanted = ", ".join(f["label"] for f in request["fields"])
    note = str(request.get("note") or "").strip()
    return (f"SIGNIN #{request['id']} {request['url']} asks for: {wanted}" + (f" ({note})" if note else "")
            + ". Answer with answer_signin (or answer_request with JSON {identifier, password, code}) if you know a "
              "working account; else ask the user. skip=true continues without signing in.")


SIGNIN_JSON_KEYS = {"identifier": "identifier", "email": "identifier", "username": "identifier", "password": "password",
                    "code": "otp", "otp": "otp", "extra": "extra"}


def _answer_signin_request(core: LeanQA, request_id: str, answer: str, decline: bool) -> str:
    """answer_request on a SIGNIN id: the same as answer_signin, the answer being JSON (or the identifier alone)."""
    from ..ai.router import parse_json

    values: dict[str, str] | None = None
    if not decline:
        parsed = parse_json(answer)
        if not isinstance(parsed, dict):
            return failed(f"#{request_id} is a SIGNIN request: answer with JSON like {{\"identifier\": \"...\", "
                          "\"password\": \"...\"}, or decline=true to continue without signing in.",
                          "invalid_argument", f"answer_signin(request_id='{request_id}', identifier=..., "
                          "password=...) takes the same details, or answer_request(request_id='"
                          f"{request_id}', decline=true) continues without signing in.")
        values = {SIGNIN_JSON_KEYS[k]: str(v) for k, v in parsed.items() if k in SIGNIN_JSON_KEYS and v}
    try:
        result = core.answer_credentials(request_id, values)
    except NotFound as exc:
        return _no_such(exc, text=f"#{request_id}: {exc}")
    return f"#{request_id} recorded. NEXT: wait_run('{result['run_id']}', wait_seconds=60)."


def _answer(core: LeanQA, request_id: str, answer: str, decline: bool) -> str:
    request_id = request_id.strip().lstrip("#")
    if any(r["id"] == request_id for r in core.signin_requests()):
        return _answer_signin_request(core, request_id, answer, decline)
    try:
        row = core.answer_question(request_id, answer, decline=decline)
    except NotFound as exc:
        return _no_such(exc, text=f"#{request_id}: {exc}")
    except ValueError as exc:
        if "is empty" in str(exc):
            return failed(f"#{request_id}: {exc}", "missing_argument",
                          f"answer_request(request_id='{request_id}', answer=...), or "
                          f"answer_request(request_id='{request_id}', decline=true) when you cannot.")
        return failed(f"#{request_id}: {exc}", "wrong_state", "wait_run(run_id='<run_id>') shows what the run "
                      "waits for now; answer a request that is still open.")
    run = core.run(row["run_id"])
    waiting = core.db.one("SELECT COUNT(*) AS n FROM questions WHERE run_id = ? AND status = 'pending'",
                          [row["run_id"]]) or {}
    done = "declined" if decline else "recorded"
    if waiting.get("n"):
        return f"#{request_id} {done}. {waiting['n']} more request(s) waiting: answer them too."
    eta = core.progress(row["run_id"], run)["eta_s"]
    return (f"#{request_id} {done}. Run {row['run_id']} continues. "
            f"NEXT: wait_run('{row['run_id']}', wait_seconds={protocol.suggest_wait(eta, _wait_limit(core))}).")


async def inspect_one(core: LeanQA, *, url: str, parts: Any = None, wait_seconds: int = 45, signin: str = "",
                      secrets: dict[str, str] | None = None, panel_url: str = "") -> str:
    """One read-only look at a page (the inspect_page tool): a run of two steps, open and inspect, with the request
    log and the console kept in full and no audit. The reply is what was found, or the run report when the page
    could not be inspected or the run is still going."""
    path = urlsplit(url).path or "/"
    query = urlsplit(url).query
    scenario = {"name": f"Inspect {path}"[:80], "steps": [
        {"goto": path + (f"?{query}" if query else "")},
        {"inspect": {"name": "inspect", "parts": [str(p) for p in parts or []]}}]}
    report = await delegate_test(
        core, url=url, scenarios=[scenario], checks=[], wait_seconds=wait_seconds, signin=signin, secrets=secrets,
        panel_url=panel_url, settings={"capture_network": "full", "capture_console": "all", "auto_audit": False})
    found = re.search(r"^Run (\w+):", report, re.M)
    if not found or any(line.startswith("CODE:") for line in report.splitlines()):
        return report
    run_id = found.group(1)
    if core.run(run_id)["status"] in ACTIVE:
        return report + f"\nTHEN: get_artifact(run_id='{run_id}') lists what the inspection saved."
    seen = inspecting.inspection_text(core, run_id)
    if not seen:
        log.info("inspect_page: run %s saved no inspection; the run report is returned", run_id)
        return report
    log.info("inspect_page: run %s inspected %s", run_id, path)
    issues = len(core.run_detail(run_id)["issues"])
    # An inspection is a look, not a verdict: the run's pass or fail is not the headline, what it met is one line.
    met = (f" While opening it the run met {issues} issue(s): list_issues(run_id='{run_id}')." if issues else "")
    return f"Run {run_id}: page inspected.{met}\n{seen}"


def build_mcp(core: LeanQA, panel_url: str = "http://127.0.0.1:7878") -> MCPServer:
    mcp = MCPServer(
        name="leanqa", title="LeanQA", version=__version__, instructions=INSTRUCTIONS,
        description="Real-browser web testing with minimal AI spend.",
    )

    @mcp.tool(
        title="Test a Website",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
    )
    async def test_website(url: str, goal: str = "", scenarios: ScenariosArg = None, project_path: str = "",
                           wait_seconds: int = 45, approve_side_effects: bool = False, settings: SettingsArg = None,
                           unattended: bool = False, paths: list[str] | None = None, checks: list[str] | None = None,
                           selector: str = "", follow_links: bool = False,
                           secrets: dict[str, str] | None = None, changed_files: list[str] | None = None,
                           only_changed: bool = False, include_json: bool = False,
                           save_scenarios: bool = False, signin: SigninArg = "",
                           skip_checks: list[str] | None = None) -> str:
        """Test a running web app in a real browser and get a short defect report.

        To test only part of the project (exactly that, nothing else is opened):
        paths: pages to test, e.g. ["/checkout", "/cart"]; "/admin" also covers what is under it.
        checks: which kinds of test (get_capabilities lists them), e.g. ["a11y", "forms"]. Default: all.
                ["scenarios"] (or "none", or []): run only the scenarios given, no audits.
        selector: one component on those pages (CSS selector): accessibility, clicks and forms stay inside it.
        follow_links: also test the pages those pages link to, inside the same paths.
        skip_checks: checks to leave out, same names as checks, e.g. ["forms", "clicks"]; removed after the
                checks, the defaults and the goal's additions are worked out. Without paths or checks it removes
                the matching packs from the plan. A name LeanQA does not know is reported, not ignored.
        The report then says, per page and check, what ran and what did not and why (get_coverage).

        url: where the app runs, e.g. http://localhost:3000 (a deeper path is the page the run opens first,
              also after sign-in was skipped or declined; a run that never opened it ends incomplete).
        goal: plain language, e.g. "everything", "forms and validation", "accessibility on mobile",
              "broken links". Empty = full check. Recognised goals cost no AI at all. What the goal rules out
              is honoured: "skip sign-in", "public pages only" mean signin="skip"; "do not submit or fuzz
              forms", "read-only" plan no forms check.
        signin: "skip" = never sign in and never ask for an account (pages behind sign-in are reported as not
              tested); "ask" = ask when a page needs one, whatever the goal says; empty = as the goal says.
        scenarios: optional user journeys to run, as YAML text or a list of objects in the LeanQA
              format (call get_scenario_format once). Write them yourself for exact, free tests.
        project_path: optional absolute path of the source folder; lets LeanQA use the project's
              routes and existing tests, and start the app if it is not running.
        wait_seconds: how long to wait for the result (max LEANQA_AGENT_WAIT_MAX_S, default 300). If the
              run is still going you get a run_id to wait on with wait_run.
        approve_side_effects: true if the user agreed that LeanQA may submit test data into forms
              and start the app. Otherwise the run pauses and asks (or follows leanqa.yml); and no forms
              check is planned unless you name it (checks=[..., "forms"] or "forms" in the goal).
        settings: optional, for this run: leanqa.yml keys (get_project_file_format), which win over the file,
              and project settings such as {"headless": true} (get_capabilities lists them).
        unattended: never wait for a person; anything not declared gets the safe answer.
        secrets: optional {NAME: value} for this run only (passwords, codes): what signin.roles' *_env keys and
              ${NAME} in scenarios name. Held in memory, redacted from every report, never stored.
        changed_files: files your change touched (`git diff --name-only`; needs project_path): their pages are
              tested first, and new issues are split into those on those pages and the rest (shared layout).
              only_changed=true tests only those pages.
        include_json: also return the result as one JSON line (same as get_run_summary).
        save_scenarios: also keep the scenarios given in the project (one of the same name is replaced), so
              run_project and later runs include them. Default: they run once and are not saved.
        """
        return await delegate_test(core, url=url, goal=goal, scenarios=scenarios, project_path=project_path,
                                   wait_seconds=wait_seconds, approve_side_effects=approve_side_effects,
                                   panel_url=panel_url, settings=settings, unattended=unattended, paths=paths,
                                   checks=checks, selector=selector, follow_links=follow_links, secrets=secrets,
                                   changed_files=changed_files, only_changed=only_changed,
                                   include_json=include_json, save_scenarios=save_scenarios, signin=signin,
                                   skip_checks=skip_checks)

    @mcp.tool(
        title="Connect a Project",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def connect(project_path: str = "", url: str = "", capabilities: list[str] | None = None,
                      context: str = "", agent_name: str = "") -> str:
        """Start here when the user says "connect to LeanQA". Registers the project (or finds it again) and tells
        LeanQA what you can do for it, so it only hands you what it cannot do itself.

        project_path: absolute path of the source folder (lets LeanQA read routes, seeders, existing tests).
        url: where the app runs, e.g. http://localhost:3000.
        capabilities: any of read_code, db_query (read-only queries on the dev database), run_command, seed,
        view_images.
        context: 3-5 lines on what the app is for and its main user journeys.
        """
        return await agent_connect(core, project_path=project_path, url=url, capabilities=capabilities,
                                   context=context, agent_name=agent_name)

    @mcp.tool(
        title="Set Project Context",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def set_project_context(project_id: str, base_url: str = "", start_command: str = "",
                            account_identifier: str = "", account_password: str = "", notes: str = "",
                            capabilities: list[str] | None = None, user_confirmed: bool = False) -> str:
        """Give LeanQA what connect listed as missing: where the app runs, how to start it, a test account that
        exists in the development database, notes on the app, or changed capabilities. Remembered for every run:
        the account's password is stored with the project, so give a test account only.
        A start_command that is not an ordinary dev-server command is saved only with user_confirmed=true: ask
        the user first."""
        return set_context(core, project_id, base_url=base_url, start_command=start_command,
                           account_identifier=account_identifier, account_password=account_password, notes=notes,
                           capabilities=capabilities, user_confirmed=user_confirmed)

    @mcp.tool(
        title="Wait for a Run",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def wait_run(run_id: str, wait_seconds: int = 60, ctx: Context | None = None) -> str:
        """Wait for a run without spending tokens: returns when it finishes, needs you or the user, or wait_seconds
        pass (the report's NEXT line suggests how long). One call waits at most LEANQA_AGENT_WAIT_MAX_S seconds
        (default 300): a larger value is cut to that, and the answer says so; call again to keep waiting. Sends
        progress notifications meanwhile when your client asks for them."""
        try:
            core.run(run_id)
        except NotFound as exc:
            return _no_such(exc, run_id)
        capped = await _wait(core, run_id, wait_seconds, _reporter(ctx))
        return _capped_note(core, run_id, capped) + run_report(core, run_id, panel_url)

    @mcp.tool(
        title="Get Run Report",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def get_run(run_id: str, wait_seconds: int = 0, ctx: Context | None = None) -> str:
        """Status and compact report of a run. wait_seconds > 0 waits like wait_run."""
        try:
            core.run(run_id)
        except NotFound as exc:
            return _no_such(exc, run_id)
        capped = await _wait(core, run_id, wait_seconds, _reporter(ctx))
        return _capped_note(core, run_id, capped) + run_report(core, run_id, panel_url)

    @mcp.tool(
        title="List Run Issues",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def list_issues(run_id: str, severity: Severity = "", kind: str = "", limit: int = 40, new_only: bool = False,
                    group: bool = True, min_severity: Severity = "", third_party: bool = False,
                    origin: Origin = "own", format: IssueFormat = "text") -> str:  # noqa: A002
        """Issues of a run, worst first. By default one line per rule, with the pages it was found on (group=false:
        one line per page). Filter by severity (exactly: critical|high|medium|low|info), min_severity (that or
        worse; default: the project's report.min_severity, else everything), kind (console|network|a11y|layout|
        image|link|form|security|seo|perf|i18n|visual|assertion|locator|coverage|load), or new_only=true for those
        not in the baseline. origin: own (default: the project under test), third_party (other plugins, the theme,
        trackers: outside scope.scripts / scope.selectors), site (headers, cookies, SEO, speed of the whole site,
        when a scope is declared) or all. third_party=true is origin='third_party'. format='json': the run's issues
        as JSON (id, severity, rule, url, selector, role, evidence), the same as GET /api/runs/{run_id}/issues."""
        if format == "json":
            try:
                data = core.run_issues(run_id, min_severity=min_severity or severity,
                                       origin="" if origin == "all" else ("third_party" if third_party else origin))
            except NotFound as exc:
                return _no_such(exc, run_id)
            except ValueError as exc:
                return failed(str(exc), "invalid_argument",
                              f"list_issues(run_id='{run_id}', format='json', min_severity='high') with a listed severity.")
            text = json.dumps(data, ensure_ascii=False)
            cut = 0
            while len(text) > 200000 and data["issues"]:  # whole issues are left out, never half of one
                data["issues"].pop()  # the list is worst first: the least severe go
                cut += 1
                data["truncated"] = cut
                text = json.dumps(data, ensure_ascii=False)
            return text
        try:
            issues = core.compare(run_id)["new"] if new_only else core.run_detail(run_id)["issues"]
            if not min_severity and not severity:
                spec = ((core.run(run_id).get("options") or {}).get("spec") or {})
                min_severity = (spec.get("report") or {}).get("min_severity") or ""
        except NotFound as exc:
            return _no_such(exc, run_id)
        wanted = "third_party" if third_party else (origin if origin in ("own", "third_party", "site", "all") else "own")
        outside = [i for i in issues if issue_origin(i) != "own"]
        issues = issues if wanted == "all" else [i for i in issues if issue_origin(i) == wanted]
        if severity:
            issues = [i for i in issues if i["severity"] == severity]
        below = 0
        if min_severity in SEVERITY_ORDER:
            kept = [i for i in issues if SEVERITY_ORDER.get(i["severity"], 9) <= SEVERITY_ORDER[min_severity]]
            below, issues = len(issues) - len(kept), kept
        if kind:
            issues = [i for i in issues if i["kind"] == kind]
        if not issues:
            return "No matching issues." + (f" ({below} below {min_severity} not shown)" if below else "") + (
                f" ({len(outside)} not the project's not shown; origin='third_party' or 'site')"
                if outside and wanted == "own" else "")
        issues = sorted(issues, key=lambda i: SEVERITY_ORDER.get(i["severity"], 9))
        cap = max(1, min(limit, 200))
        if group:
            lines = _group_lines(issues, cap)
            total = len({i.get("rule") or i["fingerprint"] for i in issues})
        else:
            lines = [_issue_line(i) for i in issues[:cap]]
            total = len(issues)
        if total > len(lines):
            lines.append(f"... {total - len(lines)} more")
        if group and total < len(issues):  # on the last line: the list's own lines stay one per rule
            lines[-1] += (f" [{total} group{'s' if total != 1 else ''} covering {len(issues)} findings; "
                          "group=false lists each]")
        if below:
            lines.append(f"({below} below {min_severity} not shown; min_severity='info' shows them)")
        if outside and wanted == "own":
            third_n = sum(issue_origin(i) == "third_party" for i in outside)
            lines.append(f"({third_n} third-party and {len(outside) - third_n} site issues not shown; "
                         "origin='third_party' or origin='site' lists them)")
        return "\n".join(lines)

    @mcp.tool(
        title="Get Issue Detail",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_issue(issue_id: str = "", id: str = "", run_id: str = "") -> str:  # noqa: A002 (id: agents use it)
        """Full detail of one issue (issue_id, e.g. "#7e532486a882" as the run report shows it): explanation, where
        it is, affected elements and the screenshot. The same problem keeps its id from run to run: run_id picks
        that run's occurrence (default: the newest), and the other runs it was seen in are listed."""
        issue = core.issue(issue_id or id, run_id)
        if issue is None:
            if run_id and (issue_id or id):
                return failed(f"Issue not found in run {run_id}.", "not_found",
                              f"list_issues(run_id='{run_id}') shows the issue ids of that run.")
            if issue_id or id:
                return failed("Issue not found.", "not_found", "list_issues(run_id='<run_id>') shows the issue ids "
                              "of a run (the run id is on the first line of its report).")
            return failed("Give issue_id, as the run report shows it (#...).", "missing_argument",
                          "get_issue(issue_id='#...') with an id from the run report or list_issues.")
        return issue_text(core, issue, panel_url)

    @mcp.tool(
        title="Answer a Request",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def answer_request(request_id: str, answer: str = "", decline: bool = False) -> str:
        """Answer a REQUEST #id a paused run sent you, in the format the request names. decline=true when you
        cannot (the run continues with what LeanQA can do alone). Never invent data. A SIGNIN #id is answered here
        too, with JSON {"identifier": "...", "password": "...", "code": "..."} (the same as answer_signin)."""
        return _answer(core, request_id, answer, decline)

    @mcp.tool(
        title="Answer Several Requests",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def answer_requests(answers: list[dict[str, Any]]) -> str:
        """Answer several requests in one call: [{"request_id": "...", "answer": "..."} or
        {"request_id": "...", "decline": true}, ...]."""
        replies = [_answer(core, str(item.get("request_id") or item.get("id") or ""), str(item.get("answer") or ""),
                           bool(item.get("decline"))) for item in answers or [] if isinstance(item, dict)]
        if not replies:
            return failed("Give at least one answer.", "missing_argument",
                          "answer_requests(answers=[{\"request_id\": \"<id>\", \"answer\": \"...\"}]) "
                          "with an id from a REQUEST #id line.")
        # One failure closing for the whole call: the first one's CODE and NEXT, the other replies stay as they are.
        closings = [re.search(r"\nCODE: (\w+)(?:\nNEXT: (.*))?\Z", reply, re.S) for reply in replies]
        first = next((m for m in closings if m), None)
        text = "\n".join(reply[:m.start()] if m else reply for reply, m in zip(replies, closings, strict=True))
        return failed(text, first.group(1), first.group(2) or "") if first else text

    @mcp.tool(
        title="Answer a Question",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def answer_question(question_id: str, answer: str) -> str:
        """Older name of answer_request (kept for agents configured before protocol 1)."""
        return _answer(core, question_id, answer, False)

    @mcp.tool(
        title="Answer a Permission",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def answer_permission(permission_id: str = "", allow: bool | None = None, remember: bool = False,
                                request_id: str = "") -> str:
        """Relay the user's decision on a PERMISSION #id request (submitting forms, starting the app):
        answer_permission(permission_id='<id>', allow=true|false). request_id is accepted for the id too.
        Ask the user first; do not decide for them."""
        given = (permission_id or request_id or "").strip()
        if not given or allow is None:
            return failed("Nothing recorded: answer_permission needs permission_id (the id after PERMISSION #) and "
                          "allow: answer_permission(permission_id='<id>', allow=true|false).", "missing_argument",
                          "ask the user, then call answer_permission(permission_id='<id>', allow=...) with their "
                          "decision; the id is after PERMISSION # in the run's report.")
        try:
            row = core.answer_permission(given.lstrip("#"), allow, remember)
        except NotFound as exc:
            return _no_such(exc, text=f"Nothing recorded for PERMISSION #{given.lstrip('#')}: {exc}.")
        return f"Recorded. NEXT: wait_run('{row['run_id']}', wait_seconds=60)."

    @mcp.tool(
        title="Answer a Sign-in",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def answer_signin(request_id: str, identifier: str = "", password: str = "", code: str = "",
                      extra: str | dict[str, str] = "", skip: bool = False, remember: bool = False) -> str:
        """Give the sign-in details a SIGNIN #id request asks for, all in one call: identifier (username, email or
        phone), password, code (verification code) and extra (another code the screen names, such as an
        invitation code: the value as text, or {"<field label>": "<value>"}). Send every detail you have, even one
        the request did not list: details the user gave you, or a test account you know works (seeders, the
        development database). skip=true continues the run without signing in. A test_account REQUEST id works here
        too, and answer_request takes a SIGNIN id (JSON): the two are interchangeable. In a run you started, an
        account that lets LeanQA in is kept for the project, so the next run does not ask. Better still: declare
        accounts in leanqa.yml (signin.roles, values in environment variables)."""
        if isinstance(extra, dict):
            extra = next((str(v) for v in extra.values() if str(v or "").strip()), "")
        request_id = request_id.strip().lstrip("#")
        question = core.db.get("questions", request_id)
        if question is not None and question.get("kind") == "test_account":  # the REQUEST for the same login
            account = {k: v for k, v in (("identifier", identifier), ("password", password)) if v}
            return _answer(core, request_id, json.dumps(account), skip)
        values = None if skip else {"identifier": identifier, "password": password, "otp": code, "extra": extra}
        try:
            result = core.answer_credentials(request_id, values, remember)
        except NotFound as exc:
            return _no_such(exc)
        return f"Recorded. NEXT: wait_run('{result['run_id']}', wait_seconds=60)."

    @mcp.tool(
        title="Cancel a Run",
        annotations=ToolAnnotations(destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    async def cancel_run(run_id: str) -> str:
        """Stop a run (only when the user asks). The app LeanQA started is stopped and its teardown runs."""
        try:
            core.run(run_id)
        except NotFound as exc:
            return _no_such(exc, run_id)
        core.cancel_run(run_id, by="agent")
        return "Cancel requested."

    @mcp.tool(
        title="Pause a Run",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def pause_run(run_id: str) -> str:
        """Hold a run where it is, only when the user asks. The user resumes it from the page or the panel."""
        try:
            core.pause_run(run_id, by="agent", reason="the coding agent paused it")
        except NotFound as exc:
            return _no_such(exc, run_id)
        return f"Paused. NEXT: resume_run('{run_id}') when the user says so."

    @mcp.tool(
        title="Resume a Run",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def resume_run(run_id: str, secrets: dict[str, str] | None = None) -> str:
        """Continue a paused run (only when the user asks), or finish an interrupted one: STATE interrupted means
        LeanQA stopped during the run (a restart, a browser that would not start); resume_run runs only the
        scenarios that had not finished, in the same run, and keeps the rest. Pass the same ``secrets`` as the
        first call: they are never stored."""
        try:
            resumed = core.resume_run(run_id, by="agent", secrets=secrets)
        except NotFound as exc:
            return _no_such(exc, run_id)
        except ValueError as exc:
            return failed(str(exc), "wrong_state", f"get_run(run_id='{run_id}') shows the run's result; "
                          "start_load_test(project_id='<project_id>') starts the test again.")
        if not resumed:
            return failed("Nothing to resume: the run is neither paused nor interrupted with scenarios left.",
                          "wrong_state", f"get_run(run_id='{run_id}') shows the state the run is in.")
        return f"Resumed. NEXT: wait_run('{run_id}', wait_seconds=60)."

    @mcp.tool(
        title="Get Scenario Format",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_scenario_format() -> str:
        """The YAML format for user-journey scenarios accepted by test_website and add_scenario."""
        return DSL_REFERENCE

    @mcp.tool(
        title="Get Project File Format",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    )
    async def get_project_file_format(project_path: str = "", base_url: str = "") -> str:
        """The format of leanqa.yml, the file a project keeps in its root so runs never stop to ask: how to start
        the app on a throwaway database, test accounts per role, forms, outside hosts, minimum severity, scope,
        the REST access audit. With project_path: also a file suggested for that project (from its code), and
        problems in its current file. base_url (default: the project's, when it is known): a running WordPress
        site whose live REST index completes what the code shows."""
        text = projectfile.REFERENCE
        if project_path:
            from ..analyzer.recipes import suggest_file

            try:
                current = projectfile.resolve(project_path)
                text += f"\nCurrent file: {current.source if current else 'none'}" + (" (valid)" if current else "")
            except projectfile.ProjectFileError as exc:
                text += f"\nCurrent file has a problem: {exc}"
            try:
                if not base_url:
                    known = next((p for p in core.projects() if p.get("path") and
                                  Path(p["path"]).resolve() == Path(project_path).expanduser().resolve()), None)
                    base_url = (known or {}).get("base_url") or ""
                text += "\n\nSuggested for this project (check it, then save it as leanqa.yml):\n" + \
                    await asyncio.to_thread(suggest_file, project_path, base_url)
            except (OSError, ValueError) as exc:
                text += f"\nNo suggestion: {exc}"
        return text

    @mcp.tool(
        title="Answer Run Setup",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    async def answer_run_setup(run_id: str, start_app: bool | None = None, submit_forms: bool | None = None,
                               signin: SigninSetup = "") -> str:
        """Answer a run's SETUP request: everything it may need decided, at once, before the browser starts. Ask
        the user first. signin: skip | ask. A question left out gets the safe answer (no / skip)."""
        try:
            core.answer_run_setup(run_id, start_app=start_app, submit_forms=submit_forms, signin=signin or None)
        except NotFound as exc:
            return _no_such(exc, run_id)
        except ValueError as exc:
            return failed(str(exc), "invalid_argument", f"answer_run_setup(run_id='{run_id}', signin='skip') "
                          "with skip or ask.")
        return f"Recorded. NEXT: wait_run('{run_id}', wait_seconds=60)."

    @mcp.tool(
        title="Accept Baseline Issues",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    def accept_baseline(run_id: str, issue_ids: list[str] | None = None) -> str:
        """Accept a run's issues (all, or the given ids) as known: later reports count them as still open, not
        new, so only what a change breaks shows up. Use it once the user agrees these can wait."""
        try:
            count = core.accept_baseline(run_id, issue_ids)
        except NotFound as exc:
            return _no_such(exc, run_id)
        if issue_ids and not count:  # ids were named and none of them is an issue of this run
            return failed(f"Accepted {count} issue(s) into the project's baseline.", "not_found",
                          f"list_issues(run_id='{run_id}') shows the issue ids of that run.")
        return f"Accepted {count} issue(s) into the project's baseline."

    @mcp.tool(
        title="List Untested Routes",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def list_untested(run_id: str, reason: str = "") -> str:
        """Routes a run did not test, each with the reason: needs_signin, needs another role, needs_params,
        not_reached (nothing links to it), page_limit, excluded, error. Filter by reason."""
        try:
            untested = (core.run(run_id).get("summary") or {}).get("untested") or {}
        except NotFound as exc:
            return _no_such(exc, run_id)
        items = untested.get("items") or []
        kept = len(items)
        items = [i for i in items if not reason or i["reason"].startswith(reason)]
        if not items:
            return "Every route the run knew of was tested." if not reason else "None with that reason."
        hints = {"needs_signin": "declare a role in leanqa.yml (signin.roles)",
                 "needs_params": "give example values (routes.params / routes.values / routes.params_file)",
                 "not_reached": "add it to routes.include", "page_limit": "add it to routes.include"}
        lines = [f"{i['path']}: {i['reason']}" + (f" (as {i['role']})" if i.get("role") else "") for i in items[:80]]
        used = {i["reason"].split(" ")[0].split(":")[0] for i in items}
        lines += [f"To cover {k}: {v}." for k, v in hints.items() if k in used]
        if int(untested.get("total") or 0) > kept:
            lines.append(f"The run kept the first {kept} of {untested['total']} untested routes.")
        return "\n".join(lines)

    @mcp.tool(
        title="Analyze a Project",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    async def analyze_project(path: str) -> str:
        """Read a project folder (any language) without running it: stack, how to start it, routes,
        existing tests. Also registers it in LeanQA so its tests appear in the panel."""
        try:
            known = core.find_project_by_path(path) if path else None
            project = await core.reanalyze(known["id"]) if known else await core.create_project(path=path)
        except ValueError as exc:
            return _folder_failure(str(exc), "analyze_project(path='<absolute folder>')")
        from ..analyzer.recipes import verify_starts

        suggested = ""
        stored = project["start_command"]
        if stored and not safe_start_command(stored) and \
                (project.get("settings") or {}).get("base_url_source", "auto") != "user":
            # Found in the project's files, not given by a person: it must pass the same check as an agent's.
            log.warning("analyze_project %s: detected start command %r is outside the allow-list, not kept",
                        project["id"], stored[:120])
            core.db.update("projects", project["id"], {"start_command": ""})
            project = core.project(project["id"])
            suggested = stored
        checked = await asyncio.to_thread(verify_starts, project["path"], project["analysis"])
        usable = next((c for c in checked if not c["problems"]), None)
        if usable and not safe_start_command(usable["command"]):
            log.warning("analyze_project %s: start command %r is outside the allow-list, not stored",
                        project["id"], usable["command"][:120])
            suggested = suggested or usable["command"]
            usable = None
        if usable and usable["command"] != project["start_command"] and \
                (project.get("settings") or {}).get("base_url_source", "auto") == "auto":
            project = core.update_project(project["id"], {"start_command": usable["command"],
                                                         "base_url": usable["base_url"]})
            core.update_project(project["id"], {"settings": {**(project.get("settings") or {}),
                                                             "base_url_source": "auto"}})
        analysis = project["analysis"]
        tests = analysis.get("tests") or {}
        routes = [r["path"] for r in analysis.get("routes", []) if r["method"] in ("PAGE", "GET")]
        lines = [
            f"Project {project['id']}: {project['name']}",
            "Languages: " + ", ".join(f"{k} ({v})" for k, v in list(analysis["languages"].items())[:6]),
            "Frameworks: " + (", ".join(analysis["frameworks"]) or "none detected"),
            "Test tools: " + (", ".join(analysis["test_frameworks"]) or "none detected"),
            f"Start: {project['start_command'] or 'unknown'} -> {project['base_url'] or 'unknown URL'}"
            + (" (checked: it can run here)" if usable and usable["command"] == project["start_command"] else ""),
            *([f"Suggested start command (not saved: it is outside the commands LeanQA starts on its own): "
               f"`{suggested}`. If it is right, ask the user, then set_project_context with "
               f"project_id='{project['id']}', start_command and user_confirmed=true."] if suggested else []),
            *[f"Not usable here: `{c['command']}`: {'; '.join(c['problems'])}" for c in checked if c["problems"]][:3],
            "Why this URL: " + "; ".join((analysis.get("runtime") or {}).get("evidence") or ["no evidence"])
            + f" (confidence: {(analysis.get('runtime') or {}).get('confidence', 'none')})",
            f"Routes ({len(routes)}): " + " ".join(routes[:30]),
            f"Browser tests imported as scenarios: {len(tests.get('scenarios', []))}"
            + (f" ({len(tests['rejected'])} left out: list_scenarios says why)" if tests.get("rejected") else "")
            + f"; other test files: {tests.get('other_files', 0)}",
            f"Scenarios ready: {len(core.scenarios(project['id']))}. Run them with run_project('{project['id']}').",
            "Project file: " + ((projectfile.find(project["path"]) or Path("none")).name if project["path"] else "none")
            + ". For unattended runs (app started on a throwaway database, accounts per role): "
            f"get_project_file_format(project_path='{project['path']}') suggests one.",
        ]
        return "\n".join(lines)

    @mcp.tool(
        title="Find App URL",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
    )
    async def find_app_url(project_id: str) -> str:
        """Ask the configured AI model where a project's app runs (URL and start command) and store the answer.
        Use it when a run says the URL answers with the wrong server or nothing answers."""
        try:
            result = await core.resolve_target(project_id)
        except NotFound as exc:
            return _no_such(exc)
        except (ValueError, LookupError) as exc:
            return failed(str(exc), "not_available", f"set_project_context(project_id='{project_id}', "
                          "base_url='http://localhost:3000', start_command=...) says where the app runs yourself.")
        answer = result["answer"]
        return (f"Base URL: {answer['base_url']}\nStart command: {result['project']['start_command'] or 'none'}\n"
                f"Reason: {answer['reason']}")

    @mcp.tool(
        title="List Projects",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def list_projects() -> str:
        """Projects registered in LeanQA with their last result."""
        rows = core.projects()
        if not rows:
            return "No projects yet. Use test_website(url) or analyze_project(path)."
        return "\n".join(
            f"{p['id']}  {p['name']}  {p['base_url']}  scenarios={p['scenario_count']}  "
            f"last={(p['last_run'] or {}).get('status', 'never run')}" for p in rows
        )

    @mcp.tool(
        title="List Scenarios",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def list_scenarios(project_id: str) -> str:
        """Scenarios of a project: id, source (project-test | smart | ai | agent | manual), name."""
        try:
            core.project(project_id)
        except NotFound as exc:
            return _no_such(exc)
        lines = [f"{s['id']}  [{s['source']}]{'' if s['enabled'] else ' (disabled)'}  {s['name']}"
                 for s in core.scenarios(project_id)]
        rejected = ((core.project(project_id).get("analysis") or {}).get("tests") or {}).get("rejected") or []
        if rejected:
            lines.append(f"Not imported from the project's tests ({len(rejected)}):")
            lines += [f"- {r['name']} ({r['origin']}): {r['reason']}" for r in rejected[:20]]
        return "\n".join(lines) or "No scenarios."

    @mcp.tool(
        title="Add a Scenario",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    def add_scenario(project_id: str, scenario_yaml: str) -> str:
        """Save a user-journey scenario to a project so it runs on every future test run."""
        try:
            row = core.save_scenario(project_id, scenario_yaml, source="agent")
        except ScenarioError as exc:
            return _invalid_scenario(f"Not saved: {exc}")
        except NotFound as exc:
            return _no_such(exc, text=f"Not saved: {exc}")
        return f"Saved scenario {row['id']}: {row['name']}" + _literal_secret_warning(scenario_yaml)

    @mcp.tool(
        title="Run Project Scenarios",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
    )
    async def run_project(project_id: str, scenario_ids: list[str] | None = None, wait_seconds: int = 45,
                          approve_side_effects: bool = False, settings: SettingsArg = None, unattended: bool = False,
                          changed_files: PathListArg = None, routes: PathListArg = None, only_changed: bool = False,
                          paths: list[str] | None = None, checks: list[str] | None = None, selector: str = "",
                          follow_links: bool = False, secrets: dict[str, str] | None = None) -> str:
        """Run a registered project's saved scenarios (all enabled ones, or the given ids). The project's
        leanqa.yml is read; settings (same keys) win over it, unattended=true never waits for a person.
        changed_files: paths changed since the last run (`git diff --name-only`, list or newline-separated text);
        their pages are tested first, or only them with only_changed=true. routes: paths to test first.
        paths, checks, selector, follow_links: test only that part, exactly as in test_website (without
        scenario_ids, LeanQA builds the scenarios for that part; with them, they run kept inside it).
        secrets: {NAME: value} for this run only (e.g. {"QA_ADMIN_PASSWORD": "..."}): the values signin.roles'
        *_env keys and ${NAME} in scenarios name. Kept in memory for the run, redacted everywhere, never stored.
        approve_side_effects allows what leanqa.yml leaves open; a "no" in the file always wins."""
        try:
            scope = _scope(paths, checks, selector, follow_links)
            run = await core.start_run(project_id, scenario_ids=scenario_ids, options={
                "agent": True, "auto_approve": approve_side_effects, "settings": _with_unattended(settings, unattended),
                "changed_files": _as_list(changed_files), "routes": _as_list(routes), "only_changed": only_changed,
                **({"scope": scope} if scope else {}),
            }, secrets=_secrets(secrets))
        except (ValueError, NotFound) as exc:
            return _start_failure(exc, project_id)
        capped = await _wait(core, run["id"], wait_seconds)
        return _capped_note(core, run["id"], capped) + run_report(core, run["id"], panel_url)

    @mcp.tool(
        title="Start a Load Test",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
    )
    async def start_load_test(project_id: str, kind: LoadKind = "load", users: int = 0, duration_s: float = 0,
                              paths: list[str] | None = None, targets: list[dict[str, Any]] | None = None,
                              stages: list[dict[str, Any]] | None = None, thresholds: dict[str, Any] | None = None,
                              think_ms: int | None = None, rps: float | None = None, role: str = "",
                              rounds: int | None = None, browser_probe: bool = False, profile: str = "",
                              user_confirmed: bool = False, wait_seconds: int = 30,
                              secrets: dict[str, str] | None = None) -> str:
        """Start a load or stress test: many simulated visitors requesting the app at once. It is a run: control it
        with wait_run, pause_run, resume_run, cancel_run; watch it with get_load_stats; change it with adjust_load.

        kind: smoke | load | stress | spike | soak | burst (get_load_test_format explains each and its defaults).
        users: peak simultaneous visitors; duration_s: total time. paths: pages to request (GET), e.g. ["/",
        "/shop"]; or targets: [{path, method, body, headers, weight}]. Default: the app's public pages.
        stages: an explicit plan [{users, duration_s}] instead of the kind's. thresholds: {p95_ms, error_rate,
        abort_error_rate}. role: sign in as this leanqa.yml role first (secrets as in run_project).
        profile: a named test from leanqa.yml load.profiles. user_confirmed: the user agreed to load a host that is
        not on this machine or a private network, or to writes (POST, PUT...). Ask them first."""
        load: dict[str, Any] = {"kind": kind, "users": users, "duration_s": duration_s, "role": role,
                                "browser_probe": browser_probe, "stages": stages or [], "thresholds": thresholds,
                                "think_ms": think_ms, "rps": rps, "rounds": rounds}
        if targets:
            load["targets"] = targets
        elif paths:
            load["targets"] = [{"path": p} for p in _as_list(paths)]
        try:
            run = await core.start_load_test(project_id, {k: v for k, v in load.items() if v is not None},
                                             profile=profile, user_confirmed=user_confirmed,
                                             secrets=_secrets(secrets))
        except (ValueError, NotFound) as exc:
            return _load_failure(exc, project_id)
        limit = int(core.settings.load_max_users)
        cut = ""
        if users > limit:  # said, not done silently: the numbers in the result are for the lower count
            cut = (f"LIMIT: {users} visitors asked, {limit} is the most this server runs "
                   f"(LEANQA_LOAD_MAX_USERS); the test runs with {limit}.\n")
            log.info("load test of %s: %d visitors asked, cut to the limit of %d", project_id, users, limit)
        capped = await _wait(core, run["id"], wait_seconds)
        return cut + _capped_note(core, run["id"], capped) + run_report(core, run["id"], panel_url)

    @mcp.tool(
        title="Get Load Stats",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_load_stats(run_id: str) -> str:
        """Live numbers of a load test while it runs (visitors, requests/s, p50/p95/p99, failures, 429s, stage), or
        its result per stage once it ended."""
        try:
            stats = core.load_stats(run_id)
        except NotFound as exc:
            return _no_such(exc, run_id)
        except ValueError as exc:
            return failed(str(exc), "wrong_state", f"get_run(run_id='{run_id}') reports any run; "
                          "start_load_test(project_id='<project_id>') starts a load test.")
        head = f"Run {run_id}: {stats['status'].upper()}"
        if stats.get("live"):
            return "\n".join([head, *live_load_lines(core, run_id, full=True)])
        if stats.get("result"):
            return "\n".join([head, *load_lines(stats["result"], run_id, full=True)])
        return f"{head}; no numbers yet (it is starting)."

    @mcp.tool(
        title="Adjust a Load Test",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
    )
    def adjust_load(run_id: str, users: int | None = None, rps: float | None = None, extend_s: float = 0,
                    next_stage: bool = False) -> str:
        """Change a load test while it runs. users: hold exactly this many visitors (-1: back to the plan); rps: cap
        requests per second for all visitors together (0: no cap); extend_s: make the current stage longer;
        next_stage: end the current stage now. pause_run / resume_run / cancel_run work as for any run."""
        try:
            change = core.adjust_load(run_id, users=users, rps=rps, extend_s=extend_s, next_stage=next_stage)
        except NotFound as exc:
            return _no_such(exc, run_id)
        except ValueError as exc:
            return failed(str(exc), "wrong_state", f"get_run(run_id='{run_id}') shows the state the run is in; "
                          "adjust_load works only while a load test runs.")
        done = ", ".join(f"{k} {v}" for k, v in change.items() if k != "at") or "nothing changed"
        reply = f"Load test {run_id}: {done}.\n" + "\n".join(live_load_lines(core, run_id))
        if done == "nothing changed":
            return failed(reply, "missing_argument", f"adjust_load(run_id='{run_id}', users=..) with at least one "
                          "of users, rps, extend_s or next_stage.")
        return reply

    @mcp.tool(
        title="Get Load Test Format",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_load_test_format() -> str:
        """How to ask for a load test: the kinds, their defaults, targets, stages, thresholds, limits and safety
        rules, and the load: section of leanqa.yml."""
        from ..load.reference import LOAD_REFERENCE

        return LOAD_REFERENCE

    @mcp.tool(
        title="Get Run Summary",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_run_summary(run_id: str) -> str:
        """A finished run as JSON: status, verdicts (scenarios / audit), failed scenarios with their errors, and new
        findings split into those on the pages a change touched (changed_files) and the rest. Each failure has a
        cause: app (the app did not do what was checked), scenario (the scenario cannot run as written: a target
        that is not on the page, a fill on something that is not a field, sign-in steps while already signed in),
        tool (the browser shows what the check looked for but LeanQA's own lookup missed it: a LeanQA problem) or
        unclear; app_defects, scenario_problems and leanqa_problems list them apart, so a scenario mistake is not triaged as a
        bug of the app. A failure carries the element's box and styles (element) when there is one."""
        try:
            return json.dumps(run_json(core, run_id), ensure_ascii=False)
        except NotFound as exc:
            return _no_such(exc, run_id)

    @mcp.tool(
        title="Validate Scenarios",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def validate_scenarios(scenarios: ScenariosArg = None) -> str:
        """Check scenarios without opening a browser: the YAML, every step name and its value. Same input as
        test_website's scenarios."""
        try:
            parsed = parse_scenarios(scenarios)
        except ScenarioError as exc:
            return _invalid_scenario(scenario_error(exc))
        if not parsed:
            return failed("No scenarios given.", "missing_argument", "validate_scenarios(scenarios=<YAML text or a "
                          "list of scenario objects>); get_scenario_format() shows the format.")
        return "Valid: " + "; ".join(f"“{s.name}” ({len(s.steps)} steps)" for s in parsed) + "."

    @mcp.tool(
        title="Get Capabilities",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_capabilities() -> str:
        """Everything LeanQA can test and how to ask for it: each kind of check, how to test only part of a project,
        settings, and what it cannot do (so you never report something as tested that was not)."""
        return capabilities_text()

    @mcp.tool(
        title="Get Run Coverage",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_coverage(run_id: str, only_gaps: bool = False) -> str:
        """Per page: how it was opened (by clicking a link or by address), which checks ran, and which did not and
        why; documented API endpoints no page called. only_gaps=true lists only what did not run."""
        try:
            summary = core.run(run_id).get("summary") or {}
        except NotFound as exc:
            return _no_such(exc, run_id)
        return coverage_text(summary, only_gaps)

    @mcp.tool(
        title="Get User Actions",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_user_actions(run_id: str) -> str:
        """Everything a person did during a run (pause, resume, stop, closed the window, hid the bar, answered in
        the panel, changed settings), in order, with where the run was and the effect on the results."""
        try:
            core.run(run_id)
        except NotFound as exc:
            return _no_such(exc, run_id)
        lines = _user_action_lines(core, run_id)
        return "\n".join(lines) if lines else "No person did anything to this run."

    @mcp.tool(
        title="Get Project Settings",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_settings(project_id: str) -> str:
        """A project's settings: the value each one has for its runs, and whether it comes from the project, the
        global settings or the default. Change them with update_project_settings."""
        try:
            project = core.project(project_id)
        except NotFound as exc:
            return _no_such(exc)
        from .. import project_settings

        rows = project_settings.effective(core.settings, project.get("settings") or {})
        lines = [f"Settings of project {project_id} ({project['name']}). key = value [source]: what it does"]
        for row in rows:
            allowed = f" (one of {', '.join(map(str, row['allowed']))})" if row["allowed"] else ""
            consent = " Needs the user's consent." if row["needs_consent"] else ""
            lines.append(f"- {row['key']} = {json.dumps(row['value'])} [{row['source']}]: {row['about']}{allowed}"
                         f"{consent}")
        lines.append(f"AI: {'a text model is configured' if core.router().text_enabled else 'no model configured'}.")
        return "\n".join(lines)

    @mcp.tool(
        title="Update Project Settings",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def update_project_settings(project_id: str, changes: dict[str, Any], user_confirmed: bool = False) -> str:
        """Change settings of one project only (its runs use them; other projects keep theirs). changes:
        {"key": value}; null resets a key to the global value or default. get_settings lists keys and allowed
        values. Keys that let LeanQA do more to the app (allow_destructive), and file blocks that turn on or give
        a shell command (commands.allow, app.start/setup, cookie_command, shared locks) need user_confirmed=true:
        ask the user first, never decide for them."""
        from .. import project_settings

        changes = dict(changes or {})
        # leanqa.yml blocks (signin, forms, scope, audits as a mapping, ...) are kept with the project, on top of
        # its file: the same keys a run's settings take.
        file_keys = set(projectfile.ProjectFile.model_fields) - {"source"}
        for_file = {k: changes.pop(k) for k in list(changes)
                    if k in file_keys and not (k == "audits" and isinstance(changes[k], list | str))}
        try:
            project = core.project(project_id)
            unknown = [k for k in changes if k not in project_settings.PROJECT_KEYS]
            if unknown:
                return failed(f"unknown setting {', '.join(map(repr, unknown))}. Project settings: "
                              f"{', '.join(sorted(project_settings.PROJECT_KEYS))}. Project file blocks (leanqa.yml "
                              f"keys, kept with this project): {', '.join(sorted(file_keys))}", "invalid_argument",
                              f"get_settings(project_id='{project_id}') lists the keys and their allowed values.")
            cleaned = project_settings.clean(changes)
            overlay = _file_overlay(project, for_file) if for_file else None
        except NotFound as exc:
            return _no_such(exc)
        except ValueError as exc:
            return failed(str(exc), "invalid_settings", f"get_settings(project_id='{project_id}') lists the keys "
                          "and their allowed values; get_project_file_format() shows the leanqa.yml blocks.")
        risky = [k for k, v in cleaned.items() if k in project_settings.NEEDS_CONSENT and v]
        if risky and not user_confirmed:
            return failed(f"Not changed: {', '.join(risky)} lets LeanQA do more to the app (it may click delete, pay "
                          "or sign out). Ask the user; if they agree, call again with user_confirmed=true.",
                          "needs_user_consent", "ask the user; if they agree, repeat "
                          f"update_project_settings(project_id='{project_id}', changes=<the same changes>, "
                          "user_confirmed=true).")
        if overlay is not None:
            commands = project_settings.new_command_settings(
                (project.get("settings") or {}).get("project_file") or {}, overlay)
            if commands and not user_confirmed:
                log.warning("project %s: project file change refused, it would let LeanQA run shell commands "
                            "(%s) and the user has not confirmed", project_id, ", ".join(commands))
                return failed("Not changed: " + "; ".join(f"{k} = {v[:80]}" for k, v in commands.items())
                              + " would let LeanQA run shell commands on this machine. Ask the user; if they agree, "
                                "call again with user_confirmed=true.", "needs_user_consent",
                              "ask the user; if they agree, repeat "
                              f"update_project_settings(project_id='{project_id}', changes=<the same changes>, "
                              "user_confirmed=true).")
            if commands:
                log.info("project %s: project file change that enables commands saved, the user confirmed: %s",
                         project_id, ", ".join(commands))
        current = dict(project.get("settings") or {})
        for key, value in cleaned.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        if overlay is not None:
            if overlay:
                current["project_file"] = overlay
            else:
                current.pop("project_file", None)
            log.info("project %s: project file blocks saved: %s", project_id, ", ".join(for_file))
        try:
            core.update_project(project_id, {"settings": current})
        except ValueError as exc:
            return failed(str(exc), "invalid_settings", f"get_settings(project_id='{project_id}') lists the keys "
                          "and their allowed values.")
        saved = [f"{k}={json.dumps(v)}" for k, v in {**cleaned, **for_file}.items()]
        return ("Saved for this project: " + ", ".join(saved) + ". Runs already going keep their settings; the next "
                "run uses these" + (" (project file blocks apply over its leanqa.yml; a run's own settings win)"
                                    if for_file else "") + ".")

    @mcp.tool(
        title="Get AI Status",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    def get_ai_status() -> str:
        """Whether LeanQA has a model configured, which ones (cheapest first), and what that means for your tokens."""
        router = core.router()
        text = [m for m in router.models("text")]
        vision = [m for m in router.models("vision")]
        lines = [f"AI mode: {core.settings.ai_mode}. Budget per run: ${core.settings.ai_budget_usd}."]
        lines.append("Text models: " + (", ".join(m["name"] for m in text) or "none"))
        lines.append("Vision models: " + (", ".join(m["name"] for m in vision) or "none"))
        from ..ai import ocr

        lines.append("Text in images (OCR): " + ocr.status(router)[1] + ".")
        if not text:
            lines.append(NO_MODEL_TIP)
        return "\n".join(lines)

    @mcp.tool(
        title="Set Failure Cause",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def set_failure_cause(run_id: str, scenario: str, cause: FailureCause, note: str = "", step: int = 0) -> str:
        """Move a failed scenario to the right cause after you checked it: app (the app is wrong) or scenario | tool
        | environment (the harness was wrong: your scenario's assumption, LeanQA, the network). `scenario` is its
        name as the report shows it; `step` the failed step's number (default: the failed one); say why in `note`.
        The report then counts it there, marked "reclassified", and the run's status follows."""
        from .. import serverlock

        if cause not in CAUSES:
            return failed(f"Nothing changed: cause is one of {', '.join(CAUSES)}.", "invalid_argument",
                          f"set_failure_cause(run_id='{run_id}', scenario='<name>', cause='app') with a listed cause.")
        try:
            moved = core.reclassify_failure(run_id, scenario, cause, note, step)
        except NotFound as exc:
            return _no_such(exc, run_id, text=f"Nothing changed: {exc}")
        except ValueError as exc:
            text = f"Nothing changed: {exc}"
            if "is still" in str(exc):
                return failed(text, "wrong_state", f"wait_run(run_id='{run_id}') until the run finished, then call "
                              "set_failure_cause again.")
            if str(exc).startswith("no failed scenario"):
                return failed(text, "not_found", f"get_run_summary(run_id='{run_id}') lists the failed scenarios "
                              "by name.")
            return failed(text, "invalid_argument", f"get_run_summary(run_id='{run_id}') shows which step of the "
                          "scenario failed; pass it as step.")
        serverlock.log(core.settings.home, f"set_failure_cause {run_id} “{scenario}”: {moved['from']} -> {cause}")
        split = failure_split(run_json(core, run_id)["scenarios"]["failures"])
        return (f"“{scenario}” step {moved['step']}: {moved['from']} -> {cause}. Run {run_id} is now "
                f"{moved['status']}. {split_line(split)}.")

    @mcp.tool(
        title="Diagnose Agent Setup",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
    async def doctor(project_path: str = "") -> str:
        """Why an agent does or does not see LeanQA: is the server on its port LeanQA, does /mcp answer, which agent
        configs (the project and user files of every client `leanqa install-mcp --list` shows) name it for
        sessions started in project_path, on which port, and whether the CLI agent approved it. Each fault has a
        fix."""
        from .. import serverlock
        from ..doctor import agent_checks, render

        folder = Path(project_path).expanduser() if project_path else Path.cwd()
        checks = await asyncio.to_thread(agent_checks, core.settings.host, core.settings.port, folder)
        faults = sum(1 for good, _, _ in checks if good is False)
        serverlock.log(core.settings.home, f"doctor tool: {faults} fault(s) for sessions in {folder}")
        return render(checks)

    @mcp.tool(
        title="Export Run Report",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def export_report(run_id: str, format: ReportFormat = "json") -> str:
        """A run's full report as a file: json, xml (JUnit, for CI) or html. Returns the file's path."""
        from ..reports import render_report

        try:
            data, _type = render_report(core, run_id, format)
        except NotFound as exc:
            return _no_such(exc, run_id)
        except ValueError as exc:
            return failed(str(exc), "invalid_argument", f"export_report(run_id='{run_id}', format='json') with "
                          "json, xml or html.")
        extension = {"junit": "xml", "junit.xml": "xml"}.get(format, format)
        path = core.settings.artifacts_dir / run_id / f"report.{extension}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return f"Saved: {path}\nAlso at {panel_url}/api/runs/{run_id}/report.{extension}"

    @mcp.tool(
        title="Update a Scenario",
        annotations=ToolAnnotations(destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def update_scenario(scenario_id: str, scenario_yaml: str = "", enabled: bool | None = None) -> str:
        """Change a saved scenario's steps (scenario_yaml) or turn it on or off (enabled)."""
        row = core.db.get("scenarios", scenario_id)
        if row is None:
            return failed("Scenario not found.", "not_found", "list_scenarios(project_id='<project_id>') shows the "
                          "scenario ids of a project.")
        try:
            if scenario_yaml:
                row = core.save_scenario(row["project_id"], scenario_yaml, scenario_id=scenario_id, enabled=enabled)
            elif enabled is not None:
                core.db.update("scenarios", scenario_id, {"enabled": enabled})
                row = core.db.get("scenarios", scenario_id) or row
            else:
                return failed("Nothing to change: give scenario_yaml or enabled.", "missing_argument",
                              f"update_scenario(scenario_id='{scenario_id}', enabled=false) or "
                              f"update_scenario(scenario_id='{scenario_id}', scenario_yaml=...).")
        except ScenarioError as exc:
            return _invalid_scenario(f"Not saved: {exc}")
        return f"Saved scenario {scenario_id}: {row['name']}" + ("" if row.get("enabled", True) else " (disabled)")

    @mcp.tool(
        title="Delete a Scenario",
        annotations=ToolAnnotations(destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    def delete_scenario(scenario_id: str) -> str:
        """Delete a saved scenario (only when the user asks)."""
        if core.db.get("scenarios", scenario_id) is None:
            return failed("Scenario not found.", "not_found", "list_scenarios(project_id='<project_id>') shows the "
                          "scenario ids of a project.")
        core.db.delete("scenarios", scenario_id)
        return "Deleted."

    @mcp.tool(
        title="Delete a Project",
        annotations=ToolAnnotations(destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    def delete_project(project_id: str) -> str:
        """Delete a project with its runs, issues and scenarios (only when the user asks): for a project bound to
        an old or wrong address. Its folder and files are not touched."""
        from .. import serverlock

        try:
            project = core.project(project_id)
        except NotFound:
            return failed("Project not found.", "not_found", PROJECTS_NEXT)
        core.delete_project(project_id)
        serverlock.log(core.settings.home, f"delete_project: {project_id} ({project['name']}, {project['base_url']})")
        return f"Deleted project {project_id} ({project['name']}, {project['base_url'] or 'no address'})."

    @mcp.tool(
        title="Clear Project Baseline",
        annotations=ToolAnnotations(destructiveHint=True, idempotentHint=True, openWorldHint=False),
    )
    def clear_baseline(project_id: str) -> str:
        """Forget every accepted issue and visual baseline of a project (only when the user asks): the next run
        reports everything again and takes new reference screenshots."""
        try:
            core.project(project_id)
        except NotFound as exc:
            return _no_such(exc)
        core.clear_baseline(project_id)
        return "Baseline cleared."

    @mcp.tool(
        title="Suggest Scenarios",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
    )
    async def suggest_scenarios(project_id: str, goal: str = "") -> str:
        """Ask LeanQA's configured model to write user-journey scenarios for the project and save them. Without a
        model, write them yourself with add_scenario (get_scenario_format): exact and free."""
        try:
            rows = await core.suggest_scenarios(project_id, goal)
        except NotFound as exc:
            return _no_such(exc, text=f"{exc}. Write the journeys yourself instead: get_scenario_format, then "
                                      "add_scenario.")
        except ValueError as exc:
            return failed(f"{exc}. Write the journeys yourself instead: get_scenario_format, then add_scenario.",
                          "not_available", f"get_scenario_format() shows the format, then "
                          f"add_scenario(project_id='{project_id}', scenario_yaml=...) saves a journey.")
        if not rows:
            return failed("The model suggested nothing usable.", "nothing_to_do",
                          f"add_scenario(project_id='{project_id}', scenario_yaml=...) with a journey you write "
                          "yourself (get_scenario_format() shows the format).")
        return "\n".join(f"Saved {r['id']}: {r['name']}" for r in rows)

    @mcp.tool(
        title="Inspect a Page",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
    )
    async def inspect_page(url: str, parts: list[InspectPart] | None = None, wait_seconds: int = 45,
                           signin: SigninArg = "", secrets: dict[str, str] | None = None) -> str:
        """Open one page and report what a browser's developer tools show: title and structure, speed numbers,
        every request (network.har), console messages, cookie and storage names (never values), and files with
        its markup, visible text, accessibility outline and a screenshot. Read-only: no click, no form.
        parts: any of html, text, outline, perf, storage, screenshot (default all). Read the files with
        get_artifact. To find defects use test_website; this is for looking."""
        return await inspect_one(core, url=url, parts=parts, wait_seconds=wait_seconds, signin=signin,
                                 secrets=secrets, panel_url=panel_url)

    @mcp.tool(
        title="Read a Run's File",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def get_artifact(run_id: str, name: str = "", query: str = "", offset: int = 0, limit: int = 0,
                           ocr: bool = False) -> Any:
        """A file a run saved. Without name: the list (screenshots, page markup, network.jsonl, console.jsonl,
        inspect files). A screenshot comes back as an image. A text file comes back in parts: offset and limit
        count lines (.jsonl, .txt, .yml) or characters (.html, .json, .har); query keeps only the lines, or shows
        the places, that contain it. ocr=true on an image returns the text read in it."""
        try:
            if not name.strip():
                return inspecting.artifact_list(core, run_id)
            target = inspecting.find_file(core, run_id, name)
            if target.suffix.lower() in inspecting.IMAGE_TYPES:
                if ocr:
                    return await _read_image_text(core, run_id, target)
                log.info("get_artifact: run %s, image %s (%d bytes)", run_id, target.name, target.stat().st_size)
                return Image(path=target)
            if ocr:
                log.info("get_artifact: ocr asked for %s, which is not an image", target.name)
                return failed(f"ocr=true reads the text in an image, and {target.name} is not one (images: "
                              f"{', '.join(sorted(inspecting.IMAGE_TYPES))}).", "invalid_argument",
                              f"get_artifact(run_id='{run_id}', name='{target.name}') without ocr reads the file.")
            log.info("get_artifact: run %s, %s, query %r, offset %s", run_id, target.name, query[:40], offset)
            return inspecting.read_text_file(target, run_id, query, offset, limit)
        except NotFound as exc:
            return _no_such(exc, run_id)
        except inspecting.ArtifactError as exc:
            return failed(str(exc), exc.code, f"get_artifact(run_id='{run_id}') lists the run's files.")

    guide.register(mcp)
    return mcp


async def _read_image_text(core: LeanQA, run_id: str, target: Path) -> str:
    """The text in a run's image, one line per text line: local OCR, then a vision model. Never the agent, which is
    the caller and can open the image itself."""
    from ..ai import ocr

    try:
        project_id = str(core.run(run_id).get("project_id") or "")
    except Exception:
        project_id = ""
    result = await ocr.read_text(target.read_bytes(), core.router(), run_id=run_id, project_id=project_id,
                                 purpose="get_artifact", agent=False)
    if not result.read:
        log.info("get_artifact: ocr of %s not read: %s", target.name, result.note[:160])
        return (f"The text in {target.name} could not be read: {result.note}.\n"
                f"NEXT: get_artifact(run_id='{run_id}', name='{target.name}') without ocr returns the image itself, "
                "for you to look at.")
    lines = result.text.splitlines()
    log.info("get_artifact: ocr of %s read by %s: %d line(s)", target.name, result.engine, len(lines))
    head = f"Text read from {target.name} by {result.engine} ({len(lines)} line{'s' if len(lines) != 1 else ''}):"
    return "\n".join([head, *lines]) if lines else head + "\n(no text found in the image)"


def capabilities_text() -> str:
    from .. import project_settings
    from ..scenarios.scope import CHECKS, DEFAULT_CHECKS

    lines = ["WHAT LEANQA CHECKS (ask for some with checks=[...] on test_website or run_project):"]
    lines += [f"- {name}: {about}" for name, about in CHECKS.items()]
    lines += [
        "Always, on every page opened: console errors, uncaught exceptions, failed requests (4xx/5xx), crashes.",
        f"Default checks: {', '.join(DEFAULT_CHECKS)}. checks=[\"scenarios\"] (or \"none\", or []): only the "
        "scenarios given run, with no audits; console errors and failed requests are still watched.",
        "",
        "TEST ONLY PART OF A PROJECT: paths=[\"/checkout\"] (nothing else is opened), checks=[...], "
        "selector=\"#cart\" (one component), follow_links=true (also linked pages inside the paths). After a change: "
        "changed_files + only_changed=true. The report lists, per page and check, what ran and what did not "
        "(get_coverage), and says SCOPE COMPLETE or SCOPE INCOMPLETE.",
        "",
        "HOW PAGES ARE USED: like a person. The mouse moves to what it clicks, pages scroll with the wheel, and pages "
        "are opened by clicking their link (client-side routers only work that way). Project settings real_input "
        "and click_links turn this off.",
        "",
        "JOURNEYS AND LOGIC: write them as scenarios (get_scenario_format) with expect_* steps; an ask_agent step "
        "hands you a check only you can do (a database query after an order). A goal in plain words is mapped to "
        "the checks above; business rules are only tested when a scenario states them.",
        "",
        "PROJECT SETTINGS (get_settings / update_project_settings to keep them; or settings={...} on test_website "
        "/ run_project for one run, next to the leanqa.yml keys): "
        + ", ".join(project_settings.PROJECT_KEYS) + ". Per run, every key but "
        + ", ".join(sorted(project_settings.NEEDS_CONSENT)) + " (it needs the user's consent).",
        "",
        "LOAD AND STRESS (start_load_test, get_load_test_format): simulated visitors over HTTP: smoke, load, "
        "stress (breaking point), spike (recovery), soak (slowdown over time), burst (races, double submissions). "
        "It measures the server's answers, not the browser's rendering (browser_probe=true adds one real page "
        "load every 10s).",
        "",
        "SCENARIO STEPS FOR WHAT A CLICK CANNOT SHOW: goto {path, expect_status: 403} and expect_status (a page "
        "that must refuse); request {method, path, json, as: session|anonymous, expect_status, expect_json, save} "
        "(HTTP with the role's session, WordPress nonce added on /wp-json/; saved values are ${name}; retry_until "
        "polls until the answer comes); wait_until {text, timeout_ms} (up to 300 s); command (a shell command "
        "such as wp-cli, allowed by commands.allow); setup/teardown/each on a scenario; frame: on "
        "a target (fields inside iframes); stripe_test_pay (test cards on Stripe test-mode pages only, "
        "expect: success|declined).",
        "",
        "SCOPE: scope.scripts and scope.selectors in leanqa.yml decide what is the project's own; every issue "
        "carries origin own|third_party|site, and only own issues count for pass/fail.",
        "",
        "RUN OUTCOMES: passed | failed | incomplete | interrupted | cancelled. An interrupted run (server stopped, browser did "
        "not start) keeps its finished scenarios; resume_run runs only the rest.",
        "",
        "NOT DONE (do not report these as tested): the project's own unit tests; "
        "authorization between two accounts (IDOR) on pages unless you declare two roles in leanqa.yml and write "
        "the scenario (REST routes are covered by api_access when roles are declared); business rules nobody "
        "wrote down as a scenario; endpoints no page calls (listed as untested when the app serves an OpenAPI "
        "description); captchas (a sign-in behind one is reported, not solved); real payments (only Stripe test "
        "mode).",
    ]
    return "\n".join(lines)


def coverage_text(summary: dict[str, Any], only_gaps: bool = False) -> str:
    coverage = summary.get("coverage") or {}
    pages = coverage.get("pages") or []
    if not pages and not (summary.get("api") or {}) and not (summary.get("api_access") or {}):
        return "No coverage recorded for this run (it ran before coverage was recorded, or opened no page)."
    lines = []
    never = coverage.get("never_ran") or {}
    if never:  # first: a check asked for by name that ran on no page is the biggest gap
        lines.append("Never ran (asked for, ran on no page):")
        lines += [f"    {check}: {why}" for check, why in never.items()]
    for page in pages[:200]:
        skipped = page.get("skipped") or {}
        if only_gaps and not skipped:
            continue
        line = f"{_path(page['url'])} (opened by {page.get('opened') or 'a scenario step'})"
        if page.get("answered"):
            line += f": answered HTTP {page['answered']} (reported as an issue; nothing to check)"
        elif not only_gaps:
            line += ": ran " + (", ".join(page.get("done") or []) or "nothing")
        lines.append(line)
        lines += [f"    not run: {check}: {why}" for check, why in skipped.items()]
        if not only_gaps:  # left for the deployed site (a local address): not a gap, but said, so it is not lost
            lines += [f"    left for the deployed site: {check}: {why}"
                      for check, why in (page.get("deferred") or {}).items()]
    api = summary.get("api") or {}
    for item in (api.get("called") or [])[:60] if not only_gaps else []:
        lines.append(f"API {item['endpoint']}: HTTP {', '.join(map(str, item['statuses']))}; checked "
                     + (", ".join(item["checks"]) or "status only"))
    if api.get("untested"):
        lines.append(f"API endpoints in the app's description that no page called ({len(api['untested'])}), "
                     "not tested:")
        lines += [f"    {e}" for e in api["untested"][:80]]
    access = summary.get("api_access") or {}
    if access.get("public") and not only_gaps:
        lines += [f"REST {path}: {why}, not checked as a leak" for path, why in list(access["public"].items())[:40]]
    if access.get("unread"):
        lines.append(f"REST routes in the code that LeanQA could not read ({len(access['unread'])}), not checked:")
        lines += [f"    {call}" for call in access["unread"][:20]]
    for link in (coverage.get("inert_links") or [])[:20]:
        lines.append(f"Link “{link.get('text') or link['to']}” on {_path(link['from'])} did nothing when clicked")
    untested = (summary.get("untested") or {}).get("items") or []
    if untested:
        total = max(int((summary.get("untested") or {}).get("total") or 0), len(untested))
        listed = f"; list_untested(run_id) gives the first {len(untested)} with" if total > len(untested) else \
            ": list_untested(run_id) gives"
        lines.append(f"Routes not opened at all ({total}){listed} each reason.")
    return "\n".join(lines) or "Nothing was skipped: every requested check ran on every page reached."
