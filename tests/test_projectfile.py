"""The project file (leanqa.yml) and the small pieces that make unattended runs safe. No browser."""

from __future__ import annotations

import pytest

from leanqa import projectfile
from leanqa.cli import fail_exit
from leanqa.engine.context import RunContext, rule_of, stable_key
from leanqa.engine.network import NetworkGuard
from leanqa.engine.runner import _fill_params, expand_for_roles
from leanqa.scenarios.model import Scenario, Step


def write(folder, text: str):
    (folder / "leanqa.yml").write_text(text, encoding="utf-8")


def test_the_file_is_read_and_settings_win_over_it(tmp_path):
    write(tmp_path, "unattended: true\nforms: {submit: false}\nreport: {min_severity: medium}\n"
                    "signin:\n  roles:\n    admin: {identifier_env: QA_ADMIN, password_env: QA_ADMIN_PW}\n")
    spec = projectfile.resolve(str(tmp_path), {"forms": {"submit": True}})
    assert spec.unattended and spec.forms.submit is True  # the argument wins
    assert spec.forms.hosts == ["localhost", "127.0.0.1"]  # nested defaults survive a partial override
    assert spec.report.min_severity == "medium"
    assert spec.signin.roles["admin"].password_env == "QA_ADMIN_PW"
    assert spec.source.endswith("leanqa.yml + settings")
    assert projectfile.resolve(str(tmp_path / "missing")) is None  # nothing declared: interactive as before
    assert projectfile.resolve("", '{"unattended": true}').unattended  # JSON text works too


def test_a_password_written_into_the_file_is_refused(tmp_path):
    write(tmp_path, "signin:\n  roles:\n    admin: {identifier_env: QA_ADMIN, password: hunter2}\n")
    with pytest.raises(projectfile.ProjectFileError, match="password_env"):
        projectfile.resolve(str(tmp_path))


def test_unknown_keys_and_bad_values_say_where(tmp_path):
    write(tmp_path, "forms: {sumbit: true}\n")
    with pytest.raises(projectfile.ProjectFileError, match="forms.sumbit: unknown setting"):
        projectfile.resolve(str(tmp_path))
    with pytest.raises(projectfile.ProjectFileError, match="min_severity"):
        projectfile.resolve("", {"report": {"min_severity": "severe"}})


def test_declared_answers_respect_the_allowed_hosts():
    spec = projectfile.parse({"forms": {"submit": True}, "app": {"manage": True, "start": "x"}})
    assert spec.decided("submit_forms", "http://127.0.0.1:8000") is True
    assert spec.decided("submit_forms", "https://shop.example.com") is False  # never outside forms.hosts
    assert spec.decided("run_command") is True
    assert projectfile.parse({}).decided("submit_forms", "http://localhost") is None
    assert projectfile.parse({}).undecided() == ["submit_forms", "signin"]


def test_route_patterns():
    match = projectfile.path_matches
    assert match("/admin", "/admin") and match("/admin", "/admin/users") and not match("/admin", "/administer")
    assert match("/orders/:id", "/orders/7") and not match("/orders/:id", "/orders/7/edit")
    assert _fill_params("/invoices/:kind/:id", [{"kind": "sale"}], {"id": 3}) == ["/invoices/sale/3"]
    assert _fill_params("/invoices/:kind/:id", None, {"id": 3}) == []  # a value is missing: not guessed


def test_the_guard_allows_only_the_app_and_listed_hosts():
    guard = NetworkGuard("http://127.0.0.1:8001", ["*.cdn.test", "maps.example.org"])
    assert guard.allows("http://127.0.0.1:8001/app.js") and guard.allows("http://localhost:5173/@vite/client")
    assert guard.allows("https://img.cdn.test/a.png") and guard.allows("https://maps.example.org/")
    assert not guard.allows("https://www.googletagmanager.com/gtag/js")
    assert guard.allows("data:image/png;base64,xx") and guard.allows("blob:http://127.0.0.1/1")
    guard.note("https://fonts.googleapis.com/css2?x", "stylesheet")
    guard.note("https://fonts.googleapis.com/css2?y", "stylesheet")
    assert guard.summary() == [{"host": "fonts.googleapis.com", "count": 2, "types": ["stylesheet"],
                                "example": "https://fonts.googleapis.com/css2?x"}]


def test_secrets_never_reach_events_or_step_labels(settings, db):
    events = []
    ctx = RunContext(run_id="r1", project={"id": "p1", "base_url": "http://127.0.0.1"}, settings=settings, db=db,
                     emit=events.append, ask_permission=None)  # type: ignore[arg-type]
    ctx.add_secret("s3cret-pass")
    ctx.log("typed s3cret-pass into the form")
    assert "s3cret-pass" not in str(events) and "••••" in events[-1]["message"]
    assert ctx.redact({"a": ["x s3cret-pass"]}) == {"a": ["x ••••"]}
    step = Step.parse({"fill": {"target": {"label": "Password"}, "value": "hunter22"}})
    assert "hunter22" not in step.label()
    assert "Ada" in Step.parse({"fill": {"target": {"label": "Name"}, "value": "Ada"}}).label()


def test_the_same_finding_on_other_pages_shares_its_rule_and_identity():
    assert rule_of("Broken link: /sale") == rule_of("Broken link: /old-offer")
    assert rule_of("3 images have no alt text") == rule_of("12 images have no alt text")
    assert stable_key("console|Error at 12:30:01 id 3f9a8b7c6d") == stable_key("console|Error at 09:15:44 id 0a1b2c3d4e")


def test_crawls_run_again_for_every_role():
    spec = projectfile.parse({"signin": {"roles": {"admin": {"identifier_env": "A"}, "agency": {"identifier_env": "B"}}}})
    explore = Scenario.from_dict({"name": "Explore", "steps": [{"crawl": {}}]})
    keys = Scenario.from_dict({"name": "Keys", "steps": [{"keyboard_nav": None}]})
    mine = Scenario.from_dict({"name": "Orders", "role": "agency", "steps": [{"goto": "/orders"}]})
    names = [(s.name, s.role) for _, _, s in expand_for_roles([("", "smart", explore), ("", "smart", keys),
                                                               ("", "agent", mine)], spec)]
    assert names == [("Explore", ""), ("Keys", ""), ("Explore [admin]", "admin"), ("Orders", "agency"),
                     ("Explore [agency]", "agency")]


def test_exit_codes_for_scripts():
    new = [{"severity": "medium"}, {"severity": "low"}]
    assert fail_exit("failed", new, "high") == 0  # only new issues at the threshold or worse count
    assert fail_exit("passed", new, "medium") == 1
    assert fail_exit("interrupted", [], "high") == 2
