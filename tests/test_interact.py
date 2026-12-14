"""Clicking through a page: buttons, tabs, dialogs and the form inside a dialog. No AI is involved."""

from __future__ import annotations

import pytest

from leanqa.core import LeanQA
from leanqa.engine.checks.forms import violations
from leanqa.scenarios.model import Scenario


@pytest.fixture
async def core(settings, db):
    app = LeanQA(settings, db)
    yield app
    await app.shutdown()


async def test_clicks_through_controls_and_dialogs(core, demo_url):
    import server as demo

    demo.STATE["deleted"] = 0
    demo.STATE["addresses"].clear()
    project = await core.create_project(base_url=demo_url)
    scenario = Scenario.from_yaml(
        "name: Widgets\nsteps:\n  - goto: /widgets\n"
        "  - crawl: {max_pages: 1, depth: 0, interact: true, use_routes: false, audits: []}\n"
    )
    started = await core.start_run(project["id"], scenarios=[scenario], options={"auto_approve": True})
    await core.wait_run(started["id"], timeout=240)
    detail = core.run_detail(started["id"])
    summary = detail["summary"]
    titles = [f"{i['severity']}|{i['kind']}|{i['title']}" for i in detail["issues"]]
    events = [e for e in core.db.events(started["id"]) if e.get("type") == "action"] \
        if hasattr(core.db, "events") else []

    assert demo.STATE["deleted"] == 0, "a destructive button was clicked"
    actions = summary["actions"]
    assert actions.get("clicked", 0) >= 5, actions
    assert actions.get("dialogs", 0) >= 1, actions
    assert actions.get("skipped", 0) >= 1, actions  # "Delete account"
    assert actions.get("forms", 0) >= 1, actions
    assert any("«Do nothing» (button) does nothing" in t for t in titles), titles
    assert not any("Shadow toggle" in t and "does nothing" in t for t in titles), titles
    assert not any("Open card" in t and "does nothing" in t for t in titles), titles
    assert any("does not close with Escape" in t for t in titles), titles
    assert any("|form|" in t and "accepts an invalid “City”" in t for t in titles), titles
    assert any("|form|" in t and "Postal code" in t for t in titles), titles
    # The tab bar at the bottom is part of the page, not a dialog.
    assert not any("A dialog covers the page" in t for t in titles), titles
    assert not any(n["code"] == "overlay-unknown" for n in summary["notices"]), summary["notices"]
    assert demo.STATE["addresses"], "valid values were never submitted"
    del events


def test_violations_follow_the_field_rules():
    field = {"type": "number", "name": "age", "label": "Age", "placeholder": "", "required": True,
             "min": "18", "max": "99", "minlength": None, "pattern": None}
    found = dict(violations(field))
    assert found["left empty although it is required"] == ""
    assert found["below the minimum of 18"] == "17"
    text = {"type": "text", "name": "zip", "label": "Postal code", "placeholder": "", "required": False,
            "minlength": "5", "pattern": "[0-9]{5}"}
    assert [what for what, _ in violations(text)] == ["shorter than 5 characters",
                                                     "not matching the required format ([0-9]{5})"]
