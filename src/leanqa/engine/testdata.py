"""Realistic test values for form fields, in the app's language and within the rules each field states.

A field is understood from what the page says about it (type, name, label, placeholder, autocomplete, inputmode,
min/max, length, pattern) and from the validation rules read from the project's code (``analysis.data.rules``).
Values come from Faker in the app's locale; a ``pattern`` is satisfied with rstr's regex generator and checked
before use. For each rule a field states, :func:`TestData.violations` gives one value that breaks exactly that
rule, so the form tests can check that the app refuses it and says why.
"""

from __future__ import annotations

import datetime as dt
import random
import re
import string
from dataclasses import dataclass, field
from typing import Any

PERSIAN_CHARS = re.compile(r"[؀-ۿ]")
HEBREW_CHARS = re.compile(r"[֐-׿]")
CYRILLIC_CHARS = re.compile(r"[Ѐ-ӿ]")
CJK_CHARS = re.compile(r"[一-鿿]")
KANA_CHARS = re.compile(r"[぀-ヿ]")
LOCALES = {
    "fa": "fa_IR", "ar": "ar_SA", "he": "he_IL", "de": "de_DE", "fr": "fr_FR", "es": "es_ES", "it": "it_IT",
    "pt": "pt_BR", "nl": "nl_NL", "tr": "tr_TR", "ru": "ru_RU", "uk": "uk_UA", "pl": "pl_PL", "zh": "zh_CN",
    "ja": "ja_JP", "ko": "ko_KR", "hi": "hi_IN", "id": "id_ID", "sv": "sv_SE", "en": "en_US",
}
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
PERSIAN_ONLY = re.compile(r"[پچژگکی]")  # letters Arabic does not use

# What a field is for, recognised from its words (English and Persian). The first match wins.
SEMANTICS: list[tuple[str, re.Pattern[str]]] = [
    ("otp", re.compile(r"one-time-code|\botp\b|verification|verify|کد ?(تایید|تأیید|فعال ?سازی|یک ?بار)", re.I)),
    ("email", re.compile(r"e-?mail|ایمیل|پست الکترونیک", re.I)),
    ("password", re.compile(r"password|passwd|رمز ?عبور|گذرواژه", re.I)),
    ("national_id", re.compile(r"national[-_ ]?(id|code)|melli|ssn|کد ?ملی|شماره ?ملی", re.I)),
    ("postal_code", re.compile(r"postal|zip|post ?code|کد ?پستی", re.I)),
    ("invite", re.compile(r"referr|invit|promo|coupon|voucher|معرف|دعوت|تخفیف", re.I)),
    ("phone", re.compile(r"phone|mobile|\btel\b|cell|msisdn|موبایل|همراه|تلفن|شماره ?(تماس|موبایل|همراه)", re.I)),
    ("nickname", re.compile(r"nick[-_ ]?name|alias|display[-_ ]?name|نام ?مستعار|لقب", re.I)),
    ("first_name", re.compile(r"first[-_ ]?name|given[-_ ]?name|fname|^name ?first|(?<!خانوادگی)\bنام\b(?! ?خانوادگی)(?! ?کاربری)", re.I)),
    ("last_name", re.compile(r"last[-_ ]?name|family|surname|lname|نام ?خانوادگی|فامیل", re.I)),
    ("username", re.compile(r"user[-_ ]?name|login|نام ?کاربری", re.I)),
    ("full_name", re.compile(r"full[-_ ]?name|your name|^name$|\bname\b|nickname|اسم|نام ?(و|کامل)|نام", re.I)),
    ("company", re.compile(r"company|organi[sz]ation|business|شرکت|سازمان", re.I)),
    ("city", re.compile(r"\bcity\b|town|شهر", re.I)),
    ("address", re.compile(r"address|street|آدرس|نشانی", re.I)),
    ("age", re.compile(r"\bage\b|سن\b", re.I)),
    ("amount", re.compile(r"amount|price|cost|sum|مبلغ|قیمت|هزینه", re.I)),
    ("url", re.compile(r"url|website|link|وب ?سایت|لینک", re.I)),
    ("title", re.compile(r"title|subject|عنوان|موضوع", re.I)),
    ("search", re.compile(r"search|query|جستجو", re.I)),
]


