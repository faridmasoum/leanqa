"""Round 22: the html audit (leanqa.engine.checks.html) reads the markup as the server sent it."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from leanqa import project_settings
from leanqa.core import LeanQA
from leanqa.engine.checks import html as html_checks
from leanqa.engine.checks import page as page_checks
from leanqa.scenarios import scope
from leanqa.scenarios.model import AUDITS, Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round22" / "quality_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round22_quality_server", FIXTURE)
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


async def run(core: LeanQA, base: str, text: str, settings: dict | None = None, **options) -> dict:
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": settings or QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(text)], **options)
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


def audit_pages(*paths: str) -> str:
    steps = "".join(f"  - goto: {p}\n  - audit: [html]\n" for p in paths)
    return f"name: Audit\nsteps:\n{steps}"


def rules(source: str, content_type: str = "text/html") -> set[str]:
    return {f.rule for f in html_checks.check_html(source, content_type)}


PAGE = '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>t</title></head><body>{}</body></html>'


# --- the rules on markup alone (no browser) ----------------------------------------------------------------------
def test_a_well_formed_page_with_every_optional_end_tag_left_out_is_clean(site):
    assert rules(site[0].CLEAN_HTML) == set()


@pytest.mark.parametrize("body", [
    "<p>one<p>two",
    "<ul><li>a<li>b</ul>",
    "<dl><dt>a<dd>b<dt>c<dd>d</dl>",
    "<table><thead><tr><th>a<tbody><tr><td>b<tfoot><tr><td>c</table>",
    "<select><optgroup label=x><option>a<option>b<optgroup label=y><option>c</select>",
    "<ruby>a<rt>b<rp>c</ruby>",
    "<br><hr><img src=x alt=''><input><wbr>",
    "<svg><g><path d='M0 0'/><circle r='1'/></g></svg>",
    "<math><mi>x</mi><mspace/></math>",
    "<p><b><i>nested properly</i></b></p>",
    "<script>if (a < b && '</div>') {}</script><style>a > b {}</style>",
    "<div><!-- <b> --></div>",
])
def test_markup_the_specification_allows_files_nothing(body):
    assert rules(PAGE.format(body)) == set(), body


def test_duplicate_ids_are_named_with_their_lines_and_a_template_does_not_count():
    found = html_checks.check_html(PAGE.format('<p id="a"></p>\n<p id="b"></p><p id="a"></p><p id="a"></p>'))
    assert [f.rule for f in found] == ["ids"]
    assert found[0].total == 1 and 'id="a" is used 3 times' in found[0].description
    assert rules(PAGE.format('<template><i id="a"></i></template><i id="a"></i>')) == set()
    assert rules(PAGE.format('<p id="a"></p><p id="A"></p><p id=""></p><p id=""></p>')) == set()


def test_doctype_lang_and_charset_are_each_a_rule():
    bare = "<html><head><title>t</title></head><body></body></html>"
    assert rules(bare) == {"doctype", "lang", "charset"}
    assert rules(bare.replace("<html>", '<!DOCTYPE HTML><html lang="en">'), "text/html; charset=UTF-8") == set()
    # a legacy doctype is still a doctype (it is not quirks mode), and an empty lang is no language
    legacy = '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01//EN" "http://www.w3.org/TR/html4/strict.dtd">'
    assert "doctype" not in rules(legacy + bare)
    assert "lang" in rules(PAGE.replace('lang="en"', 'lang="  "').format(""))
    assert "lang" in rules("<!doctype html><title>t</title><meta charset=utf-8><p>no html element")


def test_each_way_of_declaring_the_encoding_counts():
    base = '<!doctype html><html lang="en"><head>{}<title>t</title></head><body></body></html>'
    assert rules(base.format('<meta charset="utf-8">')) == set()
    assert rules(base.format('<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1">')) == set()
    assert rules(base.format("")) == {"charset"}
    assert rules(base.format(""), "text/html; charset=utf-8") == set()
    # an http-equiv Content-Type that names no charset declares nothing
    assert rules(base.format('<meta http-equiv="content-type" content="text/html">')) == {"charset"}
    assert rules(base.format('<meta name="description" content="charset=utf-8">')) == {"charset"}


def test_tags_closed_in_the_wrong_order_are_misnested_and_never_closed_ones_are_unclosed():
    crossed = html_checks.check_html(PAGE.format("<b><i>x</b></i>"))
    assert [f.rule for f in crossed] == ["nesting"]
    assert "</i> comes after the tag that closed it" in crossed[0].description
    left = html_checks.check_html(PAGE.format("<div><span>x</div>"))
    assert [f.rule for f in left] == ["unclosed"]
    assert "<span>" in left[0].description and "<div>" not in left[0].examples[0]
    # an element left open at the end of the document, inside p or li (optional) and outside them (not)
    assert rules(PAGE.format("<p><em>x")) == {"unclosed"}
    assert rules(PAGE.format("<ul><li><a href=x>x</ul>")) == {"unclosed"}
    assert rules(PAGE.format("<span>fine</span></div>")) == {"nesting"}
    assert rules(PAGE.format("<p>a</p></p>")) == {"nesting"}  # the second end tag closes nothing


def test_a_self_closing_slash_on_an_html_element_leaves_it_open_as_a_browser_does():
    assert rules(PAGE.format("<div/><p>after</p>")) == {"unclosed"}
    assert rules(PAGE.format("<svg><rect/></svg><svg/>")) == set()


def test_deprecated_elements_are_listed_once_with_their_lines():
    found = html_checks.check_html(PAGE.format("<center><font>a</font></center>\n<font>b</font><big>c</big>"))
    assert [f.rule for f in found] == ["deprecated"]
    assert found[0].total == 3 and "<font> (lines" in found[0].description
    assert rules(PAGE.format("<main><small>x</small><b>y</b><u>z</u></main>")) == set()


def test_examples_are_capped_and_the_count_is_kept():
    body = "".join(f'<i id="x{n}"></i><i id="x{n}"></i>' for n in range(9))
    found = html_checks.check_html(PAGE.format(body))[0]
    assert found.total == 9 and found.description.count("\n- ") == html_checks.MAX_EXAMPLES
    assert "(and 4 more)" in found.description


def test_every_title_and_severity_is_fixed_and_modest():
    assert {severity for _, severity in html_checks.RULES.values()} <= {"low", "info"}
    assert len({title for title, _ in html_checks.RULES.values()}) == len(html_checks.RULES)
    assert not any(ch.isdigit() for title, _ in html_checks.RULES.values() for ch in title)


# --- the audit on served pages -----------------------------------------------------------------------------------
async def test_each_broken_page_gets_its_one_rule_and_the_clean_one_none(core, site):
    _, base = site
    pages = {
        "/html/clean": set(), "/html/charset-http-equiv": set(), "/html/charset-header": set(),
        "/html/dup-ids": {"ids"}, "/html/no-doctype": {"doctype"}, "/html/no-lang": {"lang"},
        "/html/empty-lang": {"lang"}, "/html/no-charset": {"charset"}, "/html/misnested": {"nesting"},
        "/html/unclosed": {"unclosed"}, "/html/stray": {"nesting"}, "/html/self-closing-div": {"unclosed"},
        "/html/deprecated": {"deprecated"},
    }
    detail = await run(core, base, audit_pages(*pages))
    found: dict[str, list[str]] = {}
    for issue in detail["issues"]:
        if issue["kind"] == "html":
            found.setdefault(issue["url"].removeprefix(base), []).append(issue["details"]["rule"])
    for path, expected in pages.items():
        assert sorted(found.get(path, [])) == sorted(expected), (path, found.get(path))  # one issue per rule per page
    sample = next(i for i in detail["issues"] if i["url"].endswith("/html/dup-ids"))
    assert sample["title"] == "Duplicate id values in the HTML" and sample["severity"] == "low"
    assert 'id="main" is used 3 times' in sample["description"]
    assert not any(c.isdigit() for c in sample["title"])
    assert all(i["screenshot"] for i in detail["issues"] if i["kind"] == "html")  # every finding carries evidence


async def test_the_audit_reads_the_served_source_not_the_repaired_page(core, site):
    """The browser closes the span and ends the p itself; only the served source shows it."""
    _, base = site
    detail = await run(core, base, audit_pages("/html/unclosed"))
    issue = next(i for i in detail["issues"] if i["kind"] == "html")
    assert issue["details"]["rule"] == "unclosed" and "<span>" in issue["description"]


async def test_the_page_is_asked_for_with_get_only(core, site):
    module, base = site
    await run(core, base, audit_pages("/html/clean", "/html/dup-ids"))
    asked = [e for e in module.STATE["log"] if e["path"].startswith("/html/")]
    assert asked and {e["method"] for e in asked} == {"GET"}


async def test_the_same_finding_is_the_same_issue_from_run_to_run(core, site):
    _, base = site
    first = await run(core, base, audit_pages("/html/misnested"))
    second = await run(core, base, audit_pages("/html/misnested"))
    ids = [next(i for i in d["issues"] if i["kind"] == "html")["stable"] for d in (first, second)]
    assert ids[0] == ids[1]


async def test_the_audit_is_in_the_default_set_and_runs_without_naming_it(core, site):
    _, base = site
    assert "html" in page_checks.AUDIT_FUNCS and "html" in scope.PAGE_AUDITS and "html" in AUDITS
    assert "html" in scope.CHECKS and scope.suggest("markup") == "html"
    text = "name: Visit\nsteps:\n  - goto: /html/dup-ids\n"
    detail = await run(core, base, text, {"step_timeout_ms": 2500})
    assert any(i["kind"] == "html" and i["details"]["rule"] == "ids" for i in detail["issues"])
    # the project can still leave it out: the opt-out list is the setting `audits`
    detail = await run(core, base, text, {"step_timeout_ms": 2500, "audits": ["seo"]})
    assert not any(i["kind"] == "html" for i in detail["issues"])


async def test_the_missing_lang_is_left_to_the_accessibility_audit_when_it_ran(core, site):
    _, base = site
    text = "name: Both\nsteps:\n  - goto: /html/no-lang\n  - audit: [a11y, html]\n"
    detail = await run(core, base, text)
    assert not any(i["kind"] == "html" and i["details"]["rule"] == "lang" for i in detail["issues"])
    assert any(i["kind"] == "a11y" and "lang" in (i.get("rule") or i["title"]).lower() for i in detail["issues"])


def test_html_is_an_audit_a_project_can_name_and_the_mailbox_address_is_a_project_setting():
    assert "html" in project_settings.AUDIT_NAMES
    assert project_settings.clean({"audits": ["seo", "html"]}) == {"audits": ["seo", "html"]}
    assert project_settings.clean({"mailbox_url": "http://mail.internal:8025"}) == \
        {"mailbox_url": "http://mail.internal:8025"}
    assert project_settings.clean({"mailbox_url": ""}) == {"mailbox_url": None}  # empty puts it back to the default
    with pytest.raises(ValueError, match="unknown audits"):
        project_settings.clean({"audits": ["htmlx"]})
