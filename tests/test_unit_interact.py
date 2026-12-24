"""Direct tests of engine.interact: which controls are clicked and in what order, keys, budgets, the area a crawl
stays under, report texts, and a few helpers driven by a scripted page. Two tests use a real browser."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from leanqa.engine import interact, js
from leanqa.engine.checks.monitor import PageMonitor
from leanqa.engine.context import RunContext, url_key

BASE = "http://127.0.0.1:9"


def make_ctx(settings, db, *, project_settings=None, options=None, base=BASE) -> RunContext:
    events: list[dict] = []
    ctx = RunContext(run_id="r1", project={"id": "p1", "base_url": base, "settings": project_settings or {}},
                     settings=settings, db=db, emit=events.append, ask_permission=None,  # type: ignore[arg-type]
                     options=options or {})
    ctx.events_seen = events  # type: ignore[attr-defined]
    return ctx


def logs(ctx: RunContext) -> list[str]:
    return [e["message"] for e in ctx.events_seen if e.get("type") == "log"]  # type: ignore[attr-defined]


def control(**kw: Any) -> dict[str, Any]:
    base = {"id": "1", "sig": "save", "group": "g1", "region": "main", "role": "button", "label": "Save",
            "how": "role", "x": 0, "y": 0}
    return {**base, **kw}


# --- keys, labels, priority ---------------------------------------------------------------------------------------
def test_a_control_in_the_page_body_is_keyed_by_the_kind_of_page_it_is_on():
    key = interact.key_of(control(sig="buy", group="g7"), "http://shop.test/product/12?utm=1")
    assert key == "shop.test/product/{id}?utm|buy|g7"
    assert interact.key_of(control(sig="buy", group="g7"), "http://shop.test/product/99?utm=1") == key
    assert interact.key_of(control(sig="buy", group="g7"), "http://shop.test/about") == "shop.test/about|buy|g7"


@pytest.mark.parametrize("region", ["header", "nav", "footer", "float"])
def test_a_control_in_a_part_shared_by_every_page_has_one_key_for_the_whole_run(region):
    c = control(sig="menu", group="g2", region=region)
    assert interact.key_of(c, "http://shop.test/a") == interact.key_of(c, "http://shop.test/b/3") == \
        f"g|{region}|menu|g2"


def test_a_control_is_described_by_its_label_and_role_or_by_its_lack_of_a_label():
    assert interact.describe(control(label="Open menu", role="tab")) == "«Open menu» (tab)"
    assert interact.describe(control(label="", role="button")) == "«(no label)» (button)"
    assert interact.describe({"role": "switch"}) == "«(no label)» (switch)"


def test_the_priority_of_a_control_adds_up_what_makes_it_promising():
    assert interact._priority(control(role="button")) == (-1, 0, 0)
    assert interact._priority(control(role="tab", expanded=False, y=40, x=5)) == (-4, 40, 5)
    assert interact._priority(control(role="button", popup="dialog")) == (-4, 0, 0)
    assert interact._priority(control(role="link", how="pointer", label="", region="footer")) == (4, 0, 0)
    assert interact._priority(control(role="button", region="header")) == (0, 0, 0)


@pytest.mark.parametrize("c, expected", [
    ({"role": "button", "how": "role"}, False),
    ({"role": "tab", "how": "role"}, False),
    ({"role": "menuitem", "how": "role"}, False),
    ({"role": "switch", "how": "role"}, False),
    ({"role": "summary", "how": "role"}, False),
    ({"role": "button", "how": "pointer"}, True),
    ({"role": "div", "how": "role"}, True),
    ({"role": "link", "how": "role"}, True),
])
def test_only_look_alike_entries_of_a_list_count_as_list_items(c, expected):
    assert interact._list_item(c) is expected


# --- choosing what to click -------------------------------------------------------------------------------------------
def ids(controls: list[dict[str, Any]]) -> list[str]:
    return [c["id"] for c in controls]


def test_the_most_promising_controls_come_first_and_ties_go_top_to_bottom_left_to_right(settings, db):
    ctx = make_ctx(settings, db)
    controls = [
        control(id="plain", sig="plain"),
        control(id="tab", sig="tab", role="tab", expanded=False, y=50),
        control(id="popup", sig="popup", popup="dialog", y=10),
        control(id="deco", sig="deco", role="div", how="pointer"),
        control(id="head", sig="head", region="header"),
        control(id="right", sig="right", role="tab", expanded=True, y=50, x=100),
    ]
    plan, risky = interact.choose(controls, ctx, BASE + "/", False)
    assert ids(plan) == ["popup", "tab", "right", "plain", "head", "deco"]
    assert risky == []


def test_form_submit_buttons_are_left_to_the_form_tests(settings, db):
    ctx = make_ctx(settings, db)
    plan, risky = interact.choose([control(id="s", submit=True, danger=True), control(id="o")], ctx, BASE + "/", False)
    assert ids(plan) == ["o"] and risky == []


def test_a_control_clicked_earlier_in_the_run_is_not_clicked_again_and_look_alikes_share_one_click(settings, db):
    ctx = make_ctx(settings, db)
    done = control(id="done", sig="done")
    ctx.acted.add(interact.key_of(done, BASE + "/item/1"))
    twin = [control(id="a", sig="same", group="g1"), control(id="b", sig="same", group="g1")]
    plan, _ = interact.choose([done, *twin], ctx, BASE + "/item/2", False)  # /item/2 is the same kind of page
    assert ids(plan) == ["a"]
    plan, _ = interact.choose([done], ctx, BASE + "/about", False)
    assert ids(plan) == ["done"]


def test_a_header_or_footer_control_clicked_on_one_page_is_not_clicked_on_the_next(settings, db):
    ctx = make_ctx(settings, db)
    nav = control(id="n", sig="menu", region="nav")
    plan, _ = interact.choose([nav], ctx, BASE + "/a", False)
    assert ids(plan) == ["n"]
    ctx.acted.add(interact.key_of(nav, BASE + "/a"))
    assert interact.choose([nav], ctx, BASE + "/b", False) == ([], [])


def test_destructive_looking_controls_are_set_aside_once_unless_the_project_allows_them(settings, db):
    ctx = make_ctx(settings, db)
    delete = control(id="d1", sig="del", label="Delete account", danger=True)
    again = control(id="d2", sig="del", label="Delete account", danger=True)
    plan, risky = interact.choose([control(id="ok"), delete, again], ctx, BASE + "/", False)
    assert ids(plan) == ["ok"] and ids(risky) == ["d1"]
    plan, risky = interact.choose([control(id="ok"), delete], ctx, BASE + "/", True)
    assert ids(plan) == ["ok", "d1"] and risky == []


def test_only_two_of_a_list_of_look_alike_cards_are_clicked(settings, db):
    ctx = make_ctx(settings, db)
    cards = [control(id=f"c{n}", sig=f"card{n}", group="cards", how="pointer", role="div", y=n) for n in range(5)]
    other = [control(id="o1", sig="o1", group="rows", how="pointer", role="div", y=99)]
    plan, _ = interact.choose([*cards, *other], ctx, BASE + "/", False)
    assert ids(plan) == ["c0", "c1", "o1"]


def test_labelled_buttons_are_not_limited_like_list_items(settings, db):
    ctx = make_ctx(settings, db)
    buttons = [control(id=f"b{n}", sig=f"b{n}", group="toolbar", y=n) for n in range(5)]
    plan, _ = interact.choose(buttons, ctx, BASE + "/", False)
    assert len(plan) == 5


def test_a_page_plan_has_at_most_twelve_clicks_in_priority_order(settings, db):
    ctx = make_ctx(settings, db)
    buttons = [control(id=f"b{n:02d}", sig=f"b{n}", y=n) for n in range(20)]
    plan, _ = interact.choose(buttons, ctx, BASE + "/", False)
    assert ids(plan) == [f"b{n:02d}" for n in range(interact.PAGE_BUDGET)]
    assert interact.PAGE_BUDGET == 12


def test_a_run_that_must_send_nothing_leaves_chat_launchers_and_writing_controls_alone(settings, db):
    ctx = make_ctx(settings, db)
    ctx.forms_allowed = False
    ctx.writing_controls.add("poster")
    controls = [control(id="chat", sig="chat", label="Chat with us"), control(id="post", sig="poster", label="Like"),
                control(id="fine", sig="fine", label="Open menu"), control(id="town", sig="town", label="Chatham")]
    plan, _ = interact.choose(controls, ctx, BASE + "/", False)
    assert ids(plan) == ["fine", "town"]
    assert ctx.actions == {"left alone (it would send data)": 2}
    assert "left alone «Like» (button): it sent data when clicked, and forms are not to be filled in this run" in logs(ctx)
    assert ("left alone «Chat with us» (button): it opens a chat or a message box, and forms are not to be filled "
            "in this run") in logs(ctx)


def test_when_forms_may_be_filled_a_chat_launcher_is_clicked_like_any_control(settings, db):
    ctx = make_ctx(settings, db)
    ctx.forms_allowed = True
    plan, _ = interact.choose([control(id="chat", label="Contact us")], ctx, BASE + "/", False)
    assert ids(plan) == ["chat"] and ctx.actions == {}


@pytest.mark.parametrize("label", ["Live chat", "Message us", "Send a message", "Customer support", "Talk to us",
                                   "WhatsApp", "Contact us", "Help desk", "Messenger"])
def test_the_words_of_a_chat_or_message_launcher_are_recognised(label):
    assert interact.CHAT_CONTROL.search(label) is not None


@pytest.mark.parametrize("label", ["Chatham", "Supportive housing", "Open menu", "Sign in", "Contacts list"])
def test_other_labels_are_not_taken_for_a_chat_launcher(label):
    assert interact.CHAT_CONTROL.search(label) is None


# --- permission and read-only runs -----------------------------------------------------------------------------------
async def test_clicking_is_on_unless_the_project_turns_it_off(settings, db):
    assert await interact.allowed(make_ctx(settings, db)) is True
    assert await interact.allowed(make_ctx(settings, db, project_settings={"explore_clicks": True})) is True
    assert await interact.allowed(make_ctx(settings, db, project_settings={"explore_clicks": False})) is False


def test_forms_are_not_filled_when_declined_or_when_the_goal_is_read_only(settings, db):
    declined = make_ctx(settings, db)
    declined.forms_allowed = False
    assert interact._sends_nothing(declined) is True
    granted = make_ctx(settings, db, options={"goal": "look at the pricing page"})
    granted.forms_allowed = True
    assert interact._sends_nothing(granted) is False
    undecided = make_ctx(settings, db)
    assert interact._sends_nothing(undecided) is False  # no goal: nothing says forms must be left alone
    assert interact._sends_nothing(make_ctx(settings, db, options={"goal": "look at the pricing page"})) is True
    assert interact._sends_nothing(make_ctx(settings, db, options={"goal": "test the contact form"})) is False


# --- budgets and the area to stay under ------------------------------------------------------------------------------
@pytest.mark.parametrize("value, expected", [(None, 200), ("", 200), (50, 50), ("50", 50), ("abc", 200), ([], 200),
                                              (12.9, 12)])
def test_the_click_limit_of_a_run_comes_from_the_project_or_defaults_to_200(settings, db, value, expected):
    ctx = make_ctx(settings, db, project_settings={} if value is None else {"max_clicks": value})
    assert interact._run_budget(ctx) == expected


@pytest.mark.parametrize("value, expected", [(None, 60.0), (30, 30.0), ("2.5", 2.5), ("soon", 60.0), ({}, 60.0)])
def test_the_time_for_clicking_through_one_page_comes_from_the_project_or_defaults_to_a_minute(settings, db, value,
                                                                                              expected):
    ctx = make_ctx(settings, db, project_settings={} if value is None else {"click_page_budget_s": value})
    assert interact._page_budget(ctx) == expected


def test_every_address_is_inside_when_no_area_was_set(settings, db):
    ctx = make_ctx(settings, db)
    assert interact.within(ctx, "http://elsewhere.test/anything") is True


def test_a_crawl_told_to_stay_under_an_area_accepts_only_that_areas_pages_of_the_app(settings, db):
    ctx = make_ctx(settings, db)
    ctx.stay_under = "/docs"
    assert interact.within(ctx, f"{BASE}/docs") is True
    assert interact.within(ctx, f"{BASE}/docs/intro?x=1") is True
    assert interact.within(ctx, f"{BASE}/docsx") is False
    assert interact.within(ctx, f"{BASE}/blog") is False
    assert interact.within(ctx, "http://elsewhere.test/docs/intro") is False


def test_an_area_does_not_judge_what_is_not_an_address_to_open(settings, db):
    ctx = make_ctx(settings, db)
    ctx.stay_under = "/docs"
    assert interact.within(ctx, "") is True
    assert interact.within(ctx, "javascript:void(0)") is True
    assert interact.within(ctx, "mailto:a@b.test") is True


def test_an_area_can_name_a_query_screen(settings, db):
    ctx = make_ctx(settings, db)
    ctx.stay_under = "/admin.php?page=shop"
    assert interact.within(ctx, f"{BASE}/admin.php?page=shop&tab=x") is True
    assert interact.within(ctx, f"{BASE}/admin.php?page=other") is False


# --- counters and records -------------------------------------------------------------------------------------------
def test_writes_count_except_sign_in_requests_and_analytics_beacons(settings, db):
    ctx = make_ctx(settings, db)
    assert interact._data_writes(ctx) == 0
    ctx.writes = [{"method": "POST"}, {"method": "POST", "signin": True}, {"method": "POST", "beacon": True},
                  {"method": "PUT", "signin": False, "beacon": False}]
    assert interact._data_writes(ctx) == 2


def test_the_action_counters_add_up(settings, db):
    ctx = make_ctx(settings, db)
    interact._count(ctx, "clicked")
    interact._count(ctx, "clicked")
    interact._count(ctx, "forms", 3)
    assert ctx.actions == {"clicked": 2, "forms": 3}


def test_a_click_is_recorded_as_an_event_a_log_line_and_a_sitemap_entry(settings, db):
    ctx = make_ctx(settings, db)
    page = f"{BASE}/shop/"
    ctx.sitemap[url_key(page)] = {"url": page}
    c = control(label="Add to cart")
    interact._record(ctx, page, c, "changed", "sent POST /cart")
    interact._record(ctx, page, control(label=""), "nothing")
    events = [e for e in ctx.events_seen if e["type"] == "action"]  # type: ignore[attr-defined]
    assert [(e["url"], e["control"], e["role"], e["result"], e["note"]) for e in events] == [
        (page, "Add to cart", "button", "changed", "sent POST /cart"), (page, "", "button", "nothing", "")]
    assert logs(ctx) == ["clicked «Add to cart» (button) on /shop/: changed the page (sent POST /cart)",
                         "clicked «(no label)» (button) on /shop/: did nothing"]
    assert ctx.sitemap[url_key(page)]["actions"] == [
        {"control": "Add to cart", "role": "button", "result": "changed"},
        {"control": "", "role": "button", "result": "nothing"}]


def test_a_pages_sitemap_entry_keeps_at_most_forty_clicks(settings, db):
    ctx = make_ctx(settings, db)
    ctx.sitemap[url_key(BASE + "/")] = {"url": BASE + "/"}
    for n in range(45):
        interact._record(ctx, BASE + "/", control(label=f"b{n}"), "nothing")
    actions = ctx.sitemap[url_key(BASE + "/")]["actions"]
    assert len(actions) == 40 and actions[-1]["control"] == "b39"


def test_a_click_on_a_page_missing_from_the_sitemap_is_still_logged(settings, db):
    ctx = make_ctx(settings, db)
    interact._record(ctx, BASE + "/new", control(label="Go"), "navigated")
    assert logs(ctx) == ["clicked «Go» (button) on /new: opened another page"]
    assert ctx.sitemap == {}


def test_an_unknown_result_is_logged_as_it_is(settings, db):
    ctx = make_ctx(settings, db)
    interact._record(ctx, BASE + "/", control(label="Go"), "mystery")
    assert logs(ctx) == ["clicked «Go» (button) on /: mystery"]


@pytest.mark.parametrize("url, path", [("http://x.test", "/"), ("http://x.test/", "/"), ("http://x.test/a/b?q=1#z", "/a/b")])
def test_a_page_is_named_in_messages_by_its_path(url, path):
    assert interact._path(url) == path


def test_requests_to_one_address_are_counted_not_listed_twice():
    urls = ["GET http://x.test/api/packer?date=2024-01-01 (pending)", "GET http://x.test/api/packer?date=2024-01-01",
            "POST http://x.test/x (failed)", "GET http://x.test/api/packer?date=2024-01-02"]
    assert interact._same_url_counts(urls) == \
        "GET /api/packer?date=2024-01-01 ×2, POST /x, GET /api/packer?date=2024-01-02"


def test_a_long_list_of_requests_is_cut_after_three_addresses_and_says_how_many_more():
    urls = [f"GET http://x.test/r{n}" for n in range(6)]
    assert interact._same_url_counts(urls) == "GET /r0, GET /r1, GET /r2 and 3 more"
    assert interact._same_url_counts(urls, limit=6) == ", ".join(f"GET /r{n}" for n in range(6))
    assert interact._same_url_counts([]) == ""


def test_a_long_query_is_cut_in_the_request_summary():
    text = interact._same_url_counts(["GET http://x.test/s?" + "q" * 100])
    assert text == "GET /s?" + "q" * 60


# --- notes about a dialog that is open on purpose --------------------------------------------------------------------
def test_an_open_dialog_is_noted_once_per_kind_of_page(settings, db):
    ctx = make_ctx(settings, db)
    interact._note_modal(ctx, f"{BASE}/cart/1", "Your cart")
    interact._note_modal(ctx, f"{BASE}/cart/2", "Your cart")  # the same kind of page: said already
    (code, notice), = ctx.notices.items()
    assert code == "modal-open|127.0.0.1:9/cart/{id}"
    assert notice["title"] == "A dialog is open on /cart/1: «Your cart»"
    assert notice["count"] == 2


def test_a_dialog_the_overlay_handling_already_told_about_is_not_noted_again(settings, db):
    ctx = make_ctx(settings, db)
    ctx.notice("overlay-seen|x", "A dialog", url=f"{BASE}/home")
    interact._note_modal(ctx, f"{BASE}/home", "Welcome")
    assert list(ctx.notices) == ["overlay-seen|x"]


# --- a scripted page ---------------------------------------------------------------------------------------------------
class Loc:
    def __init__(self, selector: str, visible: bool = True, frame: str = ""):
        self.selector, self.visible, self.frame = selector, visible, frame

    async def is_visible(self, timeout: int = 0) -> bool:
        return self.visible


class ScriptPage:
    def __init__(self, answers: dict[str, Any] | None = None, url: str = BASE + "/", visible: bool = True):
        self.answers, self.url, self.visible, self.scroll = answers or {}, url, visible, 0.0
        self.asked: list[tuple[str, Any]] = []

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        self.asked.append((script, arg))
        if script == "() => window.scrollY":
            value = self.scroll
            if isinstance(value, Exception):
                raise value
            return value
        answer = self.answers.get(script)
        if isinstance(answer, Exception):
            raise answer
        return answer(arg) if callable(answer) else answer

    def locator(self, selector: str) -> SimpleNamespace:
        return SimpleNamespace(first=Loc(selector, self.visible))

    def frame_locator(self, frame: str) -> SimpleNamespace:
        return SimpleNamespace(locator=lambda selector: SimpleNamespace(first=Loc(selector, self.visible, frame)))


def test_a_control_is_found_again_by_its_marker_inside_its_frame_or_on_the_page():
    page = ScriptPage()
    on_page = interact.locate(page, control(id="17"))  # type: ignore[arg-type]
    assert (on_page.selector, on_page.frame) == ('[data-leanqa-act="17"]', "")
    in_frame = interact.locate(page, control(id="17", frame="iframe#pay"))  # type: ignore[arg-type]
    assert (in_frame.selector, in_frame.frame) == ('[data-leanqa-act="17"]', "iframe#pay")


async def test_discovery_gives_the_page_controls_and_nothing_when_the_page_cannot_be_read():
    found = [control(id="1")]
    page = ScriptPage({js.ACTIONS: found})
    assert await interact.discover(page) == found  # type: ignore[arg-type]
    assert page.asked == [(js.ACTIONS, {"root": None})]
    assert await interact.discover(page, "#dlg") == found  # type: ignore[arg-type]
    assert page.asked[-1] == (js.ACTIONS, {"root": "#dlg"})
    assert await interact.discover(ScriptPage({js.ACTIONS: None})) == []  # type: ignore[arg-type]
    assert await interact.discover(ScriptPage({js.ACTIONS: RuntimeError("navigated")})) == []  # type: ignore[arg-type]


async def test_a_visible_control_is_returned_as_it_was():
    c = control()
    assert await interact.find(ScriptPage(), c) is c  # type: ignore[arg-type]


async def test_a_control_that_vanished_is_found_again_by_what_it_is_not_where_it_was():
    old = control(id="1", sig="save", group="g1")
    fresh = [control(id="8", sig="other", group="g1"), control(id="9", sig="save", group="g2"),
             control(id="10", sig="save", group="g1")]
    page = ScriptPage({js.ACTIONS: fresh}, visible=False)
    found = await interact.find(page, old)  # type: ignore[arg-type]
    assert found is not None and found["id"] == "10"
    assert await interact.find(ScriptPage({js.ACTIONS: fresh[:2]}, visible=False), old) is None  # type: ignore[arg-type]


async def test_the_scroll_position_is_zero_when_it_cannot_be_read():
    page = ScriptPage()
    page.scroll = 120
    assert await interact._scroll(page) == 120.0  # type: ignore[arg-type]
    page.scroll = RuntimeError("detached")  # type: ignore[assignment]
    assert await interact._scroll(page) == 0.0  # type: ignore[arg-type]


async def test_a_small_scroll_is_not_an_effect_of_the_click():
    page = ScriptPage()
    page.scroll = 40
    assert await interact._scrolled_by(page, control(), 0) is False  # type: ignore[arg-type]
    page.scroll = 0
    assert await interact._scrolled_by(page, control(), 40) is False  # type: ignore[arg-type]


async def test_a_big_scroll_counts_when_the_control_moved_out_of_view_or_is_fixed_or_in_a_frame():
    c = control(id="3")
    page = ScriptPage({js.IN_VIEW: {"fixed": False, "inView": False}})
    page.scroll = 500
    assert await interact._scrolled_by(page, c, 0) is True  # type: ignore[arg-type]
    assert page.asked[-1] == (js.IN_VIEW, '[data-leanqa-act="3"]')
    page.answers[js.IN_VIEW] = {"fixed": False, "inView": True}  # the click scrolled the control into view itself
    assert await interact._scrolled_by(page, c, 0) is False  # type: ignore[arg-type]
    page.answers[js.IN_VIEW] = {"fixed": True, "inView": True}
    assert await interact._scrolled_by(page, c, 0) is True  # type: ignore[arg-type]
    assert await interact._scrolled_by(ScriptPage(), control(frame="iframe"), 10) is False  # type: ignore[arg-type]
    framed = ScriptPage()
    framed.scroll = 500
    assert await interact._scrolled_by(framed, control(frame="iframe"), 0) is True  # type: ignore[arg-type]
    page.answers[js.IN_VIEW] = RuntimeError("gone")
    assert await interact._scrolled_by(page, c, 0) is True  # type: ignore[arg-type]


NAMES = "() => [document.title, ...Array.from(document.querySelectorAll('h1')).map((h) => h.innerText)]"


async def test_a_label_names_the_open_page_when_it_is_in_its_title_or_main_heading():
    page = ScriptPage({NAMES: ["Pricing | Acme", "Our   plans\nand prices", None]})
    assert await interact._names_this_page(page, "Pricing") is True  # type: ignore[arg-type]
    assert await interact._names_this_page(page, "  Our plans and prices ") is True  # type: ignore[arg-type]
    assert await interact._names_this_page(page, "Contact") is False  # type: ignore[arg-type]
    assert await interact._names_this_page(page, "P") is False  # type: ignore[arg-type]
    assert await interact._names_this_page(page, "   ") is False  # type: ignore[arg-type]
    assert await interact._names_this_page(ScriptPage({NAMES: RuntimeError("x")}), "Pricing") is False  # type: ignore[arg-type]


# --- reports about controls that cannot be clicked or do nothing ------------------------------------------------------
async def test_a_control_under_the_test_bar_is_not_reported(settings, db):
    ctx = make_ctx(settings, db)
    page = ScriptPage({js.COVERER: {"hud": True, "tag": "div"}})
    await interact._report_covered(page, ctx, control(id="5"), BASE + "/", "«Save» (button)", "x intercepts pointer events")  # type: ignore[arg-type]
    assert ctx.issues == {}
    assert logs(ctx) == ["«Save» (button) on / was under LeanQA's own test bar; not reported"]
    ctx2 = make_ctx(settings, db)
    error = 'click: <div id="leanqa-bar" class="x"> from <body> subtree intercepts pointer events'
    await interact._report_covered(ScriptPage({js.COVERER: None}), ctx2, control(), BASE + "/", "«Save» (button)", error)  # type: ignore[arg-type]
    assert ctx2.issues == {} and len(logs(ctx2)) == 1


@pytest.mark.parametrize("coverer", [{"offscreen": True, "tag": "div"}, {"hidden": True, "tag": "aside"}])
async def test_a_control_covered_by_something_not_on_screen_is_not_reported(settings, db, coverer):
    ctx = make_ctx(settings, db)
    await interact._report_covered(ScriptPage({js.COVERER: coverer}), ctx, control(), BASE + "/", "«Save» (button)",  # type: ignore[arg-type]
                                   "<div> intercepts pointer events")
    assert ctx.issues == {} and logs(ctx) == []


async def test_a_control_behind_a_dialog_opened_on_purpose_is_noted_not_reported(settings, db):
    ctx = make_ctx(settings, db)
    page = ScriptPage({js.COVERER: {"modal": "Subscribe now", "tag": "div"}})
    await interact._report_covered(page, ctx, control(), BASE + "/", "«Save» (button)", "<div> intercepts pointer events")  # type: ignore[arg-type]
    assert ctx.issues == {}
    assert [n["title"] for n in ctx.notices.values()] == ["A dialog is open on /: «Subscribe now»"]


async def test_a_covered_control_is_reported_with_the_element_that_covers_it(settings, db):
    ctx = make_ctx(settings, db)
    coverer = {"tag": "div", "id": "promo", "cls": "overlay", "w": 300, "h": 200}
    page = ScriptPage({js.COVERER: coverer}, url=BASE + "/shop")
    await interact._report_covered(page, ctx, control(id="5", label="Buy"), BASE + "/shop", "«Buy» (button)",  # type: ignore[arg-type]
                                   "<div> intercepts pointer events")
    (issue,) = ctx.issues.values()
    assert issue["title"] == "«Buy» (button) cannot be clicked: something covers it"
    assert issue["severity"] == "low" and issue["kind"] == "interaction"
    assert issue["description"].startswith("On /shop, div#promo.overlay (300×200px) lies on top of «Buy» (button), so "
                                           "a click does not reach it.")
    assert issue["details"] == {**issue["details"], "control": "Buy", "covered_by": coverer}


async def test_a_covered_control_inside_a_frame_is_named_from_playwrights_message(settings, db):
    ctx = make_ctx(settings, db)
    error = 'Locator.click: <div class="cookie-banner" data-x="1">…</div> intercepts pointer events\n  - retrying'
    page = ScriptPage()
    await interact._report_covered(page, ctx, control(frame="iframe#f"), BASE + "/", "«Pay» (button)", error)  # type: ignore[arg-type]
    (issue,) = ctx.issues.values()
    assert 'On /, <div class="cookie-banner" data-x="1"> lies on top of «Pay» (button)' in issue["description"]
    assert page.asked == []  # nothing inside a frame can be probed from the page
    other = make_ctx(settings, db)
    await interact._report_covered(ScriptPage({js.COVERER: None}), other, control(), BASE + "/", "«Pay» (button)", "intercepts")  # type: ignore[arg-type]
    assert "another element lies on top of «Pay» (button)" in list(other.issues.values())[0]["description"]


INERT = {js.CURRENT_ITEM: False, js.REALLY_CLICKABLE: True, NAMES: ["Acme shop"]}


async def inert(settings, db, c, *, url=BASE + "/products", answers=None):
    ctx = make_ctx(settings, db)
    page = ScriptPage({**INERT, **(answers or {})}, url=url)
    await interact._report_inert(page, ctx, c, url)  # type: ignore[arg-type]
    return ctx


async def test_a_labelled_button_that_does_nothing_is_reported(settings, db):
    ctx = await inert(settings, db, control(id="4", label="Do nothing"))
    (issue,) = ctx.issues.values()
    assert issue["title"] == "«Do nothing» (button) does nothing when clicked"
    assert issue["severity"] == "low" and issue["kind"] == "interaction"
    assert issue["details"]["control"] == "Do nothing" and issue["details"]["role"] == "button"
    assert ctx.actions == {"inert": 1}
    again = await inert(settings, db, control(id="4", label="Do nothing"))
    assert list(again.issues.values())[0]["fingerprint"] == issue["fingerprint"]


@pytest.mark.parametrize("c", [
    control(how="pointer"),                      # a pointer cursor alone may be decoration
    control(label=""),                           # nothing to name it by
    control(inForm=True),                        # a control of a form
    control(role="div"),                         # not a role that presents itself as a control
    control(label="Home"),                       # (on the home page, see the next test)
])
async def test_only_what_clearly_presents_itself_as_a_control_is_reported(settings, db, c):
    ctx = await inert(settings, db, c, url=BASE + "/")
    assert ctx.issues == {}
    assert ctx.actions == {"inert": 1}


async def test_a_home_link_is_inert_on_the_home_page_but_not_elsewhere(settings, db):
    assert (await inert(settings, db, control(label=" Homepage "), url=BASE + "/app/")).issues == {}
    elsewhere = await inert(settings, db, control(label="Home"), url=BASE + "/products")
    assert [i["title"] for i in elsewhere.issues.values()] == ["«Home» (button) does nothing when clicked"]


async def test_a_menu_item_for_the_page_already_open_is_not_inert(settings, db):
    ctx = await inert(settings, db, control(label="Pricing"), answers={NAMES: ["Pricing - Acme"]})
    assert ctx.issues == {}


async def test_the_current_item_of_a_menu_and_a_faded_control_are_not_inert(settings, db):
    assert (await inert(settings, db, control(label="Plans"), answers={js.CURRENT_ITEM: True})).issues == {}
    assert (await inert(settings, db, control(label="Top"), answers={js.REALLY_CLICKABLE: False})).issues == {}
    assert (await inert(settings, db, control(label="Top"), answers={js.REALLY_CLICKABLE: RuntimeError("x")})).issues == {}


async def test_a_control_in_a_frame_is_reported_without_probing_the_page(settings, db):
    ctx = make_ctx(settings, db)
    page = ScriptPage({NAMES: ["Other"]})
    await interact._report_inert(page, ctx, control(label="Pay", frame="iframe#f"), BASE + "/x")  # type: ignore[arg-type]
    assert [i["title"] for i in ctx.issues.values()] == ["«Pay» (button) does nothing when clicked"]
    assert [script for script, _ in page.asked if script in (js.CURRENT_ITEM, js.REALLY_CLICKABLE, js.SELECTED)] == []


async def test_the_selected_half_of_a_working_toggle_is_not_inert(settings, db):
    only = {js.SELECTED: {"sibling": ""}}
    assert (await inert(settings, db, control(label="Monthly"), answers=only)).issues == {}
    not_selected = await inert(settings, db, control(label="Monthly"), answers={js.SELECTED: None})
    assert len(not_selected.issues) == 1


# --- a real browser: controls found in a real DOM, and what a click did ------------------------------------------------
PAGE = """
<html><head><title>Controls</title></head><body>
<button id="toggle">Toggle panel</button><div id="panel" hidden>Panel text</div>
<button id="noop">Do nothing</button>
<button id="del">Delete account</button>
<script>document.getElementById('toggle').onclick = () => { panel.hidden = !panel.hidden; };</script>
</body></html>
"""


@pytest.fixture
async def live(settings, db):
    from playwright.async_api import async_playwright

    ctx = make_ctx(settings, db)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.add_init_script(js.HELPERS)

        async def serve(route):
            await route.fulfill(status=200, content_type="text/html", body=PAGE)

        await page.route(f"{BASE}/**", serve)
        await page.goto(BASE + "/")
        monitor = PageMonitor(page, ctx)
        yield SimpleNamespace(page=page, ctx=ctx, monitor=monitor)
        monitor.detach()
        await page.unroute_all(behavior="ignoreErrors")
        await browser.close()


async def test_the_real_page_gives_its_buttons_and_sets_the_destructive_one_aside(live):
    controls = await interact.discover(live.page)
    assert sorted(c["label"] for c in controls) == ["Delete account", "Do nothing", "Toggle panel"]
    plan, risky = interact.choose(controls, live.ctx, live.page.url, False)
    assert sorted(c["label"] for c in plan) == ["Do nothing", "Toggle panel"]
    assert [c["label"] for c in risky] == ["Delete account"]
    again = await interact.find(live.page, plan[0])
    assert again is plan[0]


async def test_a_click_that_changes_the_page_is_told_from_one_that_does_nothing(live):
    page, ctx, monitor = live.page, live.ctx, live.monitor
    by_label = {c["label"]: c for c in await interact.discover(page)}
    base = page.url
    changed = await interact.try_control(page, ctx, monitor, by_label["Toggle panel"], base, push=None, native=[],
                                         opener=[by_label["Toggle panel"]])
    nothing = await interact.try_control(page, ctx, monitor, by_label["Do nothing"], base, push=None, native=[],
                                         opener=[by_label["Do nothing"]])
    assert (changed, nothing) == ("changed", "nothing")
    assert ctx.actions == {"clicked": 2, "inert": 1}
    assert [i["title"] for i in ctx.issues.values()] == ["«Do nothing» (button) does nothing when clicked"]
    assert [e["result"] for e in ctx.events_seen if e["type"] == "action"] == ["changed", "nothing"]  # type: ignore[attr-defined]
    assert ctx.action == ""
