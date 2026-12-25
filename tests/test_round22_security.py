"""Round 22: the security audit reads more headers, cookies, policies and third-party tags, and asks the project's own
host for files that must not be served."""

from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from leanqa.core import LeanQA
from leanqa.engine.checks import exposure
from leanqa.engine.checks import page as page_checks
from leanqa.engine.checks.page import (
    _no_sri_vendor,
    cookie_problems,
    cors_problems,
    csp_problems,
)
from leanqa.scenarios.model import Scenario

FIXTURE = Path(__file__).parent / "fixtures" / "round22" / "security_server.py"
QUIET = {"auto_audit": False, "step_timeout_ms": 2500}

FILE_TITLES = {
    "/.env": "The .env file is publicly readable",
    "/.git/config": "The .git/config file is publicly readable",
    "/.git/HEAD": "The .git/HEAD file is publicly readable",
    "/.DS_Store": "The .DS_Store file is publicly readable",
    "/server-status": "The server status page is publicly readable",
    "/phpinfo.php": "A phpinfo page is publicly readable",
    "/index.php.bak": "A backup of index.php is publicly readable",
    "/.env.bak": "A backup of the .env file is publicly readable",
}
RECOMMENDED = "Recommended security headers are not set"
NEW_TITLES = {
    RECOMMENDED, "Referrer-Policy sends the full address to other sites",
    "Content-Security-Policy has weak values",
    "CORS accepts any origin with credentials", "CORS allows every origin together with credentials",
    "Cookies do not set SameSite", "Cookies use SameSite=None without Secure",
    "Scripts or stylesheets from another origin have no integrity hash",
    "Links that open a new tab do not set rel=noopener", *FILE_TITLES.values(),
}


