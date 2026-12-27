"""Build the scenario list for a project: its own tests, LeanQA's smart packs, and (optionally) AI ideas.

Everything here except :func:`plan_with_ai` is free: no model is involved.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

from ..ai.router import AiRouter
from .intent import without_negated
from .model import Scenario, ScenarioError, Step
from .reference import DSL_REFERENCE

log = logging.getLogger("leanqa.generator")
# Actions a planned journey must not end on: with no check after them the run calls the scenario incomplete.
UNCHECKED_ENDINGS = ("click", "dblclick", "hover", "fill", "select", "check", "uncheck", "upload", "press")

START_PAGE_ONLY: dict[str, Any] = {
    "name": "Audit the start page", "tags": ["smart", "goal"],
    "description": "The goal named no known check and no journey, so only the page it points at is audited.",
    "steps": [{"crawl": {"max_pages": 1, "depth": 0}}],
}

SMART_PACKS: dict[str, dict[str, Any]] = {
    "explore": {
        "name": "Explore every page and audit it",
        "description": "Crawls the site from the home page and known routes. Each page is checked for console "
                       "errors, failed requests, accessibility, layout, images, links, SEO, security and text "
                       "problems, and its buttons, tabs, menus and dialogs are clicked one by one (never delete, "
                       "pay, sign out or send codes); forms inside dialogs are tested too.",
        "tags": ["smart", "crawl"],
        "steps": [{"crawl": {"max_pages": 25, "depth": 3, "interact": True}}],
    },
    "mobile": {
        "name": "Phone layout",
        "description": "Re-visits the site at phone size to catch sideways scrolling, tiny tap targets and layout breaks.",
        "tags": ["smart", "responsive"], "viewport": "mobile",
        "steps": [{"crawl": {"max_pages": 12, "depth": 2, "audits": ["layout", "a11y", "images", "visual"]}}],
    },
    "tablet": {
        "name": "Tablet layout",
        "description": "Re-visits the main pages at tablet size.",
        "tags": ["smart", "responsive"], "viewport": "tablet",
        "steps": [{"crawl": {"max_pages": 8, "depth": 1, "audits": ["layout", "visual"]}}],
    },
    "forms": {
        "name": "Forms survive bad input",
        "description": "Submits every form empty, with invalid values, with hostile and international text, and "
                       "twice in a row. Finds missing validation, script injection and duplicate submissions.",
        "tags": ["smart", "forms"],
        "steps": [{"fuzz_forms": {"max_forms": 8}}],
    },
    "keyboard": {
        "name": "Keyboard-only navigation",
        "description": "Tabs through the home page as someone without a mouse would.",
        "tags": ["smart", "a11y"],
        "steps": [{"goto": "/"}, {"keyboard_nav": None}],
    },
    "not_found": {
        "name": "Unknown address handling",
        "description": "Opens a page that cannot exist and checks the response is a proper, helpful 404.",
        "tags": ["smart"],
        "steps": [{"not_found": None}],
    },
    "slow": {
        "name": "Slow connection",
        "description": "Loads the home page on a slow mobile connection and checks something is visible quickly.",
        "tags": ["smart", "perf"],
        "steps": [{"goto": "/"}, {"slow_network": None}],
    },
    "resilience": {
        "name": "Back, forward and reload",
        "description": "Uses the browser's own navigation buttons mid-journey, which scripted tests rarely cover.",
        "tags": ["smart"],
        "steps": [{"goto": "/"}, {"nav_resilience": None}],
    },
}

# Packs only a goal can ask for, by words (they are not in SMART_PACKS: a run without a goal, and a goal that asks
# for everything, never runs them; their checks need Chromium and are opt-in).
OPT_IN_PACKS: dict[str, dict[str, Any]] = {
    "offline": {
        "name": "Works without a connection",
        "description": "Opens the home page with the connection cut and clicks one safe control while offline: a "
                       "service worker may serve the page, and a failed request must not break it.",
        "tags": ["smart", "offline"],
        "steps": [{"offline": ["/"]}],
    },
    "unused_code": {
        "name": "Unused JavaScript and CSS",
        "description": "Loads the home page with code coverage on and lists what the page downloads but never runs.",
        "tags": ["smart", "perf"],
        "steps": [{"unused_code": ["/"]}],
    },
    "memory": {
        "name": "Memory over repeated visits",
        "description": "Opens the home page several times and reads the JavaScript heap after each visit.",
        "tags": ["smart", "perf"],
        "steps": [{"memory": {"path": "/"}}],
    },
}
# What a goal says when it asks for forms by name ("test the contact form validation").
FORMS_PATTERN = r"\bforms?\b|validation|xss|inject|sanitiz|input (fields?|validation)"
# Words in a plain-language request -> which packs / audits answer it. Checked before any model is asked, on the
# goal without its negated clauses (intent.without_negated: "do not fuzz forms" asks for no forms pack).
GOAL_KEYWORDS: list[tuple[str, list[str], list[str]]] = [
    (r"accessib|a11y|wcag|screen ?reader|contrast|aria", ["keyboard"], ["a11y"]),
    (r"perform|speed|slow|fast|load time|lighthouse|web vitals|lcp|cls", ["slow"], ["perf"]),
    (r"mobile|responsive|phone|tablet|small screen|viewport", ["mobile", "tablet"], []),
    (FORMS_PATTERN, ["forms"], []),
    (r"broken link|dead link|\blinks?\b|404|not found", ["not_found"], ["links", "images"]),
    (r"\bimages?\b|picture|photo|blurry", [], ["images"]),
    (r"\bseo\b|meta|search engine|robots\.txt|sitemap|canonical|hreflang|open graph|json-ld", [], ["seo"]),
    (r"\bhtml\b|markup|doctype|duplicate ids?|unclosed|deprecated (tags?|elements?)", [], ["html"]),
    (r"security|header|cookie|https|csp", [], ["security"]),
    (r"visual|regression|screenshot|pixel|looks? (different|the same)", [], ["visual"]),
    (r"i18n|rtl|translat|locali[sz]|language|encoding|unicode", [], ["i18n"]),
    # "failed network request(s)" and "network errors" are the console check's words, not this audit's.
    (r"(?<!failed )\bnetwork\b(?! errors?\b)(?! request\b)|(?<!failed )(?<!network )\brequests\b"
     r"|caching|compress|gzip|brotli", [], ["network"]),
    (r"console|javascript error|js error|exception|network (error|request)|failed requests?|5\d\d", [], []),
    (r"keyboard|focus|tab order", ["keyboard"], []),
    (r"back button|reload|refresh|history", ["resilience"], []),
    (r"offline|no connection|connection (drops?|lost)|lose the connection|\bpwa\b|service worker", ["offline"], []),
    (r"unused|dead code|bundle size|coverage of (the )?code|code coverage", ["unused_code"], []),
    (r"\bmemory\b|\bleak|\bheap\b", ["memory"], []),
]
EVERYTHING = re.compile(r"everything|full|complete|whole|entire|all (the )?(tests|checks|pages)|smoke|sanity|regression|"
                        r"end.to.end|e2e|thorough|comprehensive|health", re.I)
FLOW_HINT = re.compile(
    r"log[ -]?in|sign[ -]?(in|up)|register|check ?out|add to cart|purchase|\bclick|\bfill|\btype\b|should (see|show|be|go|redirect)"
    r"|verify that|make sure|\bthen\b|after (i|the user)|user can|can (i|the user)|workflow|\bflow\b|submit(s|ting)? the|creates? an?|"
    r"search for|upload|delete an?|edit an?"
    # Round 14: "a dish can be opened and added to the cart, and the cart shows it" is a journey too.
    r"|confirm (that|the)|add(s|ed|ing)? (it |them |one |an? \w+ )?to (the |a |my )?(cart|basket|bag|order)"
    r"|can be (opened|added|bought|ordered|booked|saved|selected)|(cart|basket|bag|page|list) shows", re.I,
)
URL_TOKEN = re.compile(r"(?<![\w.])(/[A-Za-z0-9_\-.*{}]+(?:/[A-Za-z0-9_\-.*{}]+)*/?)")


def localize_goto(step: dict[str, Any]) -> dict[str, Any]:
    """Imported tests often hard-code http://localhost:3000; keep only the path so the base URL applies."""
    target = step.get("goto")
    if isinstance(target, str) and re.match(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0)(:\d+)?(/|$)", target):
        parts = urlsplit(target)
        step = {**step, "goto": (parts.path or "/") + (f"?{parts.query}" if parts.query else "")}
    return step


