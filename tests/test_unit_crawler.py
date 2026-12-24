"""Direct tests of engine.crawler: link filters, page ordering, limits, the sign-in decisions and the crawl loop
itself (driven by a fake site, so no browser is needed)."""

from __future__ import annotations

from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest

from leanqa import projectfile
from leanqa.engine import crawler, js
from leanqa.engine.context import RunContext, url_key

BASE = "http://127.0.0.1:9"


def make_ctx(settings, db, *, spec=None, project_settings=None, options=None, base=BASE):
    events: list[dict] = []
    ctx = RunContext(run_id="r1", project={"id": "p1", "base_url": base, "settings": project_settings or {}},
                     settings=settings, db=db, emit=events.append, ask_permission=None,  # type: ignore[arg-type]
                     options=options or {})
    ctx.spec = spec
    ctx.events_seen = events  # type: ignore[attr-defined]
    return ctx


def roles_spec(*names: str, audits: dict | None = None, login_urls: dict | None = None):
    roles = {n: {"identifier_env": f"QA_{n.upper()}_USER", **({"login_url": login_urls[n]} if login_urls and n in login_urls else {})}
             for n in names}
    data: dict[str, Any] = {"signin": {"roles": roles}}
    if audits:
        data["audits"] = audits
    return projectfile.parse(data)


# --- small pure helpers ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("message", [
    "Target page, context or browser has been closed",
    "Page.goto: Target closed",
    "browser has been closed\nCall log: navigating",
])
def test_a_closed_page_or_browser_error_is_recognised(message):
    assert crawler.is_closed_error(Exception(message)) is True


@pytest.mark.parametrize("message", ["net::ERR_CONNECTION_REFUSED", "Timeout 30000ms exceeded", ""])
def test_other_navigation_errors_are_not_taken_for_a_closed_browser(message):
    assert crawler.is_closed_error(Exception(message)) is False


@pytest.mark.parametrize("url", [
    "http://x.test/logout", "http://x.test/auth/sign-out", "http://x.test/log_out?next=/", "http://x.test/Log Out",
    "http://x.test/items/42/delete", "http://x.test/items/remove", "http://x.test/session/destroy",
    "http://x.test/files/report.pdf", "http://x.test/files/report.PDF?download=1", "http://x.test/a/b.zip",
    "http://x.test/data.json", "http://x.test/sitemap.xml", "http://x.test/site.webmanifest", "http://x.test/app.js?v=3",
    "http://x.test/photo.jpeg", "http://x.test/photo.webp", "http://x.test/calendar.ics",
])
def test_links_that_end_a_session_delete_or_download_a_file_are_skipped(url):
    assert crawler.SKIP_LINK.search(url) is not None


@pytest.mark.parametrize("url", [
    "http://x.test/", "http://x.test/products/42", "http://x.test/blog/how-to-write", "http://x.test/pdfs",
    "http://x.test/docs/json-guide", "http://x.test/about.html", "http://x.test/js/overview",
])
def test_ordinary_pages_are_not_skipped_by_the_link_filter(url):
    assert crawler.SKIP_LINK.search(url) is None


def test_an_article_about_logging_out_is_still_a_page_to_crawl():
    # safety.unsafe_url deliberately treats "/blog/how-to-log-out" as safe (an article slug, not an action)
    assert crawler.SKIP_LINK.search("http://x.test/blog/how-to-log-out-of-your-account") is None


@pytest.mark.parametrize("path", ["/login", "/Sign-In", "/signin", "/auth", "/wp-login.php", "/account/login",
                                  "/users/sign_in", "/shop/login?next=/"])
def test_sign_in_paths_are_recognised_by_the_crawlers_own_pattern(path):
    assert crawler.SIGNIN_PATH.search(path) is not None


@pytest.mark.parametrize("path", ["/authors", "/blog", "/loginfo", "/", "/plugin"])
def test_pages_that_only_contain_a_sign_in_word_are_not_sign_in_paths(path):
    assert crawler.SIGNIN_PATH.search(path) is None


def test_the_origin_of_an_address_is_its_scheme_and_host_with_port():
    assert crawler._origin("https://App.Example.com:8443/a/b?x=1#top") == "https://App.Example.com:8443"
    assert crawler._origin("http://127.0.0.1:9/") == "http://127.0.0.1:9"


