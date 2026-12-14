"""Test data the project already contains: seeded accounts, fixed development codes, values its tests send and the
validation rules its code declares.

Read without running anything and without AI. The results let a run sign in and fill forms the way the project's
own developers do, instead of asking the user for details that are already written down in the code. Nothing found
here is ever sent to a model.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .detect import read

MAX_FILES = 400
MAX_VALUES = 6

SEED_PATH = re.compile(
    r"(^|/)(database/(seeders|seeds|factories)|db/seeds?|seeds?|fixtures?|prisma)/|(^|/)(seed|seeds|seeder)[^/]*\.\w+$",
    re.I,
)
CONFIG_PATH = re.compile(r"(^|/)(config|settings|conf)/[^/]+\.(php|py|js|ts|json|ya?ml|rb|exs?)$|(^|/)\.env(\.[\w.]+)?$",
                         re.I)
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|e2e|cypress)/|\.(test|spec)\.\w+$|(^|/)test_[^/]+\.py$", re.I)
RULES_PATH = re.compile(r"(^|/)(Requests?|Validators?|validation|schemas?|forms?)/(.+/)?[^/]+\.(php|ts|tsx|js|py)$|"
                        r"(schema|validation|validator)s?\.(ts|tsx|js)$", re.I)

# Iranian mobiles, international numbers, emails.
PHONE = r"(?:\+?98|0)?9\d{9}|\+\d{10,14}"
EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
IDENT_KEYS = re.compile(r"^(phone|mobile|tel|cell|msisdn|email|e_?mail|username|user_?name|login)$", re.I)
ROLE_WORDS = re.compile(r"super_?admin|admin|manager|staff|editor|demo|test|guest|user|customer|supporter", re.I)
OTP_KEYS = re.compile(r"(fixed|static|test|dev|default|master|bypass|fake|dummy)[_-]?(otp|code|pin|token|verification)"
                      r"|(otp|verification|sms)[_-]?(fixed|static|test|dev|default|code|bypass)", re.I)
CODE_KEYS = re.compile(r"(referral|invite|invitation|promo|coupon|voucher)[_-]?code|^code$", re.I)
SECRET_KEYS = re.compile(r"password|passwd|secret|token|api_?key", re.I)

# `'key' => 'value'`, `key: 'value'`, `"key": "value"`, `key = 'value'`, `KEY=value`
PAIR = re.compile(r"""['"]?([A-Za-z_][\w-]{1,40})['"]?\s*(?:=>|:|=)\s*['"]([^'"\n]{1,80})['"]""")
ENV_PAIR = re.compile(r"^([A-Z][A-Z0-9_]{2,60})=([^\s#]{1,80})", re.M)
CODE_LITERAL = re.compile(r"^\d{4,8}$")


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _norm_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "_", key.lower()).strip("_")


def _role_near(text: str, at: int) -> str:
    window = text[max(0, at - 600): at + 300]
    found = ROLE_WORDS.findall(window)
    if not found:
        return ""
    ranked = sorted(set(w.lower().replace("_", "") for w in found),
                    key=lambda w: ["superadmin", "admin", "manager", "staff", "editor", "supporter", "demo", "test",
                                   "customer", "user", "guest"].index(w) if w in
                    ["superadmin", "admin", "manager", "staff", "editor", "supporter", "demo", "test", "customer",
                     "user", "guest"] else 99)
    return ranked[0]


def _accounts(root: Path, path: Path, text: str, out: list[dict[str, Any]]) -> None:
    rel = _rel(root, path)
    for match in PAIR.finditer(text):
        key, value = match.group(1), match.group(2).strip()
        if not IDENT_KEYS.match(key):
            continue
        if not (re.fullmatch(PHONE, value) or re.fullmatch(EMAIL, value) or (len(value) >= 3 and "@" not in value
                                                                               and "phone" not in key.lower()
                                                                               and re.fullmatch(r"[\w.-]+", value))):
            continue
        if value.lower().endswith(("example.com", "example.org", "test.com")) and "@" in value and "factory" in rel.lower():
            continue  # factory defaults are random people, not accounts that exist
        kind = "phone" if re.fullmatch(PHONE, value) else "email" if "@" in value else "username"
        if any(a["identifier"] == value for a in out):
            continue
        out.append({"identifier": value, "kind": kind, "role": _role_near(text, match.start()), "source": rel})


def _otp_codes(root: Path, path: Path, text: str, out: list[dict[str, Any]]) -> None:
    rel = _rel(root, path)
    pairs = list(PAIR.finditer(text)) + list(ENV_PAIR.finditer(text))
    for match in pairs:
        key, value = match.group(1), match.group(2).strip().strip("'\"")
        if OTP_KEYS.search(key) and CODE_LITERAL.match(value) and not any(c["code"] == value for c in out):
            out.append({"code": value, "source": f"{rel} ({key})"})


