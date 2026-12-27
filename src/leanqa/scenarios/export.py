"""Export a scenario as a plain pytest + Playwright test, so teams are never locked in to LeanQA."""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

from .model import BYTES_PER_KBIT, VIEWPORTS, Scenario, Step, Target, resolve_throttle

log = logging.getLogger("leanqa.export")

SMART = {"crawl", "audit", "fuzz_forms", "keyboard_nav", "not_found", "slow_network", "nav_resilience", "ask_vision",
         "ask_agent", "offline", "unused_code", "memory"}


def _comment(text: Any) -> str:
    """Scenario text for a ``#`` comment: one line. A newline would end the comment and the rest of the text
    would run as code when the exported file is run."""
    raw = str(text)
    # control characters and the Unicode line/paragraph separators: a tokenizer or editor may end a line on them
    flat = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in raw)
    if flat != raw:
        log.info("export: comment text held a line break or control character: written as one line")
    return flat


def _locator(target: Target) -> str:
    exact = ", exact=True" if target.exact else ""
    if target.testid:
        code = f"page.get_by_test_id({target.testid!r})"
    elif target.role:
        name = f", name={target.name!r}{exact}" if target.name else ""
        code = f"page.get_by_role({target.role!r}{name})"
    elif target.label or target.name:
        code = f"page.get_by_label({(target.label or target.name)!r}{exact})"
    elif target.placeholder:
        code = f"page.get_by_placeholder({target.placeholder!r}{exact})"
    elif target.text:
        code = f"page.get_by_text({target.text!r}{exact})"
    elif target.alt:
        code = f"page.get_by_alt_text({target.alt!r}{exact})"
    elif target.title:
        code = f"page.get_by_title({target.title!r}{exact})"
    elif target.css:
        code = f"page.locator({target.css!r})"
    else:
        code = f"page.locator({'xpath=' + (target.xpath or '')!r})"
    return f"{code}.nth({target.nth})" if target.nth is not None else f"{code}.first"


def _scope_locator(target: Target) -> str:
    """A text check's within: the last match (Playwright checks one element; last: N > 1 checks the last)."""
    if target.last:
        return _locator(target.model_copy(update={"nth": None})).removesuffix(".first") + ".last"
    return _locator(target)


def _pattern(value: Any) -> str:
    text = str(value)
    if text.startswith("re:"):
        return f"re.compile({text[3:]!r})"
    return f"re.compile({re.escape(text)!r}, re.I)"


def _cookie_code(spec: dict[str, Any]) -> str:
    """One line: read the cookie from the browser context and assert what the step names."""
    name = spec["name"]
    domain = f" and {spec['domain']!r}.lstrip('.').endswith(c['domain'].lstrip('.'))" if spec.get("domain") else ""
    find = f"[c for c in page.context.cookies() if c['name'] == {name!r}{domain}]"
    if spec.get("absent"):
        return f"assert not {find}, {('cookie ' + name + ' is set')!r}"
    checks = [f"assert cookies, {('cookie ' + name + ' is not set')!r}", "cookie = cookies[0]"]
    if "value" in spec:
        checks.append(f"assert cookie['value'] == {spec['value']!r}")
    if "contains" in spec:
        checks.append(f"assert {spec['contains']!r} in cookie['value']")
    if "secure" in spec:
        checks.append(f"assert cookie['secure'] is {spec['secure']!r}")
    if "http_only" in spec:
        checks.append(f"assert cookie['httpOnly'] is {spec['http_only']!r}")
    if "same_site" in spec:
        checks.append(f"assert cookie['sameSite'] == {spec['same_site']!r}")
    return f"cookies = {find}; " + "; ".join(checks)


def _storage_code(spec: dict[str, Any]) -> str:
    """One line: read the storage key in the page and assert what the step names (a JSON value as parsed JSON)."""
    store = "sessionStorage" if spec.get("kind") == "session" else "localStorage"
    read = f"page.evaluate('k => window.{store}.getItem(k)', {spec['key']!r})"
    if spec.get("absent"):
        return f"assert {read} is None, {(store + ' holds ' + spec['key'])!r}"
    checks = [f"stored = {read}", f"assert stored is not None, {(store + ' has no ' + spec['key'])!r}"]
    if "value" in spec:
        value = spec["value"]
        if isinstance(value, dict | list | bool | int | float):  # LeanQA compares these as JSON; objects by the keys given
            checks.append(f"parsed = page.evaluate('k => JSON.parse(window.{store}.getItem(k))', {spec['key']!r})")
            checks.append(f"assert parsed == {value!r}")
        else:
            checks.append(f"assert stored == {str(value)!r}")
    if "contains" in spec:
        checks.append(f"assert {spec['contains']!r} in stored")
    return "; ".join(checks)


