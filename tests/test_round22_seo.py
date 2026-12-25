"""Round 22: the SEO audit looks at canonical links, indexing, social cards, language alternates, structured data,
robots.txt and the sitemap (the four basic checks keep their titles)."""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import Any

import pytest

from leanqa.core import LeanQA
from leanqa.engine.checks import page as page_checks
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round22" / "quality_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}

CANONICAL_MISSING = "Page has no canonical link"
CANONICAL_MANY = "Page has more than one canonical link"
CANONICAL_HOST = "Canonical link points to another host"
NOINDEX_LINKED = "Page linked from the navigation is marked noindex"
OG_MISSING = "Open Graph tags are missing"
HREFLANG_INVALID = "hreflang values are not valid language tags"
HREFLANG_SELF = "hreflang list does not include the page itself"
JSON_LD = "Structured data (JSON-LD) is not valid JSON"
ROBOTS_MISSING = "robots.txt is missing"
ROBOTS_BLOCKS = "robots.txt blocks the whole site"
SITEMAP_MISSING = "sitemap.xml is missing"
SITEMAP_BROKEN = "The declared sitemap cannot be read"
BASIC = {"Page has no title", "Page has no meta description", "No viewport meta tag",
         "Page has no main heading (h1)"}


@pytest.fixture(scope="module")
def site():
    spec = importlib.util.spec_from_file_location("round22_quality_server_seo", FIXTURE)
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
def public(monkeypatch):
    """The tested address counts as a deployed one (the core runs in this process): the rules a local address
    skips can then be exercised against the local fixture."""
    monkeypatch.setattr(page_checks, "_local", lambda url: False)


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


def titles(issues: dict[str, dict[str, Any]]) -> set[str]:
    return set(issues) - BASIC


async def audit_run(core, site, mode: str, *paths: str) -> dict:
    module, base = site
    module.STATE["site"] = mode
    steps = "".join(f"  - goto: {p}\n  - audit: [seo]\n" for p in paths)
    return await run(core, base, f"name: Audit\nsteps:\n{steps}")


async def audit(core, site, mode: str, *paths: str) -> dict[str, dict[str, Any]]:
    detail = await audit_run(core, site, mode, *paths)
    return {i["title"]: i for i in detail["issues"] if i["kind"] == "seo"}


# --- pure rules --------------------------------------------------------------------------------------------------
def test_robots_rules_read_the_group_for_every_crawler():
    blocks = page_checks.robots_rules
    assert blocks("User-agent: *\nDisallow: /")[0] is True
    assert blocks("# all closed\nUSER-AGENT: *\nDISALLOW: /   # for now")[0] is True
    assert blocks("User-agent: *\nUser-agent: Googlebot\nDisallow: /")[0] is True
    assert blocks("User-agent: BadBot\nDisallow: /\n\nUser-agent: *\nDisallow:")[0] is False
    assert blocks("User-agent: *\nDisallow: /admin/")[0] is False
    assert blocks("User-agent: *\nDisallow:")[0] is False
    assert blocks("User-agent: *\nDisallow: /\nAllow: /")[0] is False
    assert blocks("User-agent: Googlebot\nDisallow: /")[0] is False
    assert blocks("")[0] is False
    # a rule after a new group starts belongs to the new group
    assert blocks("User-agent: *\nDisallow: /a\nUser-agent: Bot\nDisallow: /")[0] is False
    assert blocks("User-agent: *\nDisallow: /a\nSitemap: https://x.test/s.xml\nDisallow: /b")[1] == ["https://x.test/s.xml"]


def test_a_sitemap_is_xml_with_a_urlset_or_a_sitemapindex_root():
    problem = page_checks.sitemap_problem
    urlset = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'
    assert problem(urlset) == ""
    assert problem("\ufeff\n" + urlset) == ""
    assert problem('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap/></sitemapindex>') == ""
    assert "not XML" in problem("Not found")
    assert "an HTML page" in problem("<!doctype html><html></html>", "text/html")
    assert "well-formed" in problem("<urlset><url></urlset>")
    assert "<rss>" in problem("<rss><channel/></rss>")
    assert "entities" in problem('<!DOCTYPE urlset [<!ENTITY a "b">]><urlset>&a;</urlset>')
    assert problem("") != ""


def test_hreflang_values_are_language_tags_by_shape():
    valid = ["en", "en-GB", "fr-CA", "zh-Hant", "zh-Hant-TW", "es-419", "x-default", "EN-us", "fil"]
    invalid = ["en_US", "english", "", "e", "en-", "en-GBR", "x-defaults", "12", "en-US-x"]
    assert all(page_checks.HREFLANG.match(v) for v in valid)
    assert not any(page_checks.HREFLANG.match(v) for v in invalid)