def imported_scenarios(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for item in (analysis.get("tests") or {}).get("scenarios", []):
        data = dict(item["scenario"])
        data["steps"] = [localize_goto(step) for step in data["steps"]]
        try:
            scenario = Scenario.from_dict(data)
        except ScenarioError:
            continue
        out.append({"name": scenario.name, "source": "project-test", "origin": item.get("origin", ""),
                    "yaml": scenario.to_yaml()})
    return out


def smart_scenarios(analysis: dict[str, Any] | None = None, packs: list[str] | None = None) -> list[dict[str, Any]]:
    out = []
    for key in packs or list(SMART_PACKS):
        scenario = Scenario.from_dict(SMART_PACKS[key])
        out.append({"name": scenario.name, "source": "smart", "origin": key, "yaml": scenario.to_yaml()})
    return out


def default_scenarios(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    """What a new project starts with: its own browser tests first, then every smart pack."""
    return imported_scenarios(analysis) + smart_scenarios(analysis)


# What a goal's packs are called as checks (see scenarios.scope.CHECKS); its audits have the same names there.
PACK_CHECKS = {"keyboard": "keyboard", "slow": "slow_network", "mobile": "mobile", "tablet": "tablet",
               "forms": "forms", "not_found": "not_found", "resilience": "nav_resilience", "offline": "offline",
               "unused_code": "unused_code", "memory": "memory"}


def checks_for_goal(goal: str) -> list[str]:
    """The checks a plain-language goal names ("also check contrast on a phone" -> a11y, keyboard, mobile, tablet),
    for a run whose pages and checks were given exactly: the goal can add checks to it, never pages. A goal that
    asks for everything, or names nothing known, gives none."""
    goal = without_negated((goal or "").strip())  # what the goal says not to do asks for nothing
    if not goal or EVERYTHING.search(goal):
        return []
    found: list[str] = []
    for pattern, pack_names, audit_names in GOAL_KEYWORDS:
        if re.search(pattern, goal, re.I):
            found += [*audit_names, *(PACK_CHECKS[p] for p in pack_names if p in PACK_CHECKS)]
    return list(dict.fromkeys(found))


def scenarios_for_goal(goal: str) -> tuple[list[Scenario], bool]:
    """Map a plain-language request to scenarios without a model.

    Returns ``(scenarios, needs_flow)``. ``needs_flow`` is true when the request also describes a
    specific user journey that only a model (or the requesting agent) can turn into steps.
    """
    asked = (goal or "").strip()
    goal = without_negated(asked)  # "Do NOT submit any form" asks for no forms pack (round 18)
    needs_flow = bool(FLOW_HINT.search(goal))
    if not asked or EVERYTHING.search(goal):
        return [Scenario.from_dict(SMART_PACKS[key]) for key in SMART_PACKS], needs_flow
    packs: list[str] = []
    audits: list[str] = []
    matched = False
    for pattern, pack_names, audit_names in GOAL_KEYWORDS:
        if re.search(pattern, goal, re.I):
            matched = True
            packs += [p for p in pack_names if p not in packs]
            audits += [a for a in audit_names if a not in audits]
    scenarios: list[Scenario] = []
    if matched and (audits or not packs) and not (needs_flow and not audits):
        crawl: dict[str, Any] = {"max_pages": 25, "depth": 3}
        if audits:
            crawl["audits"] = audits
        label = ", ".join(audits) if audits else "console and network errors"
        scenarios.append(Scenario.from_dict({"name": f"Explore the site: {label}", "tags": ["smart", "goal"],
                                             "steps": [{"crawl": crawl}]}))
    scenarios += [Scenario.from_dict(SMART_PACKS.get(key) or OPT_IN_PACKS[key]) for key in packs]
    if not scenarios and not needs_flow:
        # A goal that names nothing known audits the page it points at, not the whole site (round 14: a goal
        # about one storefront became "Explore every page"). The full audit is for an empty goal.
        log.info("goal names no known check or journey: auditing the start page only")
        scenarios = [Scenario.from_dict(START_PAGE_ONLY)]
    return scenarios, needs_flow


def pack_key(name: str) -> str:
    """The smart pack a scenario of that name is ("" for any other)."""
    return next((key for key, pack in {**SMART_PACKS, **OPT_IN_PACKS}.items() if pack["name"] == name), "")


def pack_dropped(origin: str, skipped: list[str]) -> bool:
    """Is the smart pack ``origin`` the one a skipped check names?"""
    return PACK_CHECKS.get(origin, "") in skipped


def drop_checks(scenarios: list[Scenario], skipped: list[str]) -> list[Scenario]:
    """The scenarios of a goal or of the default packs without the checks the caller asked to skip: the pack of a
    skipped check goes, and a skipped page audit (or the clicking) is taken out of the crawls that remain."""
    from .scope import PAGE_AUDITS

    if not skipped:
        return scenarios
    kept: list[Scenario] = []
    for scenario in scenarios:
        key = pack_key(scenario.name)
        if key and pack_dropped(key, skipped):
            log.info("skip_checks: the %s pack (%s) is left out", key, PACK_CHECKS[key])
            continue
        first = scenario.steps[0] if scenario.steps else None
        narrows = "clicks" in skipped or any(c in PAGE_AUDITS for c in skipped)
        if first is not None and first.action == "crawl" and "smart" in scenario.tags and narrows:
            value = dict(first.value or {})
            audits = [a for a in (value.get("audits") if value.get("audits") is not None else PAGE_AUDITS)
                      if a not in skipped]
            if "clicks" in skipped:
                value["interact"] = False
            if not audits and not value.get("interact") and "goal" in scenario.tags:
                log.info("skip_checks: %r is left out, nothing but a visit would remain", scenario.name)
                continue
            value["audits"] = audits
            first.value = value
        kept.append(scenario)
    return kept


def goal_addresses(goal: str) -> list[str]:
    """Addresses a goal names ("any failed request to /public/v1 or /api/shop/*/live"), to watch with
    expect_no_failures."""
    found = [m.rstrip("/.").replace("{id}", "*") or "/" for m in URL_TOKEN.findall(goal or "")]
    return list(dict.fromkeys(p for p in found if len(p) > 1))


def project_brief(project: dict[str, Any], limit: int = 2500) -> str:
    """A compact description of the project for a model: stack, routes, pages, forms, existing tests."""
    analysis = project.get("analysis") or {}
    lines = []
    notes = ((project.get("settings") or {}).get("agent") or {}).get("context")
    if notes:  # what the coding agent said about the app in `connect`
        lines.append("About the app: " + " ".join(str(notes).split())[:600])
    if analysis.get("frameworks"):
        lines.append("Stack: " + ", ".join(analysis["frameworks"][:6]))
    routes = [r["path"] for r in analysis.get("routes", []) if r.get("method") in ("PAGE", "GET")][:40]
    if routes:
        lines.append("Routes: " + " ".join(routes))
    pages = analysis.get("sitemap") or []
    for page in pages[:25]:
        path = urlsplit(page["url"]).path or "/"
        forms = "; ".join(f"form[{', '.join(str(x) for x in f['fields'][:6])} -> {f['submit'] or 'submit'}]"
                          for f in page.get("forms") or [])
        lines.append(f"Page {path} “{(page.get('title') or '')[:50]}”" + (f" {forms}" if forms else ""))
    names = (analysis.get("tests") or {}).get("names") or []
    if names:
        lines.append("Existing test names: " + "; ".join(names[:25]))
    return "\n".join(lines)[:limit]


def parse_plan(answer: Any) -> list[Scenario]:
    """Validate what a model (or an agent) returned; anything malformed is dropped."""
    if isinstance(answer, str):
        import yaml

        from ..ai.router import parse_json

        parsed = parse_json(answer)
        if parsed is None:
            try:
                parsed = yaml.safe_load(re.sub(r"^```\w*\n|```\s*$", "", answer.strip(), flags=re.M))
            except yaml.YAMLError:
                parsed = None
        answer = parsed
    if isinstance(answer, dict) and "scenarios" in answer:
        answer = answer["scenarios"]
    elif isinstance(answer, dict):
        answer = [answer]
    out: list[Scenario] = []
    for item in answer if isinstance(answer, list) else []:
        try:
            scenario = Scenario.from_dict(item)
        except ScenarioError:
            continue
        last = scenario.steps[-1].action if scenario.steps else ""
        if last in UNCHECKED_ENDINGS:
            # A journey that ends on a click proves nothing: the run would call it incomplete. Left out, so the
            # model is asked again (accept= in plan_with_ai) rather than such a plan being run.
            log.info("planned scenario %r left out: it ends on %s, with no check after it", scenario.name, last)
            continue
        out.append(scenario)
    return out


JOURNEY_SPLIT = re.compile(r"\s*(?:[,;]|(?<=[.!?])\s+|\bthen\b|\band then\b)\s*", re.I)


def journey_stub(goal: str, start: str = "/") -> str:
    """A scenario to fill in, written from the goal: open the start page, one commented line per part of the
    journey the goal names, and a check to end on. For an agent when LeanQA has no model to plan the steps."""
    parts = [p.strip(" .") for p in JOURNEY_SPLIT.split(goal or "") if p and p.strip(" .")]
    journey = [p for p in parts if FLOW_HINT.search(p)] or parts[:1]
    name = (journey[0] if journey else "Journey")[:60].replace(":", " -")
    lines = [f"name: {name}", "steps:", f"  - goto: {start or '/'}"]
    for part in journey[:8]:
        lines.append(f"  # {part}: click: {{role: button, name: ...}}, fill: {{target: {{label: ...}}, value: ...}}")
        lines.append("  #   then a check of what it leads to: expect_text: ..., expect_visible: {role: dialog}")
    lines.append('  - expect_text: "..."   # what the journey should end on')
    watched = goal_addresses(goal)
    if watched:
        lines.append(f"  - expect_no_failures: [{', '.join(watched)}]   # the addresses your goal names")
    return "\n".join(lines)


async def plan_with_ai(router: AiRouter, project: dict[str, Any], goal: str, *, run_id: str = "",
                       max_scenarios: int = 5, paths: list[str] | None = None) -> list[Scenario]:
    """Ask the cheapest capable model (then the next, then the requesting agent) for flow scenarios. ``paths``:
    the pages the caller limited the run to; every journey starts on one of them."""
    within = (f"Start every scenario with goto to one of these pages and stay on them and the pages they lead to: "
              f"{', '.join(paths)}.\n" if paths else "")
    prompt = (
        f"Write up to {max_scenarios} browser test scenarios for this web application.\n"
        f"Goal: {goal or 'Cover the most valuable user journeys.'}\n{within}\n"
        f"Application:\n{project_brief(project) or 'No details known; start at / and use visible text.'}\n\n"
        f"Scenario format:\n{DSL_REFERENCE}\n"
        "Rules: only user journeys (the crawl and audits already run separately); use targets that exist "
        "in the application description when possible; 3-10 steps each; end with an assertion; assert only text "
        "the application description shows, and for an amount check the number and the name as separate "
        "expect_text steps (the app may write “40 × Kebab” where you would write “Kebab x40”). "
        "Never assert text inside a collapsed, hidden or not-yet-opened part of a page before the step that opens "
        "it, and assert an address as it is after redirects, not the one you opened.\n"
        'Answer with JSON only: {"scenarios": [{"name": "...", "steps": [...]}]}'
    )
    answer = await router.ask_text(
        "plan_scenarios", prompt, run_id=run_id, project_id=project.get("id", ""), json_mode=True, max_tokens=1800,
        accept=lambda text: bool(parse_plan(text)),
    )
    scenarios = parse_plan(answer) if answer else []
    watched = goal_addresses(goal)
    for scenario in scenarios:
        if "ai" not in scenario.tags:
            scenario.tags.append("ai")
        if watched and not any(step.action == "expect_no_failures" for step in scenario.steps):
            # The addresses the goal names are checked at the end of each journey, not only in the crawl.
            scenario.steps.append(Step.parse({"expect_no_failures": watched}))
            log.info("planned scenario %r: watches %s for failed requests", scenario.name, watched)
    return scenarios[:max_scenarios]


def dump(scenarios: list[Scenario]) -> str:
    return json.dumps([s.to_dict() for s in scenarios], ensure_ascii=False)
