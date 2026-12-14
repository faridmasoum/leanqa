"""Form values in the app's language, within each field's rules, and one value per rule that breaks it."""

from __future__ import annotations

import re

from leanqa.engine.testdata import TestData, iran_national_id, locale_for


def field(**values):
    return {"type": "text", "name": "", "label": "", "placeholder": "", "autocomplete": "", "tag": "input", **values}


def test_locale_follows_the_page():
    assert locale_for("fa-IR") == "fa_IR"
    assert locale_for("en", "به برنامه ترک سیگار خوش آمدید؛ گام اول را بردارید") == "fa_IR"
    assert locale_for("de") == "de_DE"
    assert locale_for("", "Welcome back") == "en_US"


def test_national_id_has_a_valid_check_digit():
    import random

    for seed in range(20):
        code = iran_national_id(random.Random(seed))
        digits = list(map(int, code))
        rest = sum(d * (10 - i) for i, d in enumerate(digits[:9])) % 11
        assert digits[9] == (rest if rest < 2 else 11 - rest)


def test_persian_values_match_what_each_field_is_for():
    gen = TestData("fa_IR", seed=3)
    first = gen.valid(field(label="نام"))
    assert re.search(r"[؀-ۿ]", first)
    assert gen.semantic(field(label="نام خانوادگی")) == "last_name"
    assert re.fullmatch(r"09\d{9}", gen.valid(field(type="tel", label="شماره موبایل")))
    assert re.fullmatch(r"9\d{9}", gen.valid(field(type="tel", placeholder="9123456789", maxlength="10")))
    assert re.fullmatch(r"\d{10}", gen.valid(field(label="کد ملی")))
    assert re.fullmatch(r"[1-9]\d{9}", gen.valid(field(label="کد پستی")))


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
    gen = TestData("fa_IR", values={"phone": ["0912 370-6343", "987654321"]}, seed=4)
    assert re.fullmatch(r"09\d{9}", gen.valid(field(name="phone", type="tel")))


def test_numbers_follow_the_example_in_the_placeholder():
    gen = TestData("fa_IR", seed=5)
    assert gen.example_number("مثلاً ۵۰,۰۰۰") == 50000
    assert gen.example_number("e.g. 1,250.5") == 1250.5
    amount = int(gen.valid(field(placeholder="مثلاً ۵۰,۰۰۰", inputmode="numeric")))
    assert 25000 <= amount <= 75000
    assert 1 <= int(gen.valid(field(placeholder="مثلاً ۳", inputmode="numeric"))) <= 5


def test_rules_from_the_code_reach_fields_without_a_name():
    """Single-page apps often render inputs with a label but no name: the rule is found by what the field means."""
    rules = {"name": {"type": "string", "max": 100}, "family": {"type": "string", "max": 100},
             "nickname": {"type": "string", "max": 100}}
    gen = TestData("fa_IR", rules=rules, seed=1)
    nick = field(label="نام مستعار")
    family = field(label="نام خانوادگی (واقعی)")
    assert gen.semantic(nick) == "nickname"
    assert gen.code_rules(nick) == rules["nickname"]
    assert gen.code_rules(family) == rules["family"]
    assert gen.rules_for(nick).maxlength == 100
    assert any(len(value) == 101 for _, value in gen.violations(nick))
    assert gen.code_rules(field(name="other", label="نام مستعار")) == {}  # a named field keeps its own rule only