def test_a_local_address_makes_indexing_findings_info_and_a_public_one_keeps_them():
    assert page_checks._seo_severity("http://127.0.0.1:8000/", "medium") == "info"
    assert page_checks._seo_severity("http://localhost/x", "low") == "info"
    assert page_checks._seo_severity("https://www.example.org/", "medium") == "medium"
    assert page_checks._seo_severity("https://www.example.org/", "low") == "low"
    assert (page_checks.SEO_MEDIUM, page_checks.SEO_LOW, page_checks.SEO_INFO) == ("medium", "low", "info")


# --- canonical, social cards, alternates and structured data -----------------------------------------------------
async def test_a_page_that_is_complete_files_none_of_the_new_findings(core, site):
    found = await audit(core, site, "ok", "/seo/good", "/seo/relative-canonical")
    assert titles(found) == set(), titles(found)


async def test_a_missing_canonical_is_one_site_finding_and_noindex_pages_are_exempt(core, site, public):
    found = await audit(core, site, "ok", "/seo/no-canonical", "/seo/noindex-orphan")
    assert titles(found) == {CANONICAL_MISSING}
    issue = found[CANONICAL_MISSING]
    assert issue["severity"] == "low" and issue["screenshot"]
    assert issue["url"].endswith("/seo/no-canonical")


async def test_two_canonical_links_and_a_canonical_on_another_host_are_findings(core, site):
    found = await audit(core, site, "ok", "/seo/two-canonicals", "/seo/other-host")
    assert titles(found) == {CANONICAL_MANY, CANONICAL_HOST}
    assert "/seo/other" in found[CANONICAL_MANY]["description"]
    assert found[CANONICAL_HOST]["details"]["canonical_host"] == "www.example.org"
    assert found[CANONICAL_HOST]["severity"] == "info" and found[CANONICAL_MANY]["severity"] == "low"


async def test_open_graph_names_what_is_missing_and_a_complete_page_is_clean(core, site, public):
    found = await audit(core, site, "ok", "/seo/part-og")
    assert titles(found) == {OG_MISSING}
    assert found[OG_MISSING]["details"]["missing"] == ["og:description", "og:image"]
    assert found[OG_MISSING]["severity"] == "low" and found[OG_MISSING]["screenshot"]
    assert found[OG_MISSING]["details"]["origin"] == "own"
    bare = await audit(core, site, "ok", "/seo/no-og")
    assert bare[OG_MISSING]["details"]["missing"] == ["og:title", "og:description", "og:image"]


async def test_hreflang_values_and_the_self_reference_are_judged_apart(core, site):
    bad = await audit(core, site, "ok", "/seo/bad-hreflang")
    assert titles(bad) == {HREFLANG_INVALID}  # it does list itself: only the values are wrong
    assert bad[HREFLANG_INVALID]["details"]["invalid"] == ["en_US", "english"]
    assert bad[HREFLANG_INVALID]["severity"] == "low"
    other = await audit(core, site, "ok", "/seo/no-self")
    assert titles(other) == {HREFLANG_SELF}  # valid tags, but the page is not among them


async def test_json_ld_that_does_not_parse_is_filed_and_a_valid_block_beside_it_is_not(core, site):
    found = await audit(core, site, "ok", "/seo/bad-jsonld")
    assert titles(found) == {JSON_LD}
    assert found[JSON_LD]["details"]["errors"] and "1 of 2" in found[JSON_LD]["description"]


# --- noindex on a page the navigation links to -------------------------------------------------------------------
async def test_a_noindex_page_in_the_navigation_is_info_whichever_page_is_audited_first(core, site):
    for order in (("/seo/good", "/seo/noindex"), ("/seo/noindex", "/seo/good")):
        site[0].reset()
        found = await audit(core, site, "ok", *order)
        assert titles(found) == {NOINDEX_LINKED}, (order, titles(found))
        issue = found[NOINDEX_LINKED]
        assert issue["severity"] == "info" and issue["url"].endswith("/seo/noindex")
        assert issue["details"]["linked_from"] and issue["details"]["linked_from"][0].endswith("/seo/good")


async def test_a_noindex_page_only_an_article_links_to_is_not_in_the_navigation(core, site):
    found = await audit(core, site, "ok", "/seo/links-orphan", "/seo/noindex-orphan")
    assert titles(found) == set()


async def test_a_noindex_page_that_only_links_to_itself_in_the_navigation_is_not_filed(core, site):
    found = await audit(core, site, "ok", "/seo/noindex")
    assert titles(found) == set()


# --- a local address is not indexed: the four rules that only matter once deployed are logged, not filed ----------
LOCAL_RULES = {
    "seo-robots-txt-is-missing": ROBOTS_MISSING, "seo-sitemap-xml-is-missing": SITEMAP_MISSING,
    "seo-page-has-no-canonical-link": CANONICAL_MISSING, "seo-open-graph-tags-are-missing": OG_MISSING,
}