def test_the_sign_in_page_has_one_key_whatever_query_it_was_opened_with():
    plain = crawler.signin_key("http://127.0.0.1:9/login")
    assert crawler.signin_key("http://127.0.0.1:9/login?redirect_to=%2Fadmin") == plain
    assert crawler.signin_key("http://127.0.0.1:9/login/?reauth=1#form") == plain
    assert plain == "http://127.0.0.1:9/login"
    assert crawler.signin_key("http://127.0.0.1:9/other") != plain


def test_the_start_page_is_a_sign_in_page_when_its_path_says_so(settings, db):
    ctx = make_ctx(settings, db)
    assert crawler.is_signin_page(ctx, f"{BASE}/wp-login.php?reauth=1") is True
    assert crawler.is_signin_page(ctx, f"{BASE}/account/dashboard") is False


def test_a_login_url_declared_for_a_role_makes_that_path_a_sign_in_page(settings, db):
    spec = roles_spec("admin", login_urls={"admin": "/staff/enter"})
    ctx = make_ctx(settings, db, spec=spec)
    assert crawler.is_signin_page(ctx, f"{BASE}/staff/enter?x=1") is True
    assert crawler.is_signin_page(ctx, f"{BASE}/staff") is False


def test_a_role_without_a_login_url_adds_no_sign_in_path(settings, db):
    ctx = make_ctx(settings, db, spec=roles_spec("admin"))
    assert crawler.is_signin_page(ctx, f"{BASE}/") is False


def test_routes_belong_to_the_first_declared_role_unless_an_owner_is_named(settings, db):
    assert crawler._owner_role(make_ctx(settings, db)) == ""
    assert crawler._owner_role(make_ctx(settings, db, spec=projectfile.parse({}))) == ""
    assert crawler._owner_role(make_ctx(settings, db, spec=roles_spec("admin", "editor"))) == "admin"
    owned = roles_spec("admin", "editor", audits={"api_access": {"owner": "editor"}})
    assert crawler._owner_role(make_ctx(settings, db, spec=owned)) == "editor"
    switched_off = roles_spec("admin", "editor", audits={"api_access": False})
    assert crawler._owner_role(make_ctx(settings, db, spec=switched_off)) == "admin"


# --- the readable start of an error page --------------------------------------------------------------------------
def test_an_error_page_excerpt_drops_tags_scripts_and_styles():
    body = ("<html><head><style>body{color:red}</style><script>var secret = 1;</script></head>"
            "<body><h1>Server Error</h1><p>KeyError: 'x'</p></body></html>")
    assert crawler._body_excerpt(body) == "Server Error\nKeyError: 'x'"


def test_an_error_page_excerpt_decodes_entities_once_and_in_the_right_order():
    assert crawler._body_excerpt("<p>a &lt; b &amp;&amp; c &gt; d &quot;q&quot; it&#39;s&nbsp;ok</p>") == \
        'a < b && c > d "q" it\'s ok'
    assert crawler._body_excerpt("<p>&amp;lt;b&amp;gt;</p>") == "&lt;b&gt;"


def test_an_error_page_excerpt_collapses_blank_lines_and_runs_of_spaces():
    assert crawler._body_excerpt("<div>  one   two\t three </div>\n\n\n<div>   </div><div>four</div>") == \
        "one two three\nfour"


def test_an_error_page_excerpt_keeps_at_most_twelve_lines():
    body = "".join(f"<p>line {n}</p>" for n in range(30))
    excerpt = crawler._body_excerpt(body)
    assert excerpt.splitlines() == [f"line {n}" for n in range(crawler.BODY_LINES)]


def test_an_error_page_excerpt_is_cut_at_twelve_hundred_characters():
    assert len(crawler._body_excerpt("x" * 5000)) == 1200


@pytest.mark.parametrize("body", ["", None, "<script>only()</script>", "<p>   </p>"])
def test_an_error_page_with_no_readable_text_gives_an_empty_excerpt(body):
    assert crawler._body_excerpt(body) == ""


# --- which queued page is opened next --------------------------------------------------------------------------------
def test_the_oldest_page_is_next_when_the_open_page_links_to_none_of_them():
    queue = deque([("http://x.test/a", 1), ("http://x.test/b", 2)])
    assert crawler._next(queue, set(), 10) == ("http://x.test/a", 1)
    assert list(queue) == [("http://x.test/b", 2)]