# Rule names a field of each meaning usually has in the code (Laravel requests, zod schemas...).
RULE_KEYS: dict[str, tuple[str, ...]] = {
    "first_name": ("first_name", "firstname", "name"),
    "last_name": ("last_name", "lastname", "family", "surname"),
    "full_name": ("name", "full_name", "fullname"),
    "nickname": ("nickname", "nick_name", "alias", "display_name"),
    "username": ("username", "user_name", "login"),
    "email": ("email", "mail"),
    "phone": ("phone", "mobile", "tel", "cellphone"),
    "password": ("password",),
    "national_id": ("national_id", "national_code", "melli_code"),
    "postal_code": ("postal_code", "zip", "zipcode", "post_code"),
    "city": ("city",),
    "address": ("address", "street"),
    "invite": ("referral_code", "invite_code", "referral", "code"),
    "age": ("age",),
    "amount": ("amount", "price"),
    "title": ("title", "subject"),
    "message": ("message", "body", "description", "text"),
}


@dataclass
class Rules:
    """What a field accepts, from the page and the project's validation rules together."""

    required: bool = False
    kind: str = "text"  # the input type
    min: float | None = None
    max: float | None = None
    step: float | None = None
    minlength: int | None = None
    maxlength: int | None = None
    pattern: str | None = None
    choices: list[str] = field(default_factory=list)
    digits: int | None = None  # exactly this many digits (Laravel `digits:6`)
    numeric: bool = False
    dom_maxlength: bool = False  # the browser itself stops longer input


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:g}"


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", (key or "").lower()).strip("_")


def locale_for(lang: str = "", text: str = "") -> str:
    """The Faker locale for a page: its ``lang`` attribute, or else the script most of its text is written in."""
    code = (lang or "").lower().replace("_", "-")
    if code:
        if code in ("fa", "fa-ir", "per") or code.startswith("fa-"):
            return "fa_IR"
        base = code.split("-")[0]
        if base in LOCALES:
            if base == "en" or base == "ar":
                pass  # many Persian sites keep lang="en" or "ar": the text decides below
            else:
                return LOCALES[base]
    sample = text[:4000]
    if PERSIAN_CHARS.search(sample):
        arabic_letters = len(PERSIAN_CHARS.findall(sample))
        latin = len(re.findall(r"[A-Za-z]", sample))
        if arabic_letters >= latin * 0.3:
            return "fa_IR" if PERSIAN_ONLY.search(sample) else "ar_SA"
    if HEBREW_CHARS.search(sample):
        return "he_IL"
    if CYRILLIC_CHARS.search(sample):
        return "ru_RU"
    if KANA_CHARS.search(sample):
        return "ja_JP"
    if CJK_CHARS.search(sample):
        return "zh_CN"
    base = code.split("-")[0] if code else "en"
    return LOCALES.get(base, "en_US")


def iran_national_id(rng: random.Random) -> str:
    """A 10-digit Iranian national id with a correct check digit."""
    while True:
        digits = [rng.randint(0, 9) for _ in range(9)]
        if len(set(digits)) == 1:
            continue
        total = sum(d * (10 - i) for i, d in enumerate(digits))
        rest = total % 11
        check = rest if rest < 2 else 11 - rest
        return "".join(map(str, digits)) + str(check)