def _named_codes(root: Path, path: Path, text: str, out: list[dict[str, Any]]) -> None:
    rel = _rel(root, path)
    for match in PAIR.finditer(text):
        key, value = match.group(1), match.group(2).strip()
        if not CODE_KEYS.search(key) or not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", value):
            continue
        window = text[max(0, match.start() - 300): match.start()].lower()
        kind = next((w for w in ("referral", "invite", "invitation", "promo", "coupon", "voucher") if w in key.lower()
                     or w in window), "")
        if not kind or any(c["code"] == value for c in out):
            continue
        out.append({"kind": "invite" if kind in ("referral", "invitation", "invite") else kind, "code": value,
                    "source": rel})


# Values the project's own tests send: `postJson('/x', ['phone' => '0912...'])`, `{ phone: '0912...' }`.
def _test_values(text: str, out: dict[str, list[str]]) -> None:
    for match in PAIR.finditer(text):
        key, value = _norm_key(match.group(1)), match.group(2).strip()
        if len(key) < 2 or SECRET_KEYS.search(key) or key in ("type", "method", "url", "path", "name_attr", "id",
                                                              "class", "classname", "role", "key", "status",
                                                              "message", "error", "content_type", "accept"):
            continue
        if not value or value.startswith(("/", "http", "$", "{")) or len(value) > 60:
            continue
        values = out.setdefault(key, [])
        if value not in values and len(values) < MAX_VALUES:
            values.append(value)


# --- validation rules -----------------------------------------------------------------------------------------------
LARAVEL_RULE = re.compile(r"""['"]([\w.*]+)['"]\s*=>\s*(\[[^\]]*\]|['"][^'"]*['"])""", re.S)
ZOD_FIELD = re.compile(r"""(\w+)\s*:\s*z\s*\.\s*(string|number|boolean|coerce\.\w+|enum)\s*\(([^)]*)\)((?:\s*\.\s*\w+\([^()]*(?:\([^()]*\)[^()]*)*\))*)""")


def _laravel_rules(spec: str) -> dict[str, Any]:
    parts: list[str] = []
    if spec.startswith("["):
        parts = [p for p in re.findall(r"""['"]([^'"]+)['"]""", spec)]
    else:
        parts = spec.strip("'\"").split("|")
    rule: dict[str, Any] = {}
    for part in parts:
        name, _, arg = part.partition(":")
        name = name.strip().lower()
        if name in ("required", "nullable", "sometimes", "accepted"):
            rule[name] = True
        elif name in ("string", "integer", "numeric", "boolean", "email", "date", "url", "digits", "alpha",
                      "alpha_num", "alpha_dash", "uuid", "array"):
            rule["type"] = name
            if name == "digits" and arg.isdigit():
                rule["length"] = int(arg)
        elif name in ("min", "max", "size") and re.fullmatch(r"-?\d+(\.\d+)?", arg):
            rule[name] = float(arg) if "." in arg else int(arg)
        elif name == "between" and "," in arg:
            low, high = arg.split(",", 1)
            if low.strip().isdigit() and high.strip().isdigit():
                rule["min"], rule["max"] = int(low), int(high)
        elif name == "digits_between" and "," in arg:
            low, high = arg.split(",", 1)
            if low.strip().isdigit() and high.strip().isdigit():
                rule["type"], rule["min_digits"], rule["max_digits"] = "digits", int(low), int(high)
        elif name == "in":
            rule["in"] = [v.strip() for v in arg.split(",") if v.strip()][:20]
        elif name == "regex" and arg:
            body = arg.strip()
            m = re.match(r"^(.)(.*)\1([a-z]*)$", body, re.S)
            rule["regex"] = m.group(2) if m else body
        elif name == "confirmed":
            rule["confirmed"] = True
    return rule


def _zod_rules(kind: str, args: str, chain: str) -> dict[str, Any]:
    rule: dict[str, Any] = {"required": ".optional(" not in chain and ".nullish(" not in chain}
    if kind.startswith("number") or kind.endswith("number"):
        rule["type"] = "numeric"
    elif kind == "enum":
        rule["in"] = re.findall(r"""['"]([^'"]+)['"]""", args)[:20]
    else:
        rule["type"] = "string"
    for name, arg in re.findall(r"\.(\w+)\(([^()]*(?:\([^()]*\)[^()]*)*)\)", chain):
        arg = arg.split(",")[0].strip()
        if name in ("min", "max", "length") and re.fullmatch(r"-?\d+", arg):
            rule["length" if name == "length" else name] = int(arg)
        elif name == "email":
            rule["type"] = "email"
        elif name == "url":
            rule["type"] = "url"
        elif name == "regex":
            m = re.match(r"^/(.*)/[a-z]*$", arg, re.S)
            if m:
                rule["regex"] = m.group(1)
    return rule