def test_a_page_linked_from_the_open_page_goes_before_older_queued_pages():
    queue = deque([("http://x.test/a", 1), ("http://x.test/b", 2), ("http://x.test/c", 3)])
    assert crawler._next(queue, {url_key("http://x.test/b/")}, 10) == ("http://x.test/b", 2)
    assert list(queue) == [("http://x.test/a", 1), ("http://x.test/c", 3)]


def test_only_pages_the_page_limit_will_reach_are_reordered():
    queue = deque([("http://x.test/a", 1), ("http://x.test/b", 1), ("http://x.test/c", 1)])
    here = {url_key("http://x.test/c")}
    assert crawler._next(queue, here, 2) == ("http://x.test/a", 1)  # c is third, the budget is two
    assert crawler._next(deque([("http://x.test/a", 1), ("http://x.test/c", 1)]), here, 2) == ("http://x.test/c", 1)


def test_the_first_linked_page_in_queue_order_is_chosen_among_several():
    queue = deque([("http://x.test/a", 1), ("http://x.test/b", 1), ("http://x.test/c", 1)])
    here = {url_key("http://x.test/c"), url_key("http://x.test/b")}
    assert crawler._next(queue, here, 10) == ("http://x.test/b", 1)


# --- same landing ------------------------------------------------------------------------------------------------
def test_four_addresses_ending_on_the_sign_in_page_while_signed_out_is_an_info_note(settings, db):
    ctx = make_ctx(settings, db)
    landing = f"{BASE}/login"
    crawler._note_same_landing(ctx, landing, f"{BASE}/login?redirect_to=%2Fa")
    notice = ctx.notices[f"same-landing|{landing}|"]
    assert notice["level"] == "info"
    assert notice["title"] == "4+ addresses sent a visitor who is not signed in to /login"
    assert "so it is not a problem" in notice["detail"]


def test_many_addresses_ending_on_an_ordinary_page_need_attention(settings, db):
    ctx = make_ctx(settings, db)
    landing = f"{BASE}/home"
    crawler._note_same_landing(ctx, landing, landing)
    notice = ctx.notices[f"same-landing|{landing}"]
    assert notice["level"] == "attention"
    assert notice["title"] == "Many addresses end on the same page: /home"
    assert "even though LeanQA signed in" not in notice["detail"]
    assert notice["url"] == landing


def test_a_role_that_is_not_the_owner_sent_to_sign_in_is_expected(settings, db):
    ctx = make_ctx(settings, db, spec=roles_spec("admin", "editor"))
    ctx.signed_in, ctx.role = True, "editor"
    landing = f"{BASE}/login"
    crawler._note_same_landing(ctx, landing, landing)
    notice = ctx.notices[f"same-landing|{landing}|editor"]
    assert notice["level"] == "info"
    assert notice["title"] == "4+ addresses sent the role “editor” to /login"


def test_the_owner_role_sent_to_sign_in_after_signing_in_is_a_problem(settings, db):
    ctx = make_ctx(settings, db, spec=roles_spec("admin", "editor"))
    ctx.signed_in, ctx.role = True, "admin"
    landing = f"{BASE}/login"
    crawler._note_same_landing(ctx, landing, landing)
    notice = ctx.notices[f"same-landing|{landing}"]
    assert notice["level"] == "attention"
    assert "even though LeanQA signed in as “admin”" in notice["detail"]


# --- settle and the other page helpers (fake page) ---------------------------------------------------------------------
class WaitingPage:
    def __init__(self, fail: bool = False):
        self.waited: list[tuple[str, int]] = []
        self.fail = fail

    async def wait_for_load_state(self, state: str, timeout: int) -> None:
        self.waited.append((state, timeout))
        if self.fail:
            raise TimeoutError("polling app")


async def test_settle_waits_for_load_then_a_short_quiet_period():
    page = WaitingPage()
    await crawler.settle(page)  # type: ignore[arg-type]
    assert page.waited == [("load", 10000), ("networkidle", 2500)]
    page = WaitingPage()
    await crawler.settle(page, quiet_ms=400)  # type: ignore[arg-type]
    assert page.waited[1] == ("networkidle", 400)


async def test_settle_does_not_hang_or_fail_on_an_app_that_never_goes_quiet():
    page = WaitingPage(fail=True)
    await crawler.settle(page)  # type: ignore[arg-type]
    assert [state for state, _ in page.waited] == ["load", "networkidle"]


