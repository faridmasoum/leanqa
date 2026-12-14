import pytest

from leanqa.engine.locator import rank_candidates, stable_target
from leanqa.scenarios.generator import parse_plan, scenarios_for_goal
from leanqa.scenarios.model import Target


@pytest.mark.parametrize("goal, actions, needs_flow", [
    ("", {"crawl", "fuzz_forms", "keyboard_nav", "not_found", "slow_network", "nav_resilience", "goto"}, False),
    ("check the forms", {"fuzz_forms"}, False),
    ("is it accessible on mobile?", {"crawl", "keyboard_nav", "goto"}, False),
    ("find broken links", {"crawl", "not_found"}, False),
    ("users can log in and see the dashboard", set(), True),
    ("run a full regression", {"crawl", "fuzz_forms", "keyboard_nav", "not_found", "slow_network", "nav_resilience", "goto"}, False),
    ("something unrecognisable", {"crawl"}, False),
])
def test_goals_map_to_scenarios_without_ai(goal, actions, needs_flow):
    scenarios, flow = scenarios_for_goal(goal)
    assert {step.action for s in scenarios for step in s.steps} == actions
    assert flow is needs_flow


def test_goal_audits_are_narrowed():
    scenarios, _ = scenarios_for_goal("how is the performance and seo")
    crawl = scenarios[0].steps[0]
    assert crawl.action == "crawl" and set(crawl.value["audits"]) == {"perf", "seo"}


def test_plan_parser_drops_invalid_scenarios():
    text = '{"scenarios": [{"name": "ok", "steps": [{"goto": "/"}]}, {"name": "bad", "steps": [{"teleport": 1}]}]}'
    assert [s.name for s in parse_plan(text)] == ["ok"]
    assert [s.name for s in parse_plan("name: y\nsteps:\n  - goto: /\n")] == ["y"]
    assert parse_plan("nonsense") == []


CANDIDATES = [
    {"id": "0", "tag": "a", "role": "link", "text": "Home"},
    {"id": "1", "tag": "button", "role": "button", "text": "Create account"},
    {"id": "2", "tag": "input", "role": "textbox", "text": "", "label": "User name", "dom_id": "user"},
    {"id": "3", "tag": "button", "role": "button", "text": "Sign in to your account", "testid": "login"},
]


def test_renamed_control_is_found_by_similarity():
    ranked = rank_candidates(Target(label="Username"), CANDIDATES)
    assert ranked[0][1]["id"] == "2" and ranked[0][0] >= 84 and ranked[0][0] - ranked[1][0] >= 4
    ranked = rank_candidates(Target(role="button", name="Sign in"), CANDIDATES)
    assert ranked[0][1]["id"] == "3"


def test_unrelated_target_is_not_healed():
    ranked = rank_candidates(Target(role="button", name="Delete invoice"), CANDIDATES)
    assert ranked[0][0] < 84


def test_stable_target_prefers_durable_attributes():
    assert stable_target(CANDIDATES[3]) == {"testid": "login"}
    assert stable_target(CANDIDATES[2]) == {"css": '[id="user"]'}
    assert stable_target(CANDIDATES[1]) == {"role": "button", "name": "Create account"}