async def test_on_a_local_address_four_rules_are_logged_and_recorded_as_skipped_not_filed(core, site):
    detail = await audit_run(core, site, "missing", "/seo/no-canonical", "/seo/part-og")
    assert titles({i["title"]: i for i in detail["issues"] if i["kind"] == "seo"}) == set()
    coverage = detail["summary"]["coverage"]
    deferred = {k: v for p in coverage["pages"] for k, v in p.get("deferred", {}).items()}
    assert set(LOCAL_RULES) <= set(deferred), deferred
    assert all("checked once the site is deployed" in deferred[k] for k in LOCAL_RULES)
    assert coverage["gaps"] == 0  # a rule left for the deployed site is listed, but the audit itself ran
    lines = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    for title in LOCAL_RULES.values():
        assert sum(1 for ln in lines if ln.startswith("seo:") and title in ln and "not filed" in ln) == 1, title


async def test_the_local_rule_is_not_logged_for_a_page_that_has_what_it_asks_for(core, site):
    detail = await audit_run(core, site, "ok", "/seo/good")
    lines = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert not [ln for ln in lines if "not filed on a local address" in ln]


# --- robots.txt and the sitemap ----------------------------------------------------------------------------------
async def test_a_site_with_both_files_is_clean_and_each_is_read_once_per_run_with_get(core, site):
    found = await audit(core, site, "ok", "/seo/good", "/seo/relative-canonical", "/seo/links-orphan")
    assert titles(found) == set()
    assert site[0].site_requests() == ["/robots.txt", "/sitemap.xml"]
    assert {e["method"] for e in site[0].STATE["log"]} == {"GET"}


async def test_no_robots_and_no_sitemap_are_two_info_notices(core, site, public):
    found = await audit(core, site, "missing", "/seo/good")
    assert titles(found) == {ROBOTS_MISSING, SITEMAP_MISSING}
    assert {found[t]["severity"] for t in titles(found)} == {"info"}
    assert all(found[t]["screenshot"] for t in titles(found))  # site-file findings carry the page they came from


async def test_an_app_that_answers_every_path_with_its_front_page_has_no_robots_file(core, site, public):
    found = await audit(core, site, "spa", "/seo/good")
    assert titles(found) == {ROBOTS_MISSING, SITEMAP_MISSING}


async def test_disallow_everything_for_every_agent_is_a_finding_and_its_look_alikes_are_not(core, site):
    found = await audit(core, site, "block_all", "/seo/good")
    assert titles(found) == {ROBOTS_BLOCKS}
    assert "Disallow: /" in found[ROBOTS_BLOCKS]["details"]["excerpt"]
    for mode in ("block_all_allowed", "block_one_agent", "block_a_folder"):
        site[0].reset()
        assert titles(await audit(core, site, mode, "/seo/good")) == set(), mode


@pytest.mark.parametrize("mode, reason", [
    ("sitemap_404", "answered 404"), ("sitemap_html", "not XML"), ("sitemap_bad_xml", "well-formed"),
    ("sitemap_wrong_root", "<rss>"),
])
async def test_a_declared_sitemap_that_cannot_be_read_is_a_finding(core, site, mode, reason):
    found = await audit(core, site, mode, "/seo/good")
    assert titles(found) == {SITEMAP_BROKEN}
    assert reason in found[SITEMAP_BROKEN]["description"] and "/sitemaps/main.xml" in found[SITEMAP_BROKEN]["description"]


async def test_a_sitemap_at_the_default_address_needs_no_declaration_and_none_is_an_info_notice(core, site, public):
    assert titles(await audit(core, site, "sitemap_default_only", "/seo/good")) == set()
    site[0].reset()
    found = await audit(core, site, "no_sitemap", "/seo/good")
    assert titles(found) == {SITEMAP_MISSING}
    assert found[SITEMAP_MISSING]["severity"] == "info"


async def test_a_sitemap_on_another_host_is_not_requested(core, site):
    found = await audit(core, site, "sitemap_other_host", "/seo/good")
    assert titles(found) == set()  # the default address holds a good sitemap
    assert site[0].site_requests() == ["/robots.txt", "/sitemap.xml"]  # the default address, never the other host


# --- what stayed the same ----------------------------------------------------------------------------------------
async def test_the_four_basic_checks_keep_their_titles(core, site):
    found = await audit(core, site, "ok", "/seo/bare")
    assert BASIC <= set(found)
    assert found["Page has no title"]["severity"] == "medium" and found["No viewport meta tag"]["severity"] == "medium"
    assert found["Page has no meta description"]["severity"] == "low"


def test_get_coverage_names_what_was_left_for_the_deployed_site():
    from leanqa.mcp.server import coverage_text

    summary = {"coverage": {"pages": [{"url": "http://127.0.0.1:9/", "done": ["seo"],
                                       "deferred": {"seo-robots-txt-is-missing": "a local address is not indexed"}}]}}
    text = coverage_text(summary)
    assert "left for the deployed site: seo-robots-txt-is-missing: a local address is not indexed" in text
    assert "left for the deployed site" not in coverage_text(summary, only_gaps=True)  # not a gap