class RedirectPage:
    def __init__(self, status: int = 302, location: str | None = None, error: Exception | None = None,
                 title: str = "T"):
        response = SimpleNamespace(status=status, headers={"location": location} if location is not None else {})

        async def get(url: str, timeout: int, max_redirects: int):
            if error is not None:
                raise error
            return response

        self.context = SimpleNamespace(request=SimpleNamespace(get=get))
        self._title = title

    async def title(self) -> str:
        if self._title == "boom":
            raise RuntimeError("closed")
        return self._title


async def test_a_redirect_to_another_host_is_reported_as_the_dead_target(settings, db):
    ctx = make_ctx(settings, db)
    page = RedirectPage(301, "http://internal-host:8080/landing")
    assert await crawler._dead_redirect(page, ctx, f"{BASE}/old") == "http://internal-host:8080/landing"  # type: ignore[arg-type]


async def test_a_redirect_to_the_same_host_is_not_a_dead_redirect(settings, db):
    ctx = make_ctx(settings, db)
    assert await crawler._dead_redirect(RedirectPage(302, "/new"), ctx, f"{BASE}/old") == ""  # type: ignore[arg-type]
    assert await crawler._dead_redirect(RedirectPage(302, f"{BASE}/new"), ctx, f"{BASE}/old") == ""  # type: ignore[arg-type]


async def test_a_redirect_without_a_location_or_an_ordinary_answer_is_not_a_dead_redirect(settings, db):
    ctx = make_ctx(settings, db)
    assert await crawler._dead_redirect(RedirectPage(302, ""), ctx, f"{BASE}/x") == ""  # type: ignore[arg-type]
    assert await crawler._dead_redirect(RedirectPage(200, "http://elsewhere.test/"), ctx, f"{BASE}/x") == ""  # type: ignore[arg-type]
    assert await crawler._dead_redirect(RedirectPage(404), ctx, f"{BASE}/x") == ""  # type: ignore[arg-type]


async def test_a_failing_redirect_probe_gives_no_target(settings, db):
    ctx = make_ctx(settings, db)
    page = RedirectPage(error=RuntimeError("connect ECONNREFUSED"))
    assert await crawler._dead_redirect(page, ctx, f"{BASE}/x") == ""  # type: ignore[arg-type]


async def test_the_page_title_is_cut_at_120_characters_and_empty_when_unreadable():
    assert await crawler._title(RedirectPage(title="t" * 300)) == "t" * 120  # type: ignore[arg-type]
    assert await crawler._title(RedirectPage(title="boom")) == ""  # type: ignore[arg-type]


# --- links that do nothing ------------------------------------------------------------------------------------------
async def test_an_inert_link_is_reported_once_with_its_text(settings, db):
    ctx = make_ctx(settings, db)
    ctx.inert_links = [{"to": f"{BASE}/pricing/", "from": f"{BASE}/", "text": "See prices"},
                       {"to": f"{BASE}/other", "from": f"{BASE}/", "text": "Other"}]
    await crawler._inert_link(None, ctx, f"{BASE}/pricing")  # type: ignore[arg-type]
    await crawler._inert_link(None, ctx, f"{BASE}/pricing")  # type: ignore[arg-type]
    issues = list(ctx.issues.values())
    assert [i["title"] for i in issues] == ["Link “See prices” does nothing when clicked"]
    assert issues[0]["severity"] == "medium"
    assert issues[0]["kind"] == "interaction"
    assert issues[0]["url"] == f"{BASE}/"
    assert issues[0]["details"]["link"] == f"{BASE}/pricing"
    assert "within 5s" in issues[0]["description"]
    assert ctx.inert_links[0]["reported"] == "1" and "reported" not in ctx.inert_links[1]


async def test_an_inert_link_without_text_is_named_by_its_path(settings, db):
    ctx = make_ctx(settings, db)
    ctx.inert_links = [{"to": f"{BASE}/pricing", "from": f"{BASE}/about", "text": ""}]
    await crawler._inert_link(None, ctx, f"{BASE}/pricing")  # type: ignore[arg-type]
    assert [i["title"] for i in ctx.issues.values()] == ["Link to /pricing does nothing when clicked"]