def _download_code(spec: dict[str, Any]) -> str:
    """The click inside expect_download, then the file's name, size and type. Written over several lines: the
    first line is the exported function's own indentation, the others carry it (four spaces, eight in the with)."""
    click = _locator(Target.model_validate(spec["click"]))
    lines = [f"with page.expect_download() as download_info:\n        {click}.click()",
             "download = download_info.value", "name = download.suggested_filename",
             "size = __import__('os').path.getsize(download.path())"]
    if spec.get("name"):
        lines.append(f"assert __import__('fnmatch').fnmatch(name.lower(), {spec['name'].lower()!r}), name")
    if "min_bytes" in spec:
        lines.append(f"assert size >= {spec['min_bytes']}, size")
    if "max_bytes" in spec:
        lines.append(f"assert size <= {spec['max_bytes']}, size")
    kind = spec.get("type", "")
    if kind and "/" not in kind:
        lines.append(f"assert name.lower().endswith({'.' + kind.lstrip('.')!r}), name")
    elif kind:
        lines.append(f"# LeanQA also checked the content type ({_comment(kind)}): Playwright's download does not "
                     "report one")
    return "\n    ".join(lines)


def _line(step: Step) -> str:
    line = _code(step)
    stable = step.stable_ms or (step.value.get("stable_ms") if isinstance(step.value, dict) else 0)
    if stable and not line.startswith("#"):  # Playwright has no "must hold for N ms"
        line += (f"  # LeanQA also required this to hold for {_comment(stable)} ms (stable_ms): "
                 "no Playwright equivalent")
    return line


