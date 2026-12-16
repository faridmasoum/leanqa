"""Form values in the app's language, within each field's rules, and one value per rule that breaks it."""

from __future__ import annotations

import re

from leanqa.engine.testdata import TestData, locale_for


def field(**values):
    return {"type": "text", "name": "", "label": "", "placeholder": "", "autocomplete": "", "tag": "input", **values}


def test_locale_follows_the_page():
    assert locale_for("he-IL") == "he_IL"
    assert locale_for("en", "ברוכים הבאים לחנות לדוגמה, הצעד הראשון כאן") == "he_IL"
    assert locale_for("de") == "de_DE"
    assert locale_for("", "Welcome back") == "en_US"


def test_values_match_what_each_field_is_for():
    gen = TestData("en_US", seed=3)
    assert gen.semantic(field(label="First name")) == "first_name"
    assert gen.semantic(field(label="Last name")) == "last_name"
    assert re.fullmatch(r"\+1555\d{7}", gen.valid(field(type="tel", label="Mobile number")))
    assert re.fullmatch(r"09\d{9}", gen.valid(field(type="tel", placeholder="09123456789")))
    assert re.fullmatch(r"\d{9}", gen.valid(field(label="National ID")))
    assert gen.valid(field(label="Postal code"))


def test_rules_from_the_code_shape_values_and_violations():
    rules = {"code": {"required": True, "type": "digits", "length": 6},
             "amount": {"required": True, "type": "integer", "min": 10000, "max": 500000},
             "plan": {"required": True, "in": ["basic", "pro"]}}
    gen = TestData("en_US", rules=rules, values={"nickname": ["Sara"]}, seed=1)
    assert re.fullmatch(r"\d{6}", gen.valid(field(name="code")))
    amount = int(gen.valid(field(name="amount", type="number")))
    assert 10000 <= amount <= 500000
    assert gen.valid(field(name="plan")) == "basic"
    assert gen.valid(field(name="nickname")) == "Sara"
    broken = dict(gen.violations(field(name="code"), limit=6))
    assert broken["left empty although it is required"] == ""
    assert re.fullmatch(r"\d{5}", broken["5 digits instead of 6"])
    assert dict(gen.violations(field(name="amount", type="number"), limit=6))["below the minimum of 10000"] == "9999"
    assert "a value that is not one of the allowed choices" in dict(gen.violations(field(name="plan"), limit=6))


def test_a_pattern_is_satisfied():
    gen = TestData("en_US", seed=2)
    value = gen.valid(field(name="ref", pattern="[A-Z]{2}-[0-9]{4}"))
    assert re.fullmatch(r"[A-Z]{2}-[0-9]{4}", value)
    what = [w for w, _ in gen.violations(field(name="ref", pattern="[A-Z]{2}-[0-9]{4}"))]
    assert what == ["not matching the required format ([A-Z]{2}-[0-9]{4})"]


def test_phone_values_from_tests_are_not_trusted():
    gen = TestData("en_US", values={"phone": ["0912 370-6343", "987654321"]}, seed=4)
    assert re.fullmatch(r"\+1555\d{7}", gen.valid(field(name="phone", type="tel")))


def test_numbers_follow_the_example_in_the_placeholder():
    gen = TestData("en_US", seed=5)
    assert gen.example_number("e.g. 50,000") == 50000
    assert gen.example_number("e.g. 1,250.5") == 1250.5
    amount = int(gen.valid(field(placeholder="e.g. 50,000", inputmode="numeric")))
    assert 25000 <= amount <= 75000
    assert 1 <= int(gen.valid(field(placeholder="e.g. 3", inputmode="numeric"))) <= 5


def test_rules_from_the_code_reach_fields_without_a_name():
    """Single-page apps often render inputs with a label but no name: the rule is found by what the field means."""
    rules = {"name": {"type": "string", "max": 100}, "family": {"type": "string", "max": 100},
             "nickname": {"type": "string", "max": 100}}
    gen = TestData("en_US", rules=rules, seed=1)
    nick = field(label="Display name")
    family = field(label="Last name (as on your ID)")
    assert gen.semantic(nick) == "nickname"
    assert gen.code_rules(nick) == rules["nickname"]
    assert gen.code_rules(family) == rules["family"]
    assert gen.rules_for(nick).maxlength == 100
    assert any(len(value) == 101 for _, value in gen.violations(nick))
    assert gen.code_rules(field(name="other", label="Display name")) == {}  # a named field keeps its own rule only