async def test_no_issue_is_made_for_an_address_no_inert_link_points_to(settings, db):
    ctx = make_ctx(settings, db)
    ctx.inert_links = [{"to": f"{BASE}/a", "from": f"{BASE}/", "text": "A"}]
    await crawler._inert_link(None, ctx, f"{BASE}/b")  # type: ignore[arg-type]
    assert ctx.issues == {}


# --- a server error page ---------------------------------------------------------------------------------------------
class AnswerFake:
    def __init__(self, url: str, status: int, body: str | None = ""):
        self.url, self.status, self._body = url, status, body

    async def text(self) -> str:
        if self._body is None:
            raise RuntimeError("body not available")
        return self._body


def finding(resource: str, kind: str = "document") -> SimpleNamespace:
    return SimpleNamespace(details={"resource_type": kind, "resource": resource})


class BareMonitor:
    def __init__(self, pending=None):
        self.pending = list(pending or [])
        self.quiet_origins: set[str] = set()
        self.muted = False

    async def flush(self) -> None:
        return None


async def test_a_server_error_issue_quotes_the_start_of_the_answer_and_replaces_the_monitors_own_finding(settings, db):
    ctx = make_ctx(settings, db)
    url = f"{BASE}/report?id=3"
    kept = finding(f"{BASE}/api/data", "xhr")
    older = finding(url)  # before the mark: untouched
    monitor = BareMonitor([older, finding(url), kept, finding(f"{BASE}/report/?id=3")])
    page = SimpleNamespace(url=url)
    answer = AnswerFake(url, 503, "<html><body><h1>Service down</h1><p>db unreachable</p></body></html>")
    await crawler._server_error(page, ctx, monitor, 1, url, answer, 503)  # type: ignore[arg-type]
    (issue,) = ctx.issues.values()
    assert issue["title"] == "Page crashes with HTTP 503: /report"
    assert issue["severity"] == "high" and issue["kind"] == "network"
    assert issue["description"].endswith("First lines of the answer:\nService down\ndb unreachable")
    assert issue["details"] == {**issue["details"], "status": 503, "body": "Service down\ndb unreachable"}
    assert monitor.pending == [older, kept]
    assert ctx.sitemap[url_key(url)] == {"url": url, "status": 503, "depth": 0}


async def test_a_server_error_issue_still_names_the_page_when_the_body_cannot_be_read(settings, db):
    ctx = make_ctx(settings, db)
    url = f"{BASE}/"
    await crawler._server_error(SimpleNamespace(url=url), ctx, BareMonitor(), 0, url,  # type: ignore[arg-type]
                                AnswerFake(url, 500, None), 500)
    (issue,) = ctx.issues.values()
    assert issue["title"] == "Page crashes with HTTP 500: /"
    assert issue["description"] == f"Opening {url} answers HTTP 500: the server failed while building the page."
    assert issue["details"]["body"] == ""


# --- the crawl loop, on a fake site ----------------------------------------------------------------------------------
class Site:
    """path -> {status, links, redirect, forms, title, body, raises}. ``status`` may be a list: one per visit."""

    def __init__(self, pages: dict[str, dict[str, Any]]):
        self.pages = pages
        self.opened: list[str] = []

    def info(self, path: str) -> dict[str, Any]:
        return self.pages.get(path, {})


class FakePage:
    def __init__(self, site: Site):
        self.site, self.url, self.closed = site, "about:blank", False

        async def get(url: str, timeout: int, max_redirects: int):
            raise RuntimeError("no network in this test")

        self.context = SimpleNamespace(request=SimpleNamespace(get=get))

    def is_closed(self) -> bool:
        return self.closed

    @property
    def path(self) -> str:
        return self.url.replace(BASE, "").split("?")[0] or "/"

    async def title(self) -> str:
        return self.site.info(self.path).get("title", "Page")

    async def evaluate(self, script: str, *args: Any) -> Any:
        info = self.site.info(self.path)
        if script is js.LINKS:
            return [link if link.startswith("http") else BASE + link for link in info.get("links", [])]
        if script is js.FORMS:
            return info.get("forms", [])
        raise AssertionError("the crawl asked the page for something this fake does not know")