class TestData:
    """Values for the fields of one app. ``rules`` and ``values`` come from the project's code (may be empty)."""

    __test__ = False  # not a pytest class

    def __init__(self, locale: str = "en_US", rules: dict[str, dict[str, Any]] | None = None,
                 values: dict[str, list[str]] | None = None, seed: int | None = None):
        self.locale = locale
        self.rules = {_norm(k): v for k, v in (rules or {}).items()}
        self.values = values or {}
        self.rng = random.Random(seed)
        self._faker: Any = None

    @property
    def persian(self) -> bool:
        return self.locale.startswith("fa")

    @property
    def faker(self) -> Any:
        if self._faker is None:
            try:
                from faker import Faker

                self._faker = Faker(self.locale)
                self._faker.seed_instance(self.rng.randint(0, 2**31))
            except Exception:  # an unknown locale or Faker missing: plain values below
                self._faker = False
        return self._faker

    # --- understanding a field ------------------------------------------------------------------------------------
    @staticmethod
    def words(item: dict[str, Any]) -> str:
        return " ".join(str(item.get(k) or "") for k in ("name", "label", "placeholder", "autocomplete")).strip()

    def semantic(self, item: dict[str, Any]) -> str:
        kind = (item.get("type") or "text").lower()
        auto = (item.get("autocomplete") or "").lower()
        if kind in ("email", "password", "url", "date", "time", "datetime-local", "month", "week", "color",
                    "range", "number", "search"):
            return {"datetime-local": "datetime"}.get(kind, kind)
        if kind == "tel":
            return "phone"
        auto_map = {"given-name": "first_name", "family-name": "last_name", "name": "full_name", "email": "email",
                    "tel": "phone", "tel-national": "phone", "username": "username", "postal-code": "postal_code",
                    "street-address": "address", "address-line1": "address", "address-level2": "city",
                    "organization": "company", "one-time-code": "otp", "url": "url", "bday": "date",
                    "new-password": "password", "current-password": "password"}
        if auto in auto_map:
            return auto_map[auto]
        hint = self.words(item)
        for name, pattern in SEMANTICS:
            if pattern.search(hint):
                return name
        if item.get("tag") == "textarea" or kind == "textarea":
            return "message"
        if item.get("inputmode") in ("numeric", "decimal"):
            return "number"
        return "text"

    def code_rules(self, item: dict[str, Any]) -> dict[str, Any]:
        """The project's validation rule for this field: by its name, or (fields without a name, common in
        single-page apps) by what it means, e.g. a «نام مستعار» field and a ``nickname`` rule."""
        by_name = self.rules.get(_norm(item.get("name") or ""))
        if by_name or item.get("name"):
            return by_name or {}
        for key in RULE_KEYS.get(self.semantic(item), ()):
            if key in self.rules:
                return self.rules[key]
        return {}

    def rules_for(self, item: dict[str, Any]) -> Rules:
        kind = (item.get("type") or "text").lower()
        rules = Rules(required=bool(item.get("required")), kind=kind)
        rules.min, rules.max, rules.step = _num(item.get("min")), _num(item.get("max")), _num(item.get("step"))
        low, high = _num(item.get("minlength")), _num(item.get("maxlength"))
        rules.minlength = int(low) if low and low > 0 else None
        rules.maxlength = int(high) if high and high > 0 else None
        rules.dom_maxlength = rules.maxlength is not None
        rules.pattern = item.get("pattern") or None
        rules.numeric = kind in ("number", "range") or item.get("inputmode") in ("numeric", "decimal")
        code = self.code_rules(item)
        if code:
            rules.required = rules.required or bool(code.get("required"))
            ctype = code.get("type")
            numeric = ctype in ("integer", "numeric")
            if ctype == "digits":
                rules.numeric = True
                if code.get("length"):
                    rules.digits = int(code["length"])
                if code.get("min_digits"):
                    rules.minlength = rules.minlength or int(code["min_digits"])
                if code.get("max_digits"):
                    rules.maxlength = rules.maxlength or int(code["max_digits"])
            if numeric:
                rules.numeric = True
                if rules.min is None and code.get("min") is not None:
                    rules.min = float(code["min"])
                if rules.max is None and code.get("max") is not None:
                    rules.max = float(code["max"])
            elif ctype not in ("boolean", "array"):
                if rules.minlength is None and isinstance(code.get("min"), int):
                    rules.minlength = int(code["min"])
                if rules.maxlength is None and isinstance(code.get("max"), int):
                    rules.maxlength = int(code["max"])
            if not rules.pattern and code.get("regex"):
                rules.pattern = str(code["regex"]).lstrip("^").rstrip("$")
            if code.get("in"):
                rules.choices = [str(c) for c in code["in"]]
        return rules

    # --- valid values -----------------------------------------------------------------------------------------------
    def _f(self, method: str, fallback: str) -> str:
        faker = self.faker
        if faker:
            try:
                return str(getattr(faker, method)())
            except Exception:
                pass
        return fallback

    def _mobile(self, item: dict[str, Any], rules: Rules) -> str:
        hint = self.words(item)
        placeholder = item.get("placeholder") or ""
        local = rules.maxlength == 10 or placeholder.strip().startswith("9") or "9xx" in placeholder.lower()
        if self.persian or PERSIAN_CHARS.search(hint) or placeholder.startswith("09") or "09" in (rules.pattern or ""):
            body = "9" + self.rng.choice(["12", "13", "19", "35", "36", "01", "02", "21"]) + \
                "".join(self.rng.choices(string.digits, k=7))
            return body if local else "0" + body
        if self.faker and self.locale != "en_US":
            number = self._f("phone_number", "")
            digits = re.sub(r"[^\d+]", "", number)
            if 7 <= len(digits.lstrip("+")) <= 15:
                return digits
        return "+1555" + "".join(self.rng.choices(string.digits, k=7))

    @staticmethod
    def example_number(text: str) -> float | None:
        """The number a placeholder gives as an example ("e.g. 50,000", "مثلاً ۵۰٬۰۰۰"), with any digits."""
        digits = (text or "").translate(DIGITS)
        match = re.search(r"\d[\d,٬'\s]*(?:[.٫]\d+)?", digits)
        if not match:
            return None
        return _num(re.sub(r"[,٬'\s]", "", match.group(0)).replace("٫", "."))

    def _number(self, rules: Rules, semantic: str, example: float | None = None) -> str:
        if example is not None and example > 0 and rules.min is None and rules.max is None:
            # Same size as the example the page gives: 50,000 suggests an amount, 3 a count.
            value = float(self.rng.randint(max(1, int(example * 0.5)), max(1, int(example * 1.5))))
            if example >= 1000:
                value = round(value, -2)
            return _fmt(value)
        low = rules.min if rules.min is not None else (18 if semantic == "age" else 1)
        high = rules.max if rules.max is not None else max(low, 30 if semantic == "age" else low + 99)
        if semantic == "amount" and rules.min is not None:
            value = low
        else:
            value = float(self.rng.randint(int(low), int(max(low, min(high, low + 50)))))
        if rules.step and rules.step > 0:
            value = low + round((value - low) / rules.step) * rules.step
        value = min(max(value, low), high)
        return _fmt(value)

    def _fit(self, value: str, rules: Rules) -> str:
        """Make a value respect length and digit rules."""
        if rules.digits:
            only = re.sub(r"\D", "", value) or "".join(self.rng.choices(string.digits, k=rules.digits))
            value = (only * rules.digits)[: rules.digits]
        if rules.minlength and len(value) < rules.minlength:
            pad = "x" if not rules.numeric else "1"
            value = value + pad * (rules.minlength - len(value))
        if rules.maxlength and len(value) > rules.maxlength:
            value = value[: rules.maxlength].rstrip()
            if rules.minlength and len(value) < rules.minlength:
                value = value + "x" * (rules.minlength - len(value))
        return value

    def _matches(self, value: str, pattern: str | None) -> bool:
        if not pattern:
            return True
        try:
            return re.fullmatch(pattern, value) is not None
        except re.error:
            return True  # a pattern Python cannot read is not held against a value

    def _from_pattern(self, pattern: str, rules: Rules) -> str | None:
        try:
            import rstr
        except Exception:
            return None
        for _ in range(25):
            try:
                value = rstr.xeger(pattern)
            except Exception:
                return None
            value = value.replace("\n", "")
            if rules.maxlength and len(value) > rules.maxlength:
                continue
            if rules.minlength and len(value) < rules.minlength:
                continue
            if self._matches(value, pattern):
                return value
        return None

    def from_code(self, item: dict[str, Any], rules: Rules) -> str | None:
        """A value the project's own tests send for a field of this name, when it fits the field's rules.

        Not for phones, emails and codes: tests send wrong ones on purpose, and those are generated reliably."""
        if self.semantic(item) in ("phone", "email", "password", "otp", "national_id", "postal_code"):
            return None
        for value in self.values.get(_norm(item.get("name") or ""), []):
            if self._accepts(value, rules, self.semantic(item)):
                return value
        return None

    def _accepts(self, value: str, rules: Rules, semantic: str) -> bool:
        if rules.digits and not re.fullmatch(rf"\d{{{rules.digits}}}", value):
            return False
        if rules.minlength and len(value) < rules.minlength:
            return False
        if rules.maxlength and len(value) > rules.maxlength:
            return False
        if rules.numeric:
            number = _num(value)
            if number is None or (rules.min is not None and number < rules.min) or \
                    (rules.max is not None and number > rules.max):
                return False
        if rules.choices and value not in rules.choices:
            return False
        if semantic == "email" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            return False
        if semantic == "phone" and not re.fullmatch(r"\+?\d{7,15}", re.sub(r"[\s-]", "", value)):
            return False
        return self._matches(value, rules.pattern)

    def valid(self, item: dict[str, Any]) -> str | None:
        """A value the field should accept, or ``None`` for fields that are chosen rather than typed."""
        kind = (item.get("type") or "text").lower()
        if kind in ("checkbox", "radio", "select", "file", "hidden") or item.get("tag") == "select":
            return None
        rules = self.rules_for(item)
        semantic = self.semantic(item)
        known = self.from_code(item, rules)
        if known is not None:
            return known
        if rules.choices:
            return rules.choices[0]
        value = self._generate(item, rules, semantic)
        value = self._fit(value, rules)
        if rules.pattern and not self._matches(value, rules.pattern):
            fitted = self._from_pattern(rules.pattern, rules)
            if fitted is not None:
                value = fitted
        return value

    def _generate(self, item: dict[str, Any], rules: Rules, semantic: str) -> str:
        token = "".join(self.rng.choices(string.ascii_lowercase, k=6))
        today = dt.date.today()
        if rules.digits and semantic not in ("phone",):
            return "".join(self.rng.choices(string.digits, k=rules.digits))
        if semantic == "email":
            return f"leanqa.{token}@example.com"
        if semantic == "password":
            return "LeanQA-test-1!"
        if semantic in ("number", "range", "age", "amount") or (rules.numeric and semantic not in ("phone", "otp",
                                                                                                 "postal_code",
                                                                                                 "national_id")):
            return self._number(rules, semantic, self.example_number(item.get("placeholder") or ""))
        if semantic == "phone":
            return self._mobile(item, rules)
        if semantic == "otp":
            length = rules.digits or rules.maxlength if (rules.maxlength or 0) <= 8 else 6
            return "".join(self.rng.choices(string.digits, k=length or 6))
        if semantic == "national_id":
            return iran_national_id(self.rng) if self.persian else "".join(self.rng.choices(string.digits, k=9))
        if semantic == "postal_code":
            if self.persian:
                return "".join(self.rng.choices("13456789", k=10))
            return self._f("postcode", "94107")
        if semantic == "url":
            return "https://example.com"
        if semantic == "date":
            return today.isoformat()
        if semantic == "time":
            return "10:30"
        if semantic == "datetime":
            return dt.datetime.now().strftime("%Y-%m-%dT10:30")
        if semantic == "month":
            return today.strftime("%Y-%m")
        if semantic == "week":
            return f"{today.isocalendar()[0]}-W{today.isocalendar()[1]:02d}"
        if semantic == "color":
            return "#336699"
        if semantic == "first_name":
            return self._f("first_name", "Alex")
        if semantic == "last_name":
            return self._f("last_name", "Morgan")
        if semantic == "full_name":
            return self._f("name", "Alex Morgan")
        if semantic == "nickname":
            return self._f("first_name", "Alex")
        if semantic == "username":
            return f"leanqa_{token}"
        if semantic == "company":
            return self._f("company", "LeanQA Ltd")
        if semantic == "city":
            return self._f("city", "Springfield")
        if semantic == "address":
            return self._f("street_address", "12 Main Street")
        if semantic == "invite":
            return token.upper()[:5]
        if semantic == "search":
            return "تست" if self.persian else "test"
        if semantic == "title":
            return self._sentence(4)
        if semantic == "message":
            return self._sentence(14)
        return self._sentence(3)

    def _sentence(self, words: int) -> str:
        faker = self.faker
        if faker:
            try:
                return str(faker.sentence(nb_words=words)).rstrip(".")
            except Exception:
                pass
        return " ".join(["LeanQA", "test"] + ["".join(self.rng.choices(string.ascii_lowercase, k=5))
                                               for _ in range(max(1, words - 2))])

    # --- values that break one rule ---------------------------------------------------------------------------------
    def violations(self, item: dict[str, Any], limit: int = 3) -> list[tuple[str, str]]:
        """``(what, value)`` pairs, each breaking exactly one rule the field states or clearly implies."""
        kind = (item.get("type") or "text").lower()
        if kind in ("checkbox", "radio", "select", "hidden", "search", "color", "range", "file") or \
                item.get("tag") == "select":
            return []
        rules = self.rules_for(item)
        semantic = self.semantic(item)
        out: list[tuple[str, str]] = []
        if rules.required:
            out.append(("left empty although it is required", ""))
        if semantic == "email":
            out.append(("an address without @", "not-an-email"))
        elif semantic == "url":
            out.append(("text that is not an address", "not a url"))
        elif semantic == "phone":
            out.append(("letters instead of a phone number", "phone!!"))
            valid = self._mobile(item, rules)
            out.append(("a phone number that is too short", valid[: max(3, len(valid) // 2)]))
        elif semantic == "national_id" and self.persian:
            good = iran_national_id(self.rng)
            bad = good[:-1] + str((int(good[-1]) + 1) % 10)
            out.append(("a national id with a wrong check digit", bad))
        if rules.digits:
            out.append((f"{rules.digits - 1} digits instead of {rules.digits}",
                        "".join(self.rng.choices(string.digits, k=max(1, rules.digits - 1)))))
            out.append(("letters where only digits are allowed", "abc" + "1" * max(0, rules.digits - 3)))
        if rules.numeric and semantic not in ("phone",):
            if rules.min is not None:
                out.append((f"below the minimum of {_fmt(rules.min)}", _fmt(rules.min - (rules.step or 1))))
            if rules.max is not None:
                out.append((f"above the maximum of {_fmt(rules.max)}", _fmt(rules.max + (rules.step or 1))))
        if rules.minlength and rules.minlength > 1 and not rules.digits and kind not in ("number", "date", "time"):
            out.append((f"shorter than {rules.minlength} characters", self._sentence(3)[: rules.minlength - 1]
                        or "x" * (rules.minlength - 1)))
        if rules.maxlength and not rules.dom_maxlength and not rules.digits and kind not in ("number", "date"):
            out.append((f"longer than {rules.maxlength} characters", "x" * (rules.maxlength + 1)))
        if rules.choices:
            out.append(("a value that is not one of the allowed choices", "leanqa-not-a-choice"))
        if rules.pattern and kind not in ("number", "date", "time"):
            bad = "~~ ~~"
            if self._matches(bad, rules.pattern):
                bad = "\u0000"
            out.append((f"not matching the required format ({rules.pattern[:40]})", bad))
        seen: set[str] = set()
        unique = []
        for what, value in out:
            if value in seen:
                continue
            seen.add(value)
            unique.append((what, value))
        return unique[:limit]

    def invalid(self, item: dict[str, Any]) -> str | None:
        """One wrong value for the field (the first violation that is not "left empty"), or a long text."""
        for _what, value in self.violations(item, limit=6):
            if value:
                return value
        kind = (item.get("type") or "text").lower()
        if kind in ("text", "search", "textarea"):
            return "A" * 5000
        return self.valid(item)


def for_run(ctx: Any, locale: str) -> TestData:
    """The run's generator for ``locale`` (one per run and locale), using the rules and values read from the code."""
    cache = getattr(ctx, "_testdata", None)
    if cache is None:
        cache = {}
        try:
            ctx._testdata = cache
        except Exception:
            pass
    if locale not in cache:
        data = ((ctx.project or {}).get("analysis") or {}).get("data") or {}
        cache[locale] = TestData(locale, rules=data.get("rules") or {}, values=data.get("field_values") or {})
    return cache[locale]


PAGE_LANGUAGE = r"""
() => ({ lang: document.documentElement.getAttribute('lang') || '', dir: document.documentElement.dir || document.body?.dir || '',
         text: (document.body ? document.body.innerText : '').slice(0, 4000) })
"""


async def page_locale(page: Any, ctx: Any) -> str:
    """The locale of the app under test, detected once per run from the first page it is asked about."""
    known = getattr(ctx, "data_locale", "")
    if known:
        return known
    try:
        info = await page.evaluate(PAGE_LANGUAGE)
        locale = locale_for(info.get("lang") or "", info.get("text") or "")
    except Exception:
        return "en_US"
    try:
        ctx.data_locale = locale
        ctx.log(f"test data is written for the app's language: {locale}")
    except Exception:
        pass
    return locale


__all__ = ["TestData", "Rules", "locale_for", "iran_national_id", "for_run", "page_locale"]
