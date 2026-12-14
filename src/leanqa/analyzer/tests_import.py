"""Read the project's own tests and translate browser tests into LeanQA scenarios.

Supported sources: Playwright (JS/TS and Python), Cypress, Selenium (Python/Java/JS) and WebdriverIO.
Translation is line based and deliberately conservative: a statement that cannot be understood is
counted and skipped rather than guessed. Unit and API tests are not translated; their names are
kept as hints about what the project considers important.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..scenarios.model import Scenario, ScenarioError
from .detect import read

TEST_FILE = re.compile(
    r"(\.(spec|test|cy|e2e)\.(ts|tsx|js|jsx|mjs|cjs)$|(^|/)test_\w+\.py$|_test\.(py|go)$|Tests?\.(java|kt|cs|php)$"
    r"|_spec\.rb$|_test\.rb$|\.feature$|\.robot$|(^|/)cypress/(e2e|integration)/.+\.(js|ts)$)"
)
BROWSER_HINT = re.compile(
    r"page\.goto\(|@playwright/test|cy\.visit\(|webdriver|driver\.get\(|browser\.url\(|sync_playwright|async_playwright"
    r"|page\.get_by_|Selenium|puppeteer"
)
STRING = r"(['\"`])((?:\\.|(?!\1).)*?)\1"
JS_TEST = re.compile(r"\b(?:test|it)(?:\.only|\.skip|\.fixme)?\(\s*" + STRING)
JS_BEFORE = re.compile(r"\b(?:test\.)?beforeEach\(")
PY_TEST = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)\s*\(", re.M)
JAVA_TEST = re.compile(r"@Test\b[\s\S]{0,200}?\bvoid\s+(\w+)\s*\(")
NAME_PATTERNS = [JS_TEST, PY_TEST, JAVA_TEST, re.compile(r"^\s*(?:it|scenario|test)\s+" + STRING, re.M),
                 re.compile(r"^\s*Scenario(?: Outline)?:\s*(.+)$", re.M), re.compile(r"func\s+(Test\w+)\s*\(")]

LOCATORS: list[tuple[re.Pattern[str], Any]] = [
    (re.compile(r"(?:getByRole|get_by_role)\(\s*(['\"])(\w+)\1(?:\s*,\s*(?:\{\s*name\s*:\s*|name\s*=\s*)(?:(['\"`])(.*?)\3|/(.+?)/[a-z]*))?"),
     lambda m: {"role": m.group(2), **({"name": m.group(4) or m.group(5)} if (m.group(4) or m.group(5)) else {})}),
    (re.compile(r"(?:getByTestId|get_by_test_id)\(\s*" + STRING), lambda m: {"testid": m.group(2)}),
    (re.compile(r"(?:getByLabel|get_by_label)\(\s*" + STRING), lambda m: {"label": m.group(2)}),
    (re.compile(r"(?:getByPlaceholder|get_by_placeholder)\(\s*" + STRING), lambda m: {"placeholder": m.group(2)}),
    (re.compile(r"(?:getByText|get_by_text)\(\s*" + STRING), lambda m: {"text": m.group(2)}),
    (re.compile(r"(?:getByAltText|get_by_alt_text)\(\s*" + STRING), lambda m: {"alt": m.group(2)}),
    (re.compile(r"(?:getByTitle|get_by_title)\(\s*" + STRING), lambda m: {"title": m.group(2)}),
    (re.compile(r"cy\.contains\(\s*(?:" + STRING + r"\s*,\s*)?(['\"`])(.*?)\3"), lambda m: {"text": m.group(4)}),
    (re.compile(r"\bBy\.(\w+)\s*[,(]\s*(['\"])(.*?)\2"), lambda m: _by(m.group(1), m.group(3))),
    (re.compile(r"(?:\.locator|cy\.get|\$\$?|querySelector|find_element_by_css_selector)\(\s*" + STRING), lambda m: _raw(m.group(2))),
]
ACTION = re.compile(
    r"\.(click|dblclick|fill|type|send_keys|sendKeys|setValue|check|uncheck|hover|press|selectOption|select_option|select)\("
    r"\s*(?:(['\"`])((?:\\.|(?!\2).)*?)\2)?(?:\s*,\s*(['\"`])((?:\\.|(?!\4).)*?)\4)?"
)
ACTION_MAP = {"click": "click", "dblclick": "dblclick", "fill": "fill", "type": "fill", "send_keys": "fill",
              "sendKeys": "fill", "setValue": "fill", "check": "check", "uncheck": "uncheck", "hover": "hover",
              "press": "press", "selectOption": "select", "select_option": "select", "select": "select"}
GOTO = re.compile(r"(?:\.goto|cy\.visit|driver\.get|browser\.url|\.navigate\(\)\.to|\.open)\(\s*" + STRING)
ASSIGN = re.compile(r"(?:const|let|var)?\s*(\w+)\s*(?::\s*\w+\s*)?=\s*(?:await\s+)?(.+)")
VAR_USE = re.compile(r"(?:await\s+|expect\(\s*)?\b(\w+)\.(?:click|dblclick|fill|type|check|uncheck|hover|press|selectOption|select_option|send_keys)\(|expect\(\s*(\w+)\s*\)")
ARG = r"\(\s*(?:" + STRING + r"|/(.+?)/[a-z]*)?"


TEMPLATE = re.compile(r"\$\{\s*([^}]*?)\s*\}|\{\{\s*([^}]*?)\s*\}\}")
# Names a test gives the address of the app; ``${base}/login`` is the path /login of the app under test.
BASE_NAMES = {"base", "baseurl", "base_url", "url", "origin", "host", "appurl", "app_url", "siteurl", "site_url",
              "root", "rooturl", "server", "serverurl", "home", "homeurl"}


def _base_name(expression: str) -> bool:
    last = re.split(r"[.\[\]'\"]+", expression.strip())
    names = [part for part in last if part]
    return bool(names) and names[-1].lower() in BASE_NAMES


def resolve_templates(steps: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """Steps whose text still holds a template from the test's code (``${base}/x``, ``{{url}}``): a leading base
    address becomes a relative path, ``${process.env.NAME}`` becomes the secret ``${NAME}``. Anything else the test
    computes cannot be known here: returns (steps, why the test cannot be imported) and the test is left out."""
    out = []
    for number, step in enumerate(steps, 1):
        action, body = next(iter(step.items()))
        try:
            if isinstance(body, str):
                body = _fix_template(body, action, f"step {number} ({action})")
            elif isinstance(body, dict):
                body = {k: (_fix_template(v, action, f"step {number} ({action} {k})") if isinstance(v, str) else
                            {tk: _fix_template(tv, action, f"step {number} ({action} {tk})") if isinstance(tv, str)
                             else tv for tk, tv in v.items()}
                            if isinstance(v, dict) else v) for k, v in body.items()}
        except ValueError as exc:
            return steps, str(exc)
        out.append({action: body})
    return out, ""


def _fix_template(text: str, action: str, where: str) -> str:
    if action == "goto":
        lead = TEMPLATE.match(text)
        if lead and _base_name(lead.group(1) or lead.group(2) or ""):
            text = "/" + text[lead.end():].lstrip("/")
    text = re.sub(r"\$\{\s*process\.env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}", r"${\1}", text)
    text = re.sub(r"\$\{\s*(?:Cypress\.env|env)\(\s*['\"]([A-Za-z_][A-Za-z0-9_]*)['\"]\s*\)\s*\}", r"${\1}", text)
    left = [m.group(0) for m in TEMPLATE.finditer(text)
            if not re.fullmatch(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}", m.group(0)) or action == "goto"]
    if left or (action == "goto" and "%7b" in text.lower()):
        raise ValueError(f"{where} holds {left[0] if left else text}, a value the test computes in code")
    return text


def _by(kind: str, value: str) -> dict[str, str]:
    kind = kind.lower().replace("_", "")
    if kind == "id":
        return {"css": f"#{value}"}
    if kind == "name":
        return {"css": f'[name="{value}"]'}
    if kind in ("classname",):
        return {"css": f".{value}"}
    if kind == "xpath":
        return {"xpath": value}
    if kind in ("linktext", "partiallinktext"):
        return {"role": "link", "name": value}
    if kind == "tagname":
        return {"css": value}
    return {"css": value}


def _raw(selector: str) -> dict[str, str]:
    selector = selector.strip()
    if selector.startswith("text="):
        return {"text": selector[5:].strip("\"'")}
    if selector.startswith(("//", "xpath=")):
        return {"xpath": selector.removeprefix("xpath=")}
    match = re.fullmatch(r"\[data-(?:testid|test|cy|test-id)=[\"']?([^\"'\]]+)[\"']?\]", selector)
    if match:
        return {"testid": match.group(1)} if "testid" in selector else {"css": selector}
    return {"css": selector}


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def _locator(statement: str) -> dict[str, str] | None:
    best: tuple[int, dict[str, str]] | None = None
    for pattern, build in LOCATORS:
        match = pattern.search(statement)
        if match and (best is None or match.start() < best[0]):
            best = (match.start(), build(match))
    return best[1] if best else None


def _statements(block: str) -> list[str]:
    """Join chained calls that continue on the next line, then split into statements."""
    block = re.sub(r"(?<![:'\"`\w/])//.*?$|(?<![\w'\"`&])#(?![\w\[.]).*?$", "", block, flags=re.M)
    block = re.sub(r"\n\s*\.(?=\w)", ".", block)
    out = []
    for line in re.split(r";|\n", block):
        line = line.strip()
        if line:
            out.append(line)
    return out


def _expectation(statement: str, target: dict[str, str] | None) -> list[dict[str, Any]] | None:
    def arg(names: str) -> tuple[str | None, bool]:
        match = re.search(rf"(?:{names}){ARG}", statement)
        if not match:
            return None, False
        if match.group(2) is not None:
            return _unescape(match.group(2)), False
        return (match.group(3), True) if match.group(3) else (None, False)

    negative = bool(re.search(r"\.not\.|not_to_|\.not\b|'not\.|\"not\.", statement))
    if re.search(r"toHaveURL|to_have_url", statement):
        value, is_regex = arg("toHaveURL|to_have_url")
        if value is None:
            match = re.search(r"re\.compile\(\s*r?" + STRING, statement)
            value, is_regex = (match.group(2), True) if match else (None, False)
        return [{"expect_url": f"re:{value}" if is_regex else value}] if value else None
    if re.search(r"cy\.url\(\)|cy\.location\(", statement):
        match = re.search(r"should\(\s*['\"](?:include|contain|eq|match)['\"]\s*,\s*" + STRING, statement)
        return [{"expect_url": _unescape(match.group(2))}] if match else None
    if re.search(r"toHaveTitle|to_have_title|cy\.title\(\)", statement):
        value, is_regex = arg(r"toHaveTitle|to_have_title|should\(\s*['\"](?:include|contain|eq)['\"]\s*,\s*")
        if value is None:
            match = re.search(r"should\(\s*['\"]\w+['\"]\s*,\s*" + STRING, statement)
            value = _unescape(match.group(2)) if match else None
        return [{"expect_title": f"re:{value}" if is_regex else value}] if value else None
    if re.search(r"toHaveText|toContainText|to_have_text|to_contain_text|['\"](?:contain|have\.text|contain\.text|include\.text)['\"]", statement):
        value, is_regex = arg("toHaveText|toContainText|to_have_text|to_contain_text")
        if value is None:
            match = re.search(r"should\(\s*['\"][\w.]+['\"]\s*,\s*" + STRING, statement)
            value = _unescape(match.group(2)) if match else None
        if not value or is_regex:
            return None
        return [{"expect_no_text" if negative else "expect_text": value}]
    if re.search(r"toHaveValue|to_have_value|['\"]have\.value['\"]", statement) and target:
        value, _ = arg("toHaveValue|to_have_value")
        if value is None:
            match = re.search(r"should\(\s*['\"]have\.value['\"]\s*,\s*" + STRING, statement)
            value = _unescape(match.group(2)) if match else None
        return [{"expect_value": {"target": target, "value": value}}] if value is not None else None
    if re.search(r"toHaveCount|to_have_count|['\"]have\.length['\"]", statement) and target:
        match = re.search(r"(?:toHaveCount|to_have_count)\(\s*(\d+)|['\"]have\.length['\"]\s*,\s*(\d+)", statement)
        return [{"expect_count": {"target": target, "value": int(match.group(1) or match.group(2))}}] if match else None
    if re.search(r"toBeHidden|to_be_hidden|not\.exist|not\.be\.visible", statement) and target:
        return [{"expect_hidden": target}]
    if re.search(r"toBeVisible|to_be_visible|be\.visible|['\"]exist['\"]|toBeInTheDocument|is_displayed|isDisplayed", statement) and target:
        return [{"expect_hidden" if negative else "expect_visible": target}]
    return None


def translate(block: str) -> tuple[list[dict[str, Any]], int]:
    """Translate the body of one test. Returns (steps, number of statements that were skipped)."""
    steps: list[dict[str, Any]] = []
    skipped = 0
    variables: dict[str, dict[str, str]] = {}
    for statement in _statements(block):
        browserish = bool(re.search(r"page\.|cy\.|expect\(|driver\.|browser\.|\$\(|\.should\(|find_element", statement))
        goto = GOTO.search(statement)
        if goto:
            steps.append({"goto": _unescape(goto.group(2)) or "/"})
            continue
        target = _locator(statement)
        if target is None:
            use = VAR_USE.search(statement)
            name = (use.group(1) or use.group(2)) if use else None
            if name in variables:
                target = variables[name]
        assign = ASSIGN.fullmatch(statement)
        if assign and target and not ACTION.search(statement) and "expect" not in statement:
            variables[assign.group(1)] = target
            continue
        if "expect(" in statement or ".should(" in statement or "assert" in statement:
            converted = _expectation(statement, target)
            if converted:
                # Cypress chains an action and an assertion in one statement.
                steps.extend(_actions(statement, target))
                steps.extend(converted)
            elif browserish:
                skipped += 1
            continue
        actions = _actions(statement, target)
        if actions:
            steps.extend(actions)
        elif re.search(r"keyboard\.press\(\s*" + STRING, statement):
            steps.append({"press": re.search(r"keyboard\.press\(\s*" + STRING, statement).group(2)})  # type: ignore[union-attr]
        elif re.search(r"\.(reload|refresh)\(\)", statement):
            steps.append({"reload": None})
        elif re.search(r"\.(goBack|go_back|back)\(\)", statement):
            steps.append({"back": None})
        elif browserish and not re.search(r"waitFor|wait_for|test\.|describe|import |require\(|=>|function|setViewport|screenshot|pause|intercept", statement):
            skipped += 1
    return steps, skipped


def _actions(statement: str, target: dict[str, str] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for match in ACTION.finditer(statement):
        action = ACTION_MAP[match.group(1)]
        first = _unescape(match.group(3)) if match.group(3) is not None else None
        second = _unescape(match.group(5)) if match.group(5) is not None else None
        step_target, value = target, first
        if second is not None or (target is None and first is not None and action not in ("press",)):
            # page.fill('#selector', 'value') / page.click('#selector')
            step_target, value = _raw(first or ""), second
        if action == "press":
            if step_target is None or first is None:
                if first:
                    out.append({"press": first})
                continue
            out.append({"click": step_target})
            out.append({"press": value if value is not None else first})
            continue
        if step_target is None:
            continue
        if action in ("fill", "select"):
            if value is None:
                continue
            out.append({action: {"target": step_target, "value": value}})
        else:
            out.append({action: step_target})
    return out


def _blocks(text: str, suffix: str) -> tuple[str, list[tuple[str, str]]]:
    """Split a test file into (shared setup, [(test name, body), ...])."""
    if suffix == ".py":
        marks = [(m.start(), m.group(1).removeprefix("test_").replace("_", " ")) for m in PY_TEST.finditer(text)]
    elif suffix in (".java", ".kt", ".cs"):
        marks = [(m.start(), re.sub(r"(?<!^)(?=[A-Z])", " ", m.group(1)).lower()) for m in JAVA_TEST.finditer(text)]
    else:
        marks = [(m.start(), _unescape(m.group(2))) for m in JS_TEST.finditer(text)]
    setup = ""
    before = JS_BEFORE.search(text)
    if before:
        end = min([pos for pos, _ in marks if pos > before.start()] or [len(text)])
        setup = text[before.end():end]
    blocks = []
    for index, (pos, name) in enumerate(marks):
        end = marks[index + 1][0] if index + 1 < len(marks) else len(text)
        body = text[pos:end]
        cut = JS_BEFORE.search(body)
        blocks.append((name, body[: cut.start()] if cut else body))
    return setup, blocks


def find_tests(root: Path, files: list[Path]) -> dict[str, Any]:
    """Inventory of the project's tests plus scenarios translated from its browser tests."""
    e2e_files: list[str] = []
    other_files: list[str] = []
    names: list[str] = []
    scenarios: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    seen_names: set[str] = set()

    for path in files:
        rel = path.relative_to(root).as_posix()
        if not TEST_FILE.search(rel):
            continue
        text = read(path)
        if not text:
            continue
        if not BROWSER_HINT.search(text):
            other_files.append(rel)
            for pattern in NAME_PATTERNS:
                for match in pattern.finditer(text):
                    label = match.group(match.lastindex or 1)
                    if label and len(names) < 300:
                        names.append(label.strip()[:120])
            continue
        e2e_files.append(rel)
        setup_block, blocks = _blocks(text, path.suffix.lower())
        setup_steps, _ = translate(setup_block) if setup_block else ([], 0)
        for name, body in blocks:
            steps, skipped = translate(body)
            steps = setup_steps + steps
            if not any("goto" in step for step in steps[:3]):
                steps.insert(0, {"goto": "/"})
            if len(steps) < 2:
                continue
            title = name if name not in seen_names else f"{name} ({Path(rel).stem})"
            seen_names.add(title)
            description = f"Imported from {rel}."
            if skipped:
                description += f" {skipped} statement(s) could not be translated and were left out."
            steps, problem = resolve_templates(steps)
            if problem:
                rejected.append({"name": title, "origin": rel, "reason": problem})
                continue
            data = {"name": title, "description": description, "tags": ["imported"], "steps": steps}
            try:
                Scenario.from_dict(data)
            except ScenarioError as exc:
                rejected.append({"name": title, "origin": rel, "reason": str(exc)})
                continue
            scenarios.append({"origin": rel, "skipped": skipped, "scenario": data})
    return {
        "e2e_files": e2e_files[:200], "other_files": len(other_files), "names": names[:300],
        "scenarios": scenarios[:150], "rejected": rejected[:100],
    }