@pytest.fixture
def crawling(monkeypatch, settings, db):
    """A crawl over a fake site: returns ``run(site, start, **options) -> (visited, ctx, site, monitor)``."""
    holder: dict[str, Any] = {}

    async def open_page(page, ctx, url, *, source=""):
        path = url.replace(BASE, "").split("?")[0] or "/"
        page.site.opened.append(path)
        info = page.site.info(path)
        if info.get("raises"):
            raise Exception(info["raises"])
        status = info.get("status", 200)
        if isinstance(status, list):
            status = status.pop(0) if len(status) > 1 else status[0]
        page.url = ctx.resolve(info["redirect"]) if info.get("redirect") else url
        return AnswerFake(page.url, status, info.get("body", "")), "address"

    async def nothing(*_a, **_k):
        return None

    async def not_signing_in(*_a, **_k):
        return False

    monkeypatch.setattr(crawler.human, "open_page", open_page)
    monkeypatch.setattr(crawler.human, "scroll_page", nothing)
    monkeypatch.setattr(crawler, "audit_page", nothing)
    monkeypatch.setattr(crawler.overlays, "handle", nothing)
    monkeypatch.setattr(crawler, "settle", nothing)
    monkeypatch.setattr(crawler, "_sign_in_if_asked", not_signing_in)

    async def run(pages: dict[str, dict[str, Any]], start: list[str], *, ctx: RunContext | None = None, **options: Any):
        site = Site(pages)
        ctx = ctx or make_ctx(settings, db, project_settings={"click_links": False})
        ctx.bar = nothing  # type: ignore[method-assign]
        monitor = BareMonitor()
        visited = await crawler.crawl(FakePage(site), ctx, monitor, start=start, **options)  # type: ignore[arg-type]
        holder.update(site=site)
        return visited, ctx, site, monitor

    return run


TREE = {
    "/": {"links": ["/a", "/b"]},
    "/a": {"links": ["/a1"]},
    "/b": {"links": ["/b1"]},
}


def paths(urls: list[str]) -> list[str]:
    return [u.replace(BASE, "") or "/" for u in urls]


async def test_pages_are_visited_breadth_first_when_links_are_not_clicked_in_place(crawling):
    visited, _ctx, _site, _ = await crawling(TREE, ["/"])
    assert paths(visited) == ["/", "/a", "/b", "/a1", "/b1"]


async def test_a_page_linked_from_the_page_just_opened_is_visited_next_when_links_are_clicked(crawling, settings, db):
    ctx = make_ctx(settings, db)  # click_links is on by default
    visited, _ctx, _site, _ = await crawling(TREE, ["/"], ctx=ctx)
    assert paths(visited) == ["/", "/a", "/a1", "/b", "/b1"]


async def test_the_page_limit_stops_the_crawl_and_names_what_was_left(crawling):
    visited, ctx, _site, _ = await crawling(TREE, ["/"], max_pages=2)
    assert paths(visited) == ["/", "/a"]
    assert {path: v["reason"] for path, v in ctx.untested.items()} == {"/b": "page_limit", "/a1": "page_limit"}


async def test_links_are_followed_only_up_to_the_depth_limit(crawling):
    visited, _ctx, _site, _ = await crawling(TREE, ["/"], max_depth=1)
    assert paths(visited) == ["/", "/a", "/b"]
    visited, _ctx, _site, _ = await crawling(TREE, ["/"], max_depth=0)
    assert paths(visited) == ["/"]


async def test_only_three_pages_of_the_same_kind_are_visited(crawling):
    pages = {"/": {"links": [f"/item/{n}" for n in range(1, 8)] + ["/about"]}}
    visited, _ctx, _site, _ = await crawling(pages, ["/"])
    assert paths(visited) == ["/", "/item/1", "/item/2", "/item/3", "/about"]


async def test_links_to_other_sites_sign_out_downloads_and_state_changing_addresses_are_not_opened(crawling):
    pages = {"/": {"links": ["http://other.example/x", "/logout", "/files/report.pdf?dl=1", "/ok",
                             "/page?action=delete", "/ok#again", "/ok/"]}}
    visited, ctx, site, _ = await crawling(pages, ["/"])
    assert paths(visited) == ["/", "/ok"]
    assert site.opened == ["/", "/ok"]
    assert list(ctx.untested) == ["/page"]
    assert ctx.untested["/page"]["reason"] == "not opened: it performs an action (action=delete)"