def _code(step: Step) -> str:
    action, value = step.action, step.value
    loc = _locator(step.target) if step.target else ""
    match action:
        case "goto":
            return f"page.goto(BASE_URL + {('/' + str(value or '/').lstrip('/'))!r})"
        case "click" | "dblclick" | "hover" | "check" | "uncheck":
            return f"{loc}.{action}()"
        case "fill":
            return f"{loc}.fill({str('' if value is None else value)!r})"
        case "select":
            return f"{loc}.select_option(label={str(value)!r})"
        case "upload":
            return f"{loc}.set_input_files({str(value)!r})"
        case "press":
            return f"page.keyboard.press({str(value)!r})"
        case "wait":
            return f"page.wait_for_timeout({int(float(value if value is not None else 500))})"
        case "wait_until" if isinstance(value, dict) and value.get("text"):
            timeout = int(value.get("timeout_ms") or 30000)
            return f"expect(page.get_by_text({str(value['text'])!r}).first).to_be_visible(timeout={timeout})"
        case "wait_until" if isinstance(value, dict) and value.get("settled"):
            return 'page.wait_for_load_state("networkidle")'
        case "wait_until" if isinstance(value, dict) and value.get("no_text"):
            timeout = int(value.get("timeout_ms") or 30000)
            return f"expect(page.get_by_text({str(value['no_text'])!r})).to_have_count(0, timeout={timeout})"
        case "wait_until" if isinstance(value, dict) and value.get("url"):
            timeout = int(value.get("timeout_ms") or 30000)
            return f"expect(page).to_have_url({_pattern(value['url'])}, timeout={timeout})"
        case "wait_for" | "expect_visible":
            return f"expect({loc}).to_be_visible()"
        case "expect_hidden":
            return f"expect({loc}).to_be_hidden()"
        case "back":
            return "page.go_back()"
        case "forward":
            return "page.go_forward()"
        case "reload":
            return "page.reload()"
        case "reload_keeps":
            regions = _comment(", ".join(str(t) for t in value["targets"]))
            return f"page.reload()  # then compare the regions: {regions}"
        case "expect_no_failures":
            paths = _comment(", ".join(str(p) for p in value["paths"]))
            return f"# check no request to {paths} answered 400+ (page.on('response'))"
        case "expect_cookie":
            return _cookie_code(value)
        case "expect_storage":
            return _storage_code(value)
        case "expect_download":
            return _download_code(value)
        case "expect_no_console_errors":
            return ("# expect_no_console_errors: register page.on('console', ...) and page.on('pageerror', ...) "
                    "before the first goto, and assert that no error was logged")
        case "expect_image_text":
            return (f"# expect_image_text: read “{_comment(str(value['text']))}” in a screenshot of the "
                    f"{'target' if value.get('target') else 'page'} yourself (Playwright has no OCR; use "
                    "pytesseract or an OCR service on page.screenshot())"
                    + (" and check it is absent" if value.get("absent") else ""))
        case "mailbox":
            return (f"# mailbox: read the {_comment(value['pick'])} from the test mailbox yourself (Mailpit: "
                    f"GET /api/v1/messages); LeanQA kept it as ${{{_comment(value['save_as'])}}}")
        case "viewport":
            size = VIEWPORTS.get(str(value), VIEWPORTS["desktop"])
            return f"page.set_viewport_size({size!r})"
        case "screenshot":
            return f"page.screenshot(path={str(value or 'screenshot') + '.png'!r})"
        case "throttle":
            # One line (the exported test indents line by line); Chromium only, like the step itself.
            spec = resolve_throttle(value)

            def speed(kbps: float | None) -> int:
                return -1 if kbps is None else int(kbps * BYTES_PER_KBIT)

            network = {"offline": spec["offline"], "latency": spec["latency_ms"],
                       "downloadThroughput": speed(spec["down_kbps"]), "uploadThroughput": speed(spec["up_kbps"])}
            return ("cdp = page.context.new_cdp_session(page); "
                    f"cdp.send('Network.emulateNetworkConditions', {network!r}); "
                    f"cdp.send('Emulation.setCPUThrottlingRate', {{'rate': {spec['cpu']:g}}})  "
                    "# Chromium only; set both back to unlimited and 1 to end it")
        case "inspect":
            return "# inspect: LeanQA saves the page's markup, text, outline, speed numbers and storage here"
        case "expect_text" if step.target is not None:
            return f"expect({_scope_locator(step.target)}).to_contain_text({str(value)!r})"
        case "expect_no_text" if step.target is not None:
            return f"expect({_scope_locator(step.target)}).not_to_contain_text({str(value)!r})"
        case "expect_text":
            return f"expect(page.get_by_text({str(value)!r}).first).to_be_visible()"
        case "expect_no_text":
            return f"expect(page.get_by_text({str(value)!r})).to_have_count(0)"
        case "expect_url":
            return f"expect(page).to_have_url({_pattern(value)})"
        case "expect_title":
            return f"expect(page).to_have_title({_pattern(value)})"
        case "expect_value":
            return f"expect({loc}).to_have_value({str(value)!r})"
        case "expect_count":
            return f"expect({loc.removesuffix('.first')}).to_have_count({int(value)})"
    return f"# LeanQA smart step with no Playwright equivalent: {_comment(step.label())}"


def to_pytest(scenarios: list[Scenario], base_url: str) -> str:
    """One test function per scenario. Smart steps (crawl, audits, ...) are kept as comments."""
    lines = [
        '"""Exported from LeanQA. Run with: pip install pytest-playwright && pytest"""',
        "import re", "", "from playwright.sync_api import Page, expect", "",
        f"BASE_URL = {base_url.rstrip('/')!r}", "",
    ]
    used: set[str] = set()
    for scenario in scenarios:
        name = re.sub(r"\W+", "_", scenario.name, flags=re.ASCII).strip("_").lower() or "scenario"
        name = name if name[0].isalpha() else f"s_{name}"
        while name in used:
            name += "_2"
        used.add(name)
        lines += ["", f"def test_{name}(page: Page) -> None:", f"    # {_comment(scenario.name)}"]
        if scenario.viewport != "desktop":
            lines.append(f"    page.set_viewport_size({VIEWPORTS[scenario.viewport]!r})")
        body = [_line(step) for step in [*scenario.run_steps, *scenario.teardown]]
        if all(line.startswith("#") for line in body):
            body.append("pass")
        lines += [f"    {line}" for line in body]
    return "\n".join(lines) + "\n"