@pytest.fixture(scope="module")
def sites():
    spec = importlib.util.spec_from_file_location("round22_security_server", FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    servers = {name: module.make_server(0, name) for name in ("weak", "clean", "soft")}
    for httpd in servers.values():
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = {name: f"http://127.0.0.1:{httpd.server_address[1]}" for name, httpd in servers.items()}
    module.STATE["peers"] = {"weak": base["clean"], "clean": base["weak"], "soft": base["clean"]}
    yield module, base
    for httpd in servers.values():
        httpd.shutdown()


@pytest.fixture(autouse=True)
def fresh_state(sites):
    sites[0].reset()


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


@pytest.fixture
def public(monkeypatch):
    """The tested address counts as a deployed one: the core runs in this process, so the rules that a local address
    skips can be exercised against the local fixture."""
    monkeypatch.setattr(page_checks, "_local", lambda url: False)


async def audit_run(core: LeanQA, base: str, *paths: str) -> dict:
    steps = "".join(f"  - goto: {p}\n  - audit: [security]\n" for p in paths)
    project = await core.create_project(base_url=base, with_outline=False)
    core.update_project(project["id"], {"settings": QUIET})
    started = await core.start_run(project["id"], scenarios=[Scenario.from_yaml(f"name: Security\nsteps:\n{steps}")])
    await core.wait_run(started["id"], timeout=120)
    return core.run_detail(started["id"])


async def audit(core: LeanQA, base: str, *paths: str) -> list[dict]:
    return (await audit_run(core, base, *paths))["issues"]


def by_title(issues: list[dict]) -> dict[str, dict]:
    return {i["title"]: i for i in issues if i["kind"] == "security"}


# --- the weak site: every rule has a true positive -----------------------------------------------------------------
async def test_a_page_with_no_hardening_files_each_header_and_cookie_finding(core, sites, public):
    _, base = sites
    found = by_title(await audit(core, base["weak"], "/"))
    assert found["Referrer-Policy sends the full address to other sites"]["severity"] == "low"
    recommended = found[RECOMMENDED]
    assert recommended["severity"] == "info"  # no sign-in form on this page, so no opener-policy item
    assert recommended["details"]["missing"] == ["Permissions-Policy", "Cross-Origin-Resource-Policy"]
    assert "- Permissions-Policy:" in recommended["description"]
    assert "- Cross-Origin-Resource-Policy:" in recommended["description"]
    assert "Referrer-Policy:" not in recommended["description"]  # a value is set (a bad one)
    assert "Cross-Origin-Opener-Policy" not in recommended["description"]
    assert recommended["screenshot"]
    cookies = found["Cookies do not set SameSite"]
    assert cookies["severity"] == "low" and set(cookies["details"]["cookies"]) == {"sid", "theme"}, cookies["details"]
    assert cookies["details"]["session_cookies"] == ["sid"]
    none_open = found["Cookies use SameSite=None without Secure"]
    assert none_open["severity"] == "medium" and set(none_open["details"]["cookies"]) == {"ad_id", "auth_sid"}
    assert none_open["details"]["session_cookies"] == ["auth_sid"]


async def test_a_weak_policy_names_each_weak_value_and_files_one_issue(core, sites):
    _, base = sites
    issue = by_title(await audit(core, base["weak"], "/"))["Content-Security-Policy has weak values"]
    text = " | ".join(issue["details"]["problems"])
    assert issue["severity"] == "medium"
    assert "'unsafe-inline'" in text and "'unsafe-eval'" in text and "https:" in text and "default-src allows *" in text
    assert "object-src" not in text  # default-src is there, and it covers objects
    assert "base-uri" in text


async def test_a_cross_origin_script_and_stylesheet_without_integrity_and_a_new_tab_link_are_found(core, sites):
    _, base = sites
    found = by_title(await audit(core, base["weak"], "/"))
    sri = found["Scripts or stylesheets from another origin have no integrity hash"]
    assert sri["severity"] == "low"
    assert {f["tag"] for f in sri["details"]["files"]} == {"script", "link"}
    blank = found["Links that open a new tab do not set rel=noopener"]
    assert blank["severity"] == "low" and "Modern browsers" in blank["description"]
    assert [link["href"] for link in blank["details"]["links"]] == ["https://example.org/docs"]  # /about is the same site


async def test_a_sign_in_page_without_an_opener_policy_makes_the_recommended_headers_low(core, sites, public):
    _, base = sites
    issue = by_title(await audit(core, base["weak"], "/login"))[RECOMMENDED]
    assert issue["severity"] == "low"
    assert "- Cross-Origin-Opener-Policy:" in issue["description"] and "- Referrer-Policy:" in issue["description"]
    assert issue["details"]["missing"] == ["Referrer-Policy", "Permissions-Policy", "Cross-Origin-Opener-Policy",
                                           "Cross-Origin-Resource-Policy"]


async def test_the_recommended_headers_are_one_issue_for_the_origin_whatever_the_page(core, sites, public):
    _, base = sites
    issues = [i for i in await audit(core, base["weak"], "/", "/login", "/about") if i["title"] == RECOMMENDED]
    assert len(issues) == 1
    assert len(issues[0]["details"]["pages"]) == 3  # one issue, the three pages it was seen on


async def test_on_a_local_address_the_recommended_headers_are_logged_and_skipped_not_filed(core, sites):
    _, base = sites
    detail = await audit_run(core, base["weak"], "/login")
    assert RECOMMENDED not in by_title(detail["issues"])
    pages = detail["summary"]["coverage"]["pages"]
    deferred = {k: v for p in pages for k, v in p.get("deferred", {}).items()}
    assert "checked once the site is deployed" in deferred["security-recommended"]
    assert detail["summary"]["coverage"]["gaps"] == 0
    lines = [e.get("message", "") for e in core.db.run_events(detail["id"])]
    assert any("does not set" in ln and "Cross-Origin-Opener-Policy" in ln and "once the site is deployed" in ln
               for ln in lines)
    # what is wrong wherever it runs is still filed
    assert "Referrer-Policy sends the full address to other sites" not in by_title(detail["issues"])  # login has none
    home = by_title(await audit(core, base["weak"], "/"))
    assert home["Referrer-Policy sends the full address to other sites"]["severity"] == "low"


async def test_an_origin_that_is_asked_to_read_with_credentials_is_found_when_the_server_echoes_it(core, sites):
    _, base = sites
    found = by_title(await audit(core, base["weak"], "/cors/reflect"))
    assert found["CORS accepts any origin with credentials"]["severity"] == "medium"
    assert "https://example.invalid" in found["CORS accepts any origin with credentials"]["description"]
    assert "CORS allows every origin together with credentials" not in found


async def test_a_wildcard_with_credentials_is_found_from_the_page_itself(core, sites):
    _, base = sites
    found = by_title(await audit(core, base["weak"], "/cors/star"))
    assert found["CORS allows every origin together with credentials"]["severity"] == "low"


async def test_a_policy_set_in_a_meta_tag_counts_as_set(core, sites, public):
    _, base = sites
    meta = by_title(await audit(core, base["weak"], "/meta-referrer"))[RECOMMENDED]
    assert "Referrer-Policy" not in meta["details"]["missing"]
    sites[0].reset()
    about = by_title(await audit(core, base["weak"], "/about"))[RECOMMENDED]
    assert "Referrer-Policy" in about["details"]["missing"]


# --- the clean site: look-alikes that stay quiet -------------------------------------------------------------------
async def test_the_same_pages_done_properly_file_nothing(core, sites):
    _, base = sites
    issues = await audit(core, base["clean"], "/", "/login", "/about", "/cors/public")
    assert [i["title"] for i in issues if i["kind"] == "security"] == []


async def test_the_pages_done_properly_file_none_of_the_round_22_findings_on_a_public_address(core, sites, public):
    _, base = sites
    issues = await audit(core, base["clean"], "/", "/login", "/about", "/cors/public")
    assert {i["title"] for i in issues if i["kind"] == "security"} & NEW_TITLES == set()


# --- files that must not be served ---------------------------------------------------------------------------------
async def test_each_file_that_is_really_served_is_one_finding_with_no_secret_in_the_report(core, sites):
    module, base = sites
    issues = await audit(core, base["weak"], "/")
    found = by_title(issues)
    severities = {path: found[title]["severity"] for path, title in FILE_TITLES.items()}
    assert severities == {"/.env": "high", "/.env.bak": "high", "/index.php.bak": "high", "/.git/config": "medium",
                          "/server-status": "medium", "/phpinfo.php": "medium", "/.git/HEAD": "low",
                          "/.DS_Store": "low"}
    env = found[FILE_TITLES["/.env"]]["details"]
    assert env["variables"][:4] == ["APP_NAME", "APP_ENV", "DB_HOST", "DB_PASSWORD"]
    assert found[FILE_TITLES["/.git/config"]]["details"]["sections"] == ["core", 'remote "origin"']
    assert all(found[title]["screenshot"] for title in FILE_TITLES.values())  # every finding carries evidence
    everything = json.dumps(issues)
    for secret in (module.ENV_VALUE, module.GIT_VALUE, "db.internal", "deploy:"):
        assert secret not in everything, secret


async def test_a_site_that_answers_200_with_its_own_page_for_every_path_has_no_file_finding(core, sites):
    module, base = sites
    issues = await audit(core, base["soft"], "/")
    assert [i["title"] for i in issues if i["kind"] == "security"] == []
    asked = {e["path"]: e for e in module.requests_to("soft")}
    assert set(exposure_paths()) <= set(asked), asked  # every file was asked for, and 200 was not enough


async def test_the_clean_site_that_answers_404_has_no_file_finding_and_was_asked(core, sites):
    module, base = sites
    issues = await audit(core, base["clean"], "/")
    assert not {i["title"] for i in issues} & set(FILE_TITLES.values())
    assert set(exposure_paths()) <= {e["path"] for e in module.requests_to("clean")}


def exposure_paths() -> list[str]:
    return [t.path for t in exposure.TARGETS]


# --- what was sent -------------------------------------------------------------------------------------------------
async def test_every_probe_is_a_get_to_the_project_host_without_cookies_and_made_once(core, sites):
    module, base = sites
    await audit(core, base["weak"], "/", "/login", "/about")
    weak, clean = module.requests_to("weak"), module.requests_to("clean")
    netloc = urlsplit(base["weak"]).netloc
    assert {e["method"] for e in weak} == {"GET"}, weak
    assert {e["host"] for e in weak} == {netloc}
    for path in exposure_paths():
        assert [e["method"] for e in weak if e["path"] == path] == ["GET"], path  # once, though three pages were audited
    replays = [e for e in weak if e["origin"]]
    assert [(e["path"], e["origin"]) for e in replays] == [("/", "https://example.invalid")]
    sent = replays + [e for e in weak if e["path"] in exposure_paths()]
    assert [(e["path"], e["cookie"]) for e in sent if e["cookie"]] == []
    # the other site was only asked for what the page loads, never for a probed file
    assert {e["path"] for e in clean} <= {"/lib.js", "/lib.css"}, clean
    assert {e["method"] for e in clean} <= {"GET"}


async def test_a_page_on_another_host_is_not_probed(core, sites):
    module, base = sites
    await audit(core, base["weak"], f"{base['clean']}/about")
    clean = module.requests_to("clean")
    assert "/about" in {e["path"] for e in clean}  # the browser did open the page on the other host
    assert not [e for e in clean if e["origin"] or e["path"] in exposure_paths()]
    assert not [e for e in module.requests_to("weak") if e["path"] in exposure_paths()]  # and the probe did not go home


def test_the_prober_refuses_another_host_and_never_sends_a_write(sites):
    import asyncio

    class Ctx:
        def log(self, *args, **kwargs):
            pass

    prober = exposure.Prober(Ctx(), "http://127.0.0.1:9", client=None, plain=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        asyncio.run(prober.get("http://127.0.0.1:10/.env"))
    with pytest.raises(ValueError):
        asyncio.run(prober.get("http://example.invalid/.env"))
    assert prober.sent == []
    assert not [name for name in dir(prober) if name in ("post", "put", "patch", "delete", "request")]


# --- the pure rules: thresholds and look-alikes --------------------------------------------------------------------
def test_csp_values_each_have_a_severity_and_a_nonce_makes_unsafe_inline_harmless():
    strong = "default-src 'self'; script-src 'self' 'nonce-a1' 'unsafe-inline'; object-src 'none'; base-uri 'self'"
    assert csp_problems(strong) == []
    assert csp_problems("default-src 'self'; script-src 'self' 'strict-dynamic' 'unsafe-inline'; object-src 'none'; "
                        "base-uri 'none'") == []
    sha = "script-src 'self' 'sha256-abc' 'unsafe-inline'; object-src 'none'; base-uri 'self'"
    assert csp_problems(sha) == []
    inline = dict((text, sev) for sev, text in csp_problems("script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'"))
    assert list(inline.values()) == ["medium"]
    assert [s for s, _ in csp_problems("script-src 'self' 'unsafe-eval'; object-src 'none'; base-uri 'self'")] == ["low"]
    assert [s for s, _ in csp_problems("script-src *; object-src 'none'; base-uri 'self'")] == ["low"]
    assert [s for s, _ in csp_problems("default-src 'self' http:; object-src 'none'; base-uri 'self'")] == ["low"]
    assert csp_problems("script-src 'self' *.example.com; object-src 'none'; base-uri 'self'") == []  # not a bare *
    gaps = csp_problems("script-src 'self'")
    assert [s for s, _ in gaps] == ["info", "info"] and "object-src" in gaps[0][1] and "base-uri" in gaps[1][1]
    assert csp_problems("default-src 'self'; base-uri 'self'") == []  # default-src covers object-src
    assert csp_problems("img-src 'self'; object-src 'none'; base-uri 'self'")[0][0] == "low"  # nothing limits script


def test_cookie_rules_skip_a_removed_cookie_and_rank_a_session_cookie_apart():
    found = cookie_problems([
        "sid=1; Path=/", "theme=dark; SameSite=Lax", "ad=1; SameSite=None", "jwt_x=2; SameSite=None; Secure",
        "old=; Max-Age=0", "gone=1; Expires=Thu, 01 Jan 1970 00:00:00 GMT", "pref=1; samesite=none",
    ])
    assert found["no_samesite"] == [("sid", True)]
    assert found["none_insecure"] == [("ad", False), ("pref", False)]


def test_cors_rules_need_credentials_and_an_echoed_origin():
    sent = "https://example.invalid"
    assert cors_problems({"access-control-allow-origin": "*", "access-control-allow-credentials": "true"}) == {
        "wildcard": "Access-Control-Allow-Origin is * and Access-Control-Allow-Credentials is true"}
    assert list(cors_problems({"access-control-allow-origin": sent, "access-control-allow-credentials": "true"},
                              sent)) == ["reflect"]
    assert cors_problems({"access-control-allow-origin": "*"}, sent) == {}  # a public wildcard
    assert cors_problems({"access-control-allow-origin": sent}, sent) == {}  # echoed, but no credentials
    assert cors_problems({"access-control-allow-origin": "https://app.example.test",
                          "access-control-allow-credentials": "true"}, sent) == {}  # an allow-list


def test_vendors_that_forbid_pinning_are_not_asked_for_an_integrity_hash():
    assert _no_sri_vendor("https://www.googletagmanager.com/gtag/js?id=G-1")
    assert _no_sri_vendor("https://js.stripe.com/v3/")
    assert _no_sri_vendor("https://www.google.com/recaptcha/api.js")
    assert not _no_sri_vendor("https://www.google.com/maps/api.js")
    assert not _no_sri_vendor("https://cdn.example.com/lib.js")


def test_a_file_must_look_like_the_file_not_only_answer_200():
    page = b"<!doctype html><html><body><p>DB_HOST=x</p><p>APP_ENV=y</p><p>A_B=z</p></body></html>"
    assert exposure._env_file(page) is None
    assert exposure._env_file(b"Not found\nstatus=missing\n") is None
    assert exposure._env_file(b"A=1\nB=2\n") is None  # two lines are not a settings file
    assert exposure._env_file(b"# comment\nA=1\nB=2\nC=3\n")["variable_count"] == 3
    assert exposure._git_config(b"[core]\n\tbare = false\n")["sections"] == ["core"]
    assert exposure._git_config(b"<html>[core] is a section</html>") is None
    assert exposure._git_head(b"ref: refs/heads/main\n") == {"ref": "refs/heads/main"}
    assert exposure._git_head(b"Welcome ref: refs/x") is None
    assert exposure._php_source(b"<?php echo 1;") == {"bytes": 13}
    assert exposure._php_source(b"<pre>&lt;?php echo 1;</pre>") is None
    assert exposure._phpinfo(b"<title>phpinfo()</title> PHP Version 8") == {}
    assert exposure._phpinfo(b"<p>Use phpinfo() to see the version</p>") is None
    assert exposure._server_status(b"<h1>Apache Server Status for host</h1>") == {}
    assert exposure._server_status(b"<h1>Server status</h1>") is None