async def test_an_address_the_project_file_excludes_is_recorded_not_opened(crawling, settings, db):
    spec = projectfile.parse({"routes": {"exclude": ["/admin"]}})
    ctx = make_ctx(settings, db, spec=spec, project_settings={"click_links": False})
    visited, ctx, site, _ = await crawling({"/": {"links": ["/admin/users", "/public"]}}, ["/"], ctx=ctx)
    assert paths(visited) == ["/", "/public"]
    assert ctx.untested["/admin/users"]["reason"] == "excluded"
    assert "/admin/users" not in site.opened


async def test_a_run_asked_to_test_some_paths_opens_nothing_else(crawling, settings, db):
    ctx = make_ctx(settings, db, project_settings={"click_links": False}, options={"scope": {"paths": ["/docs"]}})
    pages = {"/docs": {"links": ["/docs/a", "/blog", "/"]}, "/docs/a": {}}
    visited, ctx, site, _ = await crawling(pages, ["/docs", "/other"], ctx=ctx)
    assert paths(visited) == ["/docs", "/docs/a"]
    assert site.opened == ["/docs", "/docs/a"]
    assert ctx.untested == {}


async def test_a_crawl_told_to_stay_under_an_area_does_not_leave_it(crawling, settings, db):
    ctx = make_ctx(settings, db, project_settings={"click_links": False})
    ctx.stay_under = "/docs"
    pages = {"/docs": {"links": ["/docs/a", "/docsx", "/blog"]}}
    visited, _ctx, _site, _ = await crawling(pages, ["/docs", "/pricing"], ctx=ctx)
    assert paths(visited) == ["/docs", "/docs/a"]


async def test_a_page_that_answers_404_is_still_listed_with_its_status(crawling):
    visited, ctx, _site, _ = await crawling({"/": {"links": ["/missing"]}, "/missing": {"status": 404}}, ["/"])
    assert paths(visited) == ["/", "/missing"]
    assert ctx.sitemap[url_key(f"{BASE}/missing")]["status"] == 404
    assert ctx.issues == {}  # a broken link is the monitor's finding, not the crawler's


async def test_a_page_whose_address_cannot_be_opened_is_an_issue_and_the_crawl_goes_on(crawling):
    pages = {"/": {"links": ["/broken", "/fine"]},
             "/broken": {"raises": "net::ERR_CONNECTION_RESET at http://127.0.0.1:9/broken\nCall log:\n  - navigating"}}
    visited, ctx, _site, _ = await crawling(pages, ["/"])
    assert paths(visited) == ["/", "/fine"]
    (issue,) = ctx.issues.values()
    assert issue["title"] == f"Page could not be opened: {BASE}/broken"
    assert issue["severity"] == "high"
    assert issue["description"] == "Navigation failed: net::ERR_CONNECTION_RESET at http://127.0.0.1:9/broken"


async def test_a_guessed_path_that_does_not_open_is_skipped_without_an_issue(crawling):
    pages = {"/ghost": {"raises": "net::ERR_ABORTED"}}
    visited, ctx, _site, _ = await crawling(pages, ["/"], guessed=["/ghost"])
    assert paths(visited) == ["/"]
    assert ctx.issues == {}
    assert ctx.untested["/ghost"]["reason"] == "error: did not open"
    logs = [e["message"] for e in ctx.events_seen if e.get("type") == "log"]  # type: ignore[attr-defined]
    assert f"skipped {BASE}/ghost: a path read from the code did not open (net::ERR_ABORTED)" in logs


async def test_guessed_paths_that_answer_404_are_skipped_but_a_crash_and_a_known_route_are_reported(crawling):
    pages = {
        "/ghost": {"status": 404},
        "/boom": {"status": 500, "body": "<h1>Server Error</h1><pre>KeyError: 'x'</pre>"},
        "/gone": {"status": 404},
        "/real": {"status": 200},
    }
    visited, ctx, _site, _ = await crawling(pages, ["/"], guessed=["/ghost", "/boom", "/gone", "/real"],
                                            reliable={"/gone": "php artisan route:list"})
    assert paths(visited) == ["/", "/real"]
    titles = {i["title"]: i for i in ctx.issues.values()}
    assert sorted(titles) == ["A route of the app answers HTTP 404: /gone", "Page crashes with HTTP 500: /boom"]
    assert titles["A route of the app answers HTTP 404: /gone"]["severity"] == "medium"
    assert titles["A route of the app answers HTTP 404: /gone"]["details"]["source"] == "php artisan route:list"
    assert "KeyError: 'x'" in titles["Page crashes with HTTP 500: /boom"]["description"]
    assert ctx.untested["/ghost"]["reason"] == "error: HTTP 404"
    assert "/boom" not in ctx.untested and "/gone" not in ctx.untested