def _merge_rule(out: dict[str, dict[str, Any]], field: str, rule: dict[str, Any]) -> None:
    """The first form that declares a field wins; later ones only add what it did not say."""
    rule = {k: v for k, v in rule.items() if v not in ([], "", None)}
    if not rule:
        return
    target = out.setdefault(_norm_key(field), {})
    for key, value in rule.items():
        target.setdefault(key, value)
    if target.get("required") and target.get("nullable"):
        target.pop("nullable")


def _rules(text: str, suffix: str, out: dict[str, dict[str, Any]]) -> None:
    if suffix == ".php" and "rules" in text:
        start = text.find("function rules")
        body = text[start:] if start >= 0 else ""
        for match in LARAVEL_RULE.finditer(body[:8000]):
            field = match.group(1).split(".")[0]
            if not field or field == "*":
                continue
            _merge_rule(out, field, _laravel_rules(match.group(2)))
    elif suffix in (".ts", ".tsx", ".js", ".jsx") and "z." in text:
        for match in ZOD_FIELD.finditer(text):
            _merge_rule(out, match.group(1), _zod_rules(match.group(2), match.group(3), match.group(4) or ""))


def find_data(root: Path, files: list[Path]) -> dict[str, Any]:
    """Accounts, fixed codes, test values and validation rules found in ``files``. Never raises."""
    accounts: list[dict[str, Any]] = []
    otp: list[dict[str, Any]] = []
    codes: list[dict[str, Any]] = []
    values: dict[str, list[str]] = {}
    rules: dict[str, dict[str, Any]] = {}
    seen = 0
    env_files = [root / name for name in (".env", ".env.local", ".env.development", ".env.testing", ".env.example")]
    candidates = [p for p in env_files if p.is_file()] + list(files)
    for path in candidates:
        if seen >= MAX_FILES:
            break
        rel = _rel(root, path)
        is_seed, is_config, is_test = bool(SEED_PATH.search(rel)), bool(CONFIG_PATH.search(rel)), bool(TEST_PATH.search(rel))
        is_rules = bool(RULES_PATH.search(rel)) and not is_test
        if not (is_seed or is_config or is_test or is_rules):
            continue
        if "node_modules" in rel or "vendor/" in rel:
            continue
        try:
            text = read(path)
        except Exception:
            continue
        if not text:
            continue
        seen += 1
        try:
            if is_seed:
                _accounts(root, path, text, accounts)
                _named_codes(root, path, text, codes)
            if is_config or is_seed or is_test:
                _otp_codes(root, path, text, otp)
            if is_test:
                _test_values(text, values)
                if re.search(r"verify|otp|login|sign", rel, re.I):
                    _named_codes(root, path, text, codes)
            if is_rules:
                _rules(text, path.suffix.lower(), rules)
        except Exception:
            continue
    # A code that tests send with an OTP-shaped key (`'code' => '123456'` next to verify-otp) also counts.
    for key in ("code", "otp", "otp_code", "verification_code"):
        for value in values.get(key, []):
            if CODE_LITERAL.match(value) and not any(c["code"] == value for c in otp):
                otp.append({"code": value, "source": f"tests ({key})"})
    rank = {"superadmin": 0, "admin": 1, "demo": 2, "test": 3, "user": 4}
    accounts.sort(key=lambda a: (0 if a["source"].lower().find("factor") < 0 else 1, rank.get(a["role"], 5)))
    return {"accounts": accounts[:12], "otp": otp[:4], "codes": codes[:6], "field_values": values, "rules": rules}


def signin_candidates(data: dict[str, Any] | None) -> dict[str, list[tuple[str, str]]]:
    """Values worth trying on a sign-in screen, best first: ``kind -> [(value, where it came from)]``."""
    data = data or {}
    out: dict[str, list[tuple[str, str]]] = {"identifier": [], "otp": [], "extra": []}
    for account in data.get("accounts") or []:
        out["identifier"].append((account["identifier"], account["source"]))
    for code in data.get("otp") or []:
        out["otp"].append((code["code"], code["source"]))
    for code in data.get("codes") or []:
        if code.get("kind") == "invite":
            out["extra"].append((code["code"], code["source"]))
    return out


__all__ = ["find_data", "signin_candidates"]
