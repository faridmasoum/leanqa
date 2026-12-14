import pytest

from leanqa.scenarios.model import Scenario, ScenarioError, Step, Target


def test_roundtrip_keeps_meaning():
    text = """
name: Sign in
tags: [auth]
viewport: mobile
steps:
  - goto: /login
  - fill: {target: {label: Email}, value: "a@b.c"}
  - click: {role: button, name: Sign in}
  - expect_url: /dashboard
  - keyboard_nav
  - crawl: {max_pages: 5}
"""
    scenario = Scenario.from_yaml(text)
    again = Scenario.from_yaml(scenario.to_yaml())
    assert again == scenario
    assert [s.action for s in scenario.steps] == ["goto", "fill", "click", "expect_url", "keyboard_nav", "crawl"]
    assert scenario.steps[1].target.label == "Email" and scenario.steps[1].value == "a@b.c"
    assert scenario.viewport == "mobile"


@pytest.mark.parametrize("raw, field, value", [
    ("#submit", "css", "#submit"), ("Sign in", "text", "Sign in"), ("//div[@id='x']", "xpath", "//div[@id='x']"),
    ("text=Hello", "text", "Hello"), ("button.primary > span", "css", "button.primary > span"),
    ("سلام دنیا", "text", "سلام دنیا"),
])
def test_string_targets(raw, field, value):
    assert getattr(Target.parse(raw), field) == value


@pytest.mark.parametrize("text, message", [
    ("steps: [{goto: /}]", "name"),
    ("name: x\nsteps: []", "non-empty"),
    ("name: x\nsteps:\n  - fly: away", "unknown action"),
    ("name: x\nsteps:\n  - fill: {target: {label: A}}\n  - click: {}", "step 2"),
    ("name: x\nviewport: watch\nsteps:\n  - goto: /", "viewport"),
    ("name: [unclosed", "YAML"),
])
def test_errors_are_readable(text, message):
    with pytest.raises(ScenarioError) as info:
        Scenario.from_yaml(text)
    assert message in str(info.value)


def test_long_form_step_and_labels():
    step = Step.parse({"action": "click", "target": {"role": "link", "name": "Home"}})
    assert step.action == "click" and step.target.role == "link"
    assert "role='link'" in step.label()


def test_export_to_pytest_playwright_is_valid_python():
    from leanqa.scenarios.export import to_pytest

    scenario = Scenario.from_yaml("""
name: "Sign in (ورود)"
viewport: mobile
steps:
  - goto: login
  - fill: {target: {label: Email}, value: "a'b@c.d"}
  - click: {role: button, name: Sign in}
  - expect_url: re:/dash.*
  - expect_text: Welcome
  - crawl: {max_pages: 3}
""")
    code = to_pytest([scenario, scenario], "http://localhost:3000/")
    compile(code, "exported.py", "exec")
    assert "def test_sign_in(page: Page)" in code and "def test_sign_in_2(page: Page)" in code
    assert "page.goto(BASE_URL + '/login')" in code
    assert """page.get_by_label('Email').first.fill("a'b@c.d")""" in code
    assert "expect(page).to_have_url(re.compile('/dash.*'))" in code
    assert "# LeanQA smart step" in code