async def test_a_rate_limited_page_is_opened_once_more_and_counts_when_it_then_answers(crawling):
    visited, ctx, site, _ = await crawling({"/": {"status": [429, 200]}}, ["/"])
    assert paths(visited) == ["/"]
    assert site.opened == ["/", "/"]
    assert ctx.untested == {}


async def test_a_page_still_rate_limited_after_waiting_is_untested_not_a_defect(crawling):
    visited, ctx, site, _ = await crawling({"/": {"status": [429]}}, ["/"])
    assert visited == []
    assert site.opened == ["/", "/"]
    assert ctx.issues == {}
    assert ctx.untested["/"]["reason"].startswith("rate limited (HTTP 429 again after waiting as asked")


async def test_closing_the_browser_stops_the_crawl_and_says_how_many_pages_were_left(crawling):
    pages = {"/a": {"raises": "Target page, context or browser has been closed"}}
    with pytest.raises(crawler.BrowserGone) as caught:
        await crawling(pages, ["/a", "/b", "/c"])
    assert str(caught.value) == (f"the browser was closed while opening {BASE}/a; 2 queued pages were not tested")


async def test_an_address_that_redirects_to_a_page_already_covered_is_listed_once(crawling):
    pages = {"/new": {}, "/old": {"redirect": "/new"}}
    visited, ctx, _site, _ = await crawling(pages, ["/new", "/old"])
    assert paths(visited) == ["/new"]
    assert ctx.redirects == {f"{BASE}/new": {f"{BASE}/old"}}


async def test_protected_pages_sent_to_sign_in_are_untested_and_the_sign_in_page_is_audited_once(crawling):
    pages = {f"/p{n}": {"redirect": "/login"} for n in range(1, 5)}
    visited, ctx, _site, _ = await crawling(pages, [f"/p{n}" for n in range(1, 5)])
    assert paths(visited) == ["/login"]
    assert {path: v["reason"] for path, v in ctx.untested.items()} == {f"/p{n}": "needs_signin" for n in range(1, 5)}
    assert ctx.private_paths == {f"/p{n}" for n in range(1, 5)}
    note = ctx.notices[f"same-landing|{BASE}/login|"]
    assert note["level"] == "info"


async def test_the_untested_reason_names_the_roles_when_the_project_declares_some(crawling, settings, db):
    ctx = make_ctx(settings, db, spec=roles_spec("admin"), project_settings={"click_links": False})
    _visited, ctx, _site, _ = await crawling({"/p": {"redirect": "/login"}}, ["/p"], ctx=ctx)
    assert ctx.untested["/p"]["reason"] == "needs_signin (signed out; a role in signin.roles opens it)"


async def test_addresses_that_already_ended_on_the_sign_in_page_are_not_opened_again(crawling, settings, db):
    ctx = make_ctx(settings, db, project_settings={"click_links": False})
    ctx.redirects = {f"{BASE}/login": {f"{BASE}/private"}}
    visited, ctx, site, _ = await crawling({"/private": {"redirect": "/login"}}, ["/private"], ctx=ctx)
    assert visited == [] and site.opened == []
    logs = [e["message"] for e in ctx.events_seen if e.get("type") == "log"]  # type: ignore[attr-defined]
    assert "skipped 1 addresses that already ended on the sign-in page earlier in this run" in logs


async def test_the_forms_of_a_page_are_listed_by_name_then_label_then_type(crawling):
    form = {"submit_text": "Send", "fields": [{"name": "email", "label": "Your email", "type": "email"},
                                              {"name": "", "label": "Message", "type": "textarea"},
                                              {"name": "", "label": "", "type": "checkbox"}]}
    visited, ctx, _site, _ = await crawling({"/": {"forms": [form], "title": "x" * 200}}, ["/"])
    entry = ctx.sitemap[url_key(f"{BASE}/")]
    assert entry["forms"] == [{"submit": "Send", "fields": ["email", "Message", "checkbox"]}]
    assert entry["title"] == "x" * 120
    assert entry["opened"] == "address" and entry["depth"] == 0
