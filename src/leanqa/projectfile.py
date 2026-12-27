"""The project file (``leanqa.yml``): what a project declares so a run never has to stop and ask.

It lives in the tested project's own repository, next to its code, and holds no secret: accounts name the
environment variables that hold their values. The same structure can be passed to ``run_project`` /
``test_website`` as ``settings``; those values win over the file.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .load.model import LoadSection

log = logging.getLogger("leanqa.projectfile")

FILE_NAMES = ("leanqa.yml", "leanqa.yaml", ".leanqa.yml", ".leanqa.yaml")
SEVERITIES = ("critical", "high", "medium", "low", "info")
LOCAL_HOSTS = ["localhost", "127.0.0.1"]
SIGNIN_PRESETS = {
    "wordpress": {"login_url": "/wp-login.php", "check_url": "/wp-admin/profile.php", "identifier": "#user_login",
                  "password": "#user_pass", "submit": "#wp-submit", "success": "#wpadminbar"},
}
SECRET_KEYS = {"password", "identifier", "user", "username", "email", "otp", "code", "token", "secret", "pass"}


class ProjectFileError(ValueError):
    """The project file (or the ``settings`` argument) cannot be used; the message says what to change."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppSpec(_Strict):
    manage: bool | None = None  # may LeanQA start and stop the app itself
    start: str = ""  # the command that serves the app; {port}, {tmp} and {project} are filled in
    ready_url: str = ""  # answers 200 once the app is up (default http://127.0.0.1:{port}/)
    port: int | Literal["auto"] = "auto"
    env: dict[str, str] = Field(default_factory=dict)
    database: Literal["", "disposable"] = ""  # setup commands run only against a database declared disposable
    setup: list[str] = Field(default_factory=list)
    teardown: list[str] = Field(default_factory=list)
    timeout_s: int = Field(default=120, ge=5, le=1800)
    # The build under test, recorded with every run: the text of version_url (a version or commit), else the
    # output of version_command, else the project's git commit, else a hash of the start page's assets.
    version_url: str = ""
    version_command: str = ""

    @field_validator("env", mode="before")
    @classmethod
    def _stringify(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(k): "" if v is None else str(v) for k, v in value.items()}
        return value


class FormsSpec(_Strict):
    submit: bool | None = None  # submit test data (empty, invalid, hostile values) into forms
    hosts: list[str] = Field(default_factory=lambda: list(LOCAL_HOSTS))  # only on these hosts
    # Never submit forms that edit settings or identifiers (a slug, a domain, a username, API keys, a profile or
    # settings page): changing them breaks the next runs (a shop's address that now answers 404).
    protect: bool = True
    protect_fields: list[str] = Field(default_factory=list)  # more field names or labels to protect (regexes)
    protect_paths: list[str] = Field(default_factory=list)  # more page paths to protect (regexes)


class RoleSpec(_Strict):
    identifier_env: str = ""  # environment variable holding the username, email or phone number
    password_env: str = ""
    otp_env: str = ""  # a fixed development code, when the app asks for one
    totp_env: str = ""  # an authenticator (TOTP) secret: a fresh code is made at each sign-in that asks for one
    extra_env: str = ""  # another code the sign-in screen asks for (an invitation code)
    login_url: str = ""  # where to sign in (default: the start page, which usually sends there)
    check_url: str = ""  # a page only this role can open: proves the sign-in worked
    # A Playwright storage-state file (cookies of a signed-in browser, relative to the project): used instead of the
    # sign-in form when check_url opens with it, e.g. when the login page has a captcha. It holds a session: keep it
    # out of version control.
    storage_state: str = ""
    # Sign in without a password: a command that prints this role's session cookies (JSON [{name, value, path}],
    # a storage state, or Set-Cookie lines); {user} is cookie_user, {wp} is commands.wp. Runs under
    # commands.allow; check_url must open with the cookies, else the sign-in form is used.
    cookie_command: str = ""
    via: Literal["", "wp-cli"] = ""  # wp-cli: the built-in WordPress cookie recipe for cookie_user
    cookie_user: str = ""  # the account's login name (not a secret) the cookie command signs in as
    identity_url: str = ""  # answers with the signed-in user (e.g. /api/user): must name this role's account
    identity: str = ""  # text that proves who is signed in (default: the identifier's value)


class SigninSpec(_Strict):
    on_missing: Literal["skip", "ask"] | None = None  # a sign-in screen LeanQA has no details for
    roles: dict[str, RoleSpec] = Field(default_factory=dict)
    repeat: Literal["crawl", "all"] = "crawl"  # scenarios without a role run again per role: crawls only, or all
    # A file of NAME=value lines (relative to the project), read when a run starts: the values the *_env keys and
    # ${NAME} in scenarios name. Never stored, never echoed. Keep it out of version control.
    env_file: str = ""
    preset: Literal["", "wordpress"] = ""  # known sign-in screens: login address, fields and success check
    logout_url: str = ""  # opened before signing in as the next role, so the app ends the previous session too

    @model_validator(mode="after")
    def _apply_preset(self) -> SigninSpec:
        """``preset: wordpress``: every role signs in at /wp-login.php and proves it on a page only a signed-in
        user can open (/wp-admin/profile.php). A role's own login_url / check_url win."""
        defaults = SIGNIN_PRESETS.get(self.preset)
        if defaults:
            for role in self.roles.values():
                role.login_url = role.login_url or defaults["login_url"]
                role.check_url = role.check_url or defaults["check_url"]
        # `via: wp-cli` only exists for WordPress: its addresses follow, with or without `preset: wordpress`.
        for name, role in self.roles.items():
            if role.via == "wp-cli" and not (role.login_url and role.check_url):
                wordpress = SIGNIN_PRESETS["wordpress"]
                role.login_url = role.login_url or wordpress["login_url"]
                role.check_url = role.check_url or wordpress["check_url"]
                log.info("signin.roles.%s: via wp-cli implies WordPress, so login_url and check_url default to %s "
                         "and %s", name, role.login_url, role.check_url)
        return self


class LinksAudit(_Strict):
    enabled: bool = True
    exclude: list[str] = Field(default_factory=list)  # never probed (same patterns as routes.exclude)


class ApiAccessAudit(_Strict):
    enabled: bool = True
    # read: GET only. all: also POST/PUT/PATCH/DELETE, sent without valid rights (a route that is wrongly open may
    # then change data: only on a throwaway site).
    methods: Literal["read", "all"] = "read"
    owner: str = ""  # the role every route belongs to (default: the first role in signin.roles)
    public: list[str] = Field(default_factory=list)  # routes meant to be open to everyone (same patterns as routes)


class AuditsSpec(_Strict):
    links: bool | LinksAudit = True  # false: no link probing at all
    api_access: bool | ApiAccessAudit = True  # the access matrix over the REST routes (check "api_access")

    def links_spec(self) -> LinksAudit:
        return self.links if isinstance(self.links, LinksAudit) else LinksAudit(enabled=bool(self.links))

    def api_access_spec(self) -> ApiAccessAudit:
        if isinstance(self.api_access, ApiAccessAudit):
            return self.api_access
        return ApiAccessAudit(enabled=bool(self.api_access))


class ScopeSpec(_Strict):
    # Addresses (prefixes or substrings, e.g. /wp-content/plugins/my-plugin/) of the scripts under test. Console
    # errors, exceptions and failed requests from anything else are "third-party": grouped, kept out of the default
    # report and of the pass/fail decision. Empty: everything on the app's own host is under test.
    scripts: list[str] = Field(default_factory=list)
    # CSS selectors of what the project draws (e.g. ['#my-plugin-root']). With them, an accessibility, layout,
    # image, link or interaction finding is the project's own only if its element is inside one of them; others
    # are third-party (the theme, other plugins). Findings about the site as a whole (headers, cookies, SEO, speed)
    # are "site" whenever a scope is declared.
    selectors: list[str] = Field(default_factory=list)


class ExpectedAnswer(_Strict):
    """An answer the app gives on purpose (e.g. 404 for "no cart yet"): not reported as a failed request."""
    path: str  # a path, * matches any part: /api/cart, /api/orders/*/status
    status: int | list[int]
    method: str = ""  # any method when empty


class CommandsSpec(_Strict):
    # May a scenario's `command:` steps run shell commands on this machine (wp-cli, artisan, a seed script)?
    # None: ask (an unattended run takes "no"); approve_side_effects on the call also allows them.
    allow: bool | None = None
    # How wp-cli is run for this site ({wp} in commands, `via: wp-cli` roles, `shared:`): "wp", or
    # "ssh host wp --path=/srv/site", or "docker exec -i box wp" (stdin must reach it: -i for docker).
    wp: str = "wp"


class SharedSpec(_Strict):
    """One site, several testers (engine/shared.py): take turns, and record what a run changed on the site."""
    lock: Literal["off", "local", "wp-option", "command"] = "off"
    acquire: str = ""  # lock: command - exits 0 when this run got the lock ($LEANQA_RUN_ID, $LEANQA_HOLDER are set)
    release: str = ""
    wait_s: int = Field(default=600, ge=0, le=86400)  # then the run ends incomplete (environment), not failed
    ttl_s: int = Field(default=1800, ge=60, le=86400)  # a wp-option lock older than this is stale (refreshed while held)
    poll_s: float = Field(default=10, ge=0.1, le=600)
    snapshot: bool = False  # record options and table rows before and after the run
    snapshot_command: str = ""  # prints {"options": {...}, "tables": {name: {rows, key, max_id}}} (no wp-cli)
    options: list[str] = Field(default_factory=list)  # option names to record, * as a wildcard: [chatomatic_*]
    tables: list[str] = Field(default_factory=list)  # only these tables (with or without the prefix); empty: all
    restore: Literal["report", "options", "rows"] = "report"

    @model_validator(mode="after")
    def _complete(self) -> SharedSpec:
        if self.lock == "command" and not (self.acquire and self.release):
            raise ValueError("lock: command needs acquire and release commands")
        if self.restore == "rows" and not self.tables:
            raise ValueError("restore: rows deletes rows only in tables you list: set shared.tables")
        if self.restore != "report" and not self.snapshot:
            raise ValueError("restore needs snapshot: true (it puts back what the snapshot recorded)")
        return self


class ClientAddressSpec(_Strict):
    """A client address per conversation, in a header the tester's gateway forwards (engine/client_address.py)."""
    header: str = "X-Forwarded-For"
    pool: str | list[str]  # a CIDR (10.77.0.0/16) or a list of addresses
    per: Literal["scenario", "row", "run"] = "scenario"

    @field_validator("pool")
    @classmethod
    def _addresses(cls, value: Any) -> Any:
        from .engine.client_address import AddressPool

        try:
            AddressPool(value)
        except ValueError as exc:
            raise ValueError(f"not an address range or a list of addresses: {exc}") from None
        return value


class NetworkSpec(_Strict):
    block_external: bool = True  # the browser sends nothing to hosts outside ``allow`` and the app's own host
    allow: list[str] = Field(default_factory=list)  # extra hosts; "*.example.com" matches subdomains
    expected: list[ExpectedAnswer] = Field(default_factory=list)  # answers that are not failures
    client_address: ClientAddressSpec | None = None  # per-conversation address, for per-IP rate limits


class RoutesSpec(_Strict):
    include: list[str] = Field(default_factory=list)  # always tested, linked or not
    exclude: list[str] = Field(default_factory=list)  # never opened (prefixes, or patterns with :params)
    params: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)  # "/orders/:id": [{id: 1}]
    values: dict[str, Any] = Field(default_factory=dict)  # a value for every parameter with this name
    params_file: str = ""  # JSON written by setup, in the same shape as ``params`` (relative to the project)


class BudgetLimits(_Strict):
    """Limits for the speed audit; each one is optional. A value over its limit is a medium issue, and the limit
    replaces LeanQA's built-in threshold for that metric on that page."""
    lcp_ms: float | None = Field(default=None, gt=0)  # largest contentful paint
    fcp_ms: float | None = Field(default=None, gt=0)  # first contentful paint
    inp_ms: float | None = Field(default=None, gt=0)  # interaction to next paint (only when something was clicked)
    tbt_ms: float | None = Field(default=None, ge=0)  # total blocking time
    cls: float | None = Field(default=None, ge=0)  # layout shift
    ttfb_ms: float | None = Field(default=None, gt=0)  # time to first byte
    transfer_kb: float | None = Field(default=None, gt=0)  # bytes the page transferred
    requests: float | None = Field(default=None, gt=0)  # number of requests
    js_kb: float | None = Field(default=None, gt=0)  # bytes of script on the wire (needs the run's request log)

    @model_validator(mode="before")
    @classmethod
    def _known_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            valid = list(cls.model_fields)
            unknown = [str(k) for k in data if k not in cls.model_fields]
            if unknown:
                raise ValueError(f"unknown budget key {', '.join(repr(k) for k in unknown)}; the keys are "
                                 f"{', '.join(valid)}")
        return data


class BudgetsSpec(BudgetLimits):
    # Other limits for some pages: a glob on the path ("/checkout*") -> limits that replace the general ones there
    paths: dict[str, BudgetLimits] = Field(default_factory=dict)


class ReportSpec(_Strict):
    min_severity: Literal["critical", "high", "medium", "low", "info"] = "info"
    fail_on: Literal["", "critical", "high", "medium", "low", "info"] = ""


class ProjectFile(_Strict):
    version: int = 1
    unattended: bool = False  # never wait for a person: whatever was not declared gets the safe answer
    # The attribute the app writes test ids in ({testid: x} targets): e.g. data-test, data-cy. Unset: data-testid,
    # then data-test, data-cy, data-qa and data-test-id are all tried.
    testid_attribute: str = ""
    app: AppSpec | None = None
    forms: FormsSpec = Field(default_factory=FormsSpec)
    signin: SigninSpec = Field(default_factory=SigninSpec)
    network: NetworkSpec = Field(default_factory=NetworkSpec)
    routes: RoutesSpec = Field(default_factory=RoutesSpec)
    report: ReportSpec = Field(default_factory=ReportSpec)
    audits: AuditsSpec = Field(default_factory=AuditsSpec)
    scope: ScopeSpec = Field(default_factory=ScopeSpec)
    commands: CommandsSpec = Field(default_factory=CommandsSpec)
    shared: SharedSpec = Field(default_factory=SharedSpec)
    load: LoadSection = Field(default_factory=LoadSection)
    budgets: BudgetsSpec = Field(default_factory=BudgetsSpec)
    # Other addresses of the same app (a public tunnel next to localhost): the pages a run opened signed out are
    # opened there too, and buttons or links shown on one host only are reported (a license tied to one host).
    also_hosts: list[str] = Field(default_factory=list)
    source: str = ""  # where it came from (file path, "settings", or both); filled by load/resolve

    @field_validator("also_hosts")
    @classmethod
    def _full_urls(cls, value: list[str]) -> list[str]:
        for url in value:
            if not str(url).startswith(("http://", "https://")):
                raise ValueError(f"{url!r} needs http:// or https://")
        return [str(url).rstrip("/") for url in value]

    # --- what was decided in advance -------------------------------------------------------------------------
    def decided(self, kind: str, base_url: str = "") -> bool | None:
        """The declared answer to a permission LeanQA would otherwise ask for; ``None`` when not declared."""
        from urllib.parse import urlsplit

        if kind == "run_command":
            return self.app.manage if self.app is not None else None
        if kind == "scenario_command":
            return self.commands.allow
        if kind == "submit_forms":
            if self.forms.submit is None:
                return None
            if not self.forms.submit:
                return False
            return host_allowed(urlsplit(base_url).hostname or "", self.forms.hosts)
        return None

    def undecided(self) -> list[str]:
        """Questions a run may need answered that the file leaves open (asked once, before the browser starts)."""
        open_ = []
        if self.forms.submit is None:
            open_.append("submit_forms")
        if self.signin.on_missing is None and not self.signin.roles:
            open_.append("signin")
        return open_


LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0"}


def host_allowed(host: str, patterns: list[str]) -> bool:
    """Is ``host`` one of ``patterns`` (``*.example.com`` for subdomains)? The names of this machine (localhost,
    127.0.0.1, ::1) are one host: a file that allows localhost allows a run on 127.0.0.1."""
    host = (host or "").lower().strip(".")
    for raw in patterns:
        pattern = str(raw).lower().strip()
        if not pattern:
            continue
        if host in LOOPBACK and pattern in LOOPBACK:
            if host != pattern:
                log.info("forms.hosts: %s allowed as the same machine as %s", host, pattern)
            return True
        if pattern.startswith("*."):
            if host == pattern[2:] or host.endswith(pattern[1:]):
                return True
        elif host == pattern:
            return True
    return False


def path_matches(pattern: str, path: str) -> bool:
    """``/admin`` matches /admin and everything under it; ``/orders/:id`` matches one segment per parameter;
    ``*`` matches anything."""
    import re

    pattern = "/" + str(pattern).strip().strip("/")
    path = "/" + path.strip("/")
    if ":" in pattern or "*" in pattern:
        regex = re.sub(r":\w+", "[^/]+", re.escape(pattern).replace(r"\:", ":")).replace(r"\*", ".*")
        return re.fullmatch(regex, path) is not None
    return path == pattern or path.startswith(pattern.rstrip("/") + "/")


def url_matches(pattern: str, url: str) -> bool:
    """``path_matches`` for a whole address: ``/wp-login.php?action=logout`` matches that path when the address
    has ``action=logout`` among its parameters (other parameters may follow). A full URL pattern is cut to its
    path and query."""
    from urllib.parse import parse_qsl, urlsplit

    pattern = str(pattern).strip()
    if pattern.startswith(("http://", "https://")):
        cut = urlsplit(pattern)
        pattern = (cut.path or "/") + (f"?{cut.query}" if cut.query else "")
    raw_path, _, raw_query = pattern.partition("?")
    parts = urlsplit(url)
    if not path_matches(raw_path or "/", parts.path or "/"):
        return False
    if not raw_query:
        return True
    have = parse_qsl(parts.query, keep_blank_values=True)
    for key, value in parse_qsl(raw_query, keep_blank_values=True):
        if not any(k == key and (value in ("", "*") or v == value) for k, v in have):
            return False
    return True


def find(root: str | Path) -> Path | None:
    folder = Path(root).expanduser()
    for name in FILE_NAMES:
        candidate = folder / name
        if candidate.is_file():
            return candidate
    return None


def _check_no_secrets(data: Any, where: str = "") -> None:
    """Accounts are named by environment variable, never written into the file (it is committed)."""
    roles = ((data or {}).get("signin") or {}).get("roles") if isinstance(data, dict) else None
    if not isinstance(roles, dict):
        return
    for role, values in roles.items():
        if not isinstance(values, dict):
            raise ProjectFileError(f"{where}signin.roles.{role} must be a mapping")
        for key in values:
            if str(key).lower() in SECRET_KEYS:
                raise ProjectFileError(
                    f"{where}signin.roles.{role}.{key}: write the name of an environment variable instead "
                    f"({key}_env: QA_{str(role).upper()}_{str(key).upper()}); the value itself must not be in the file")


def _explain(exc: ValidationError, where: str) -> str:
    parts = []
    for error in exc.errors()[:5]:
        location = ".".join(str(p) for p in error["loc"])
        message = "unknown setting" if error["type"] == "extra_forbidden" else error["msg"]
        parts.append(f"{location}: {message}")
    return f"{where}" + "; ".join(parts) + ". See get_project_file_format for the format."


def parse(data: Any, where: str = "") -> ProjectFile:
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ProjectFileError(f"{where}must be a mapping (YAML object)")
    _check_no_secrets(data, where)
    try:
        return ProjectFile.model_validate({k: v for k, v in data.items() if k != "source"})
    except ValidationError as exc:
        raise ProjectFileError(_explain(exc, where)) from None


def read_file(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        from .scenarios.model import yaml_error

        raise ProjectFileError(f"{path.name}: {yaml_error(exc, text)}") from None
    except OSError as exc:
        raise ProjectFileError(f"{path.name} cannot be read: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ProjectFileError(f"{path.name} must be a mapping (YAML object)")
    return data


# Audits written either as true/false or as a mapping: `true` in settings must not drop the file's mapping.
SWITCHED = {"links", "api_access"}


def _merge(base: dict[str, Any], top: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in top.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict) and key not in ("env", "params", "values"):
            out[key] = _merge(out[key], value)
        elif key in SWITCHED and isinstance(value, bool) and isinstance(out.get(key), dict):
            # audits.api_access: true in a run's settings keeps the file's public list, owner and methods
            log.info("settings %s: %s kept the project file's %s mapping", key, value, key)
            out[key] = {**out[key], "enabled": value}
        else:
            out[key] = value
    return out


def coerce_settings(raw: Any) -> dict[str, Any]:
    """The ``settings`` argument of the agent tools: a mapping, or JSON/YAML text."""
    if raw in (None, "", {}):
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            try:
                raw = yaml.safe_load(raw)
            except yaml.YAMLError as exc:
                raise ProjectFileError(f"settings: invalid JSON/YAML: {str(exc).splitlines()[0]}") from None
    if not isinstance(raw, dict):
        raise ProjectFileError("settings must be an object with the same keys as leanqa.yml")
    return raw


def split_settings(raw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The ``settings`` argument of a run, split into leanqa.yml keys (merged onto the file) and project-setting
    keys such as ``headless`` (for this run only, over the project's own values). Raises ProjectFileError for a
    key that is neither, naming both lists."""
    from . import project_settings

    data = coerce_settings(raw)
    file_keys = set(ProjectFile.model_fields) - {"source"}
    for_file: dict[str, Any] = {}
    for_run: dict[str, Any] = {}
    for key, value in data.items():
        # `audits` is both: a mapping in leanqa.yml (audits.api_access), a list of check names as a project setting
        if key in file_keys and not (key == "audits" and isinstance(value, list | str)):
            for_file[key] = value
        elif key in project_settings.PROJECT_KEYS:
            if key in project_settings.NEEDS_CONSENT:
                raise ProjectFileError(f"{key} needs the user's consent, so it cannot be set per run: ask the user, "
                                       "then update_project_settings")
            for_run[key] = value
        elif key in ("checks", "paths", "selector", "follow_links"):
            raise ProjectFileError(
                f"{key} is not a setting: it is an argument of test_website / run_project ({key}=...), next to "
                "settings. (settings.audits is different: it picks the page audits only, e.g. "
                '{"audits": ["layout", "a11y"]}.)')
        else:
            raise ProjectFileError(
                f"{key}: unknown setting. Per run, settings takes leanqa.yml keys ({', '.join(sorted(file_keys))}; "
                "see get_project_file_format) and project settings ("
                + ", ".join(k for k in project_settings.PROJECT_KEYS if k not in project_settings.NEEDS_CONSENT)
                + "; see get_settings)")
    try:
        for_run = project_settings.clean(for_run)
    except project_settings.SettingError as exc:
        raise ProjectFileError(f"settings: {exc}") from None
    return for_file, {k: v for k, v in for_run.items() if v is not None}


def resolve(project_path: str = "", settings: Any = None) -> ProjectFile | None:
    """The effective declaration for a run: the project's file with ``settings`` on top. ``None`` when the project
    declares nothing (runs then behave as before: interactive)."""
    override = coerce_settings(settings)
    path = find(project_path) if project_path else None
    if path is None and not override:
        return None
    data: dict[str, Any] = {}
    sources = []
    if path is not None:
        data = read_file(path)
        _check_no_secrets(data, f"{path.name}: ")
        sources.append(str(path))
    if override:
        _check_no_secrets(override, "settings: ")
        data = _merge(data, override)
        sources.append("settings")
    spec = parse(data, f"{path.name}: " if path is not None and not override else "")
    spec.source = " + ".join(sources)
    return spec


def from_options(options: dict[str, Any]) -> ProjectFile | None:
    raw = options.get("spec")
    if not isinstance(raw, dict):
        return None
    source = raw.get("source", "")
    spec = parse(raw)
    spec.source = source
    return spec


REFERENCE = """\
LeanQA project file: leanqa.yml in the project's root (commit it). Every key is optional. The same keys can be
passed as `settings` to run_project / test_website; they win over the file. It never holds a secret.

version: 1
unattended: true            # never wait for a person: anything not declared gets the safe answer (no, skip)
testid_attribute: data-test  # where the app writes test ids ({testid: x} targets); unset: data-testid, then
                            # data-test, data-cy, data-qa and data-test-id are all tried
app:                        # LeanQA starts the app itself, on a throwaway database, and stops it afterwards
  manage: true              # may LeanQA run the commands below
  database: disposable      # required for `setup`: LeanQA never runs setup against a database you keep
  port: auto                # a free port; {port}, {tmp} (a temporary folder) and {project} fill in below
  env: {DB_CONNECTION: sqlite, DB_DATABASE: "{tmp}/app.sqlite", MAIL_MAILER: log}
  setup: ["php -r \\"touch('{tmp}/app.sqlite');\\"", "php artisan migrate --force --seed"]
  start: "php artisan serve --host=127.0.0.1 --port={port}"
  ready_url: "http://127.0.0.1:{port}/"   # must answer before testing starts
  teardown: []              # the server is stopped and {tmp} deleted anyway
  timeout_s: 120
  version_url: /api/version # the build under test, recorded with every run and shown in the report (a version or
                            # commit; JSON fields version/commit/build are read). Else version_command's output,
                            # else the project folder's git commit, else a hash of the start page's assets.
  version_command: "git describe --tags --always"
forms:
  submit: true              # submit empty, invalid and hostile values into forms
  hosts: [localhost, 127.0.0.1]   # only when the app runs on one of these hosts
  protect: true             # default: forms that edit identifiers (slug, domain, handle, API keys, current
                            # password) or sit on settings/profile/account pages are never submitted, so a run
                            # cannot change what the next runs depend on. false: test them (throwaway data only)
  protect_fields: [store_code]     # more field names or labels to protect (regexes)
  protect_paths: [/team/settings]  # more page paths to protect (regexes)
signin:
  on_missing: skip          # a sign-in screen with no declared account: skip | ask
  repeat: crawl             # scenarios without a role run again per role: crawl (crawls only) | all
  env_file: .leanqa.env     # NAME=value lines read when a run starts (keep it out of git); never stored or echoed
  preset: wordpress         # optional: /wp-login.php, #user_login / #user_pass / #wp-submit, check /wp-admin/profile.php
  logout_url: /logout       # opened before switching roles, so the app ends the previous session too (cookies and
                            # storage of every origin are cleared and a fresh tab is used either way)
  roles:                    # each role signs in once; its pages get the same checks as public ones
    admin: {identifier_env: QA_ADMIN_USER, password_env: QA_ADMIN_PASSWORD, login_url: /login, check_url: /admin,
            identity_url: /api/user}   # must name this role's account, or the role fails (wrong user signed in).
                            # Without it, common current-user endpoints and the page are searched for the
                            # identifier; finding another role's account there fails the role too.
    superadmin: {identifier_env: QA_SUPER_USER, password_env: QA_SUPER_PASSWORD, totp_env: QA_SUPER_TOTP}
                            # totp_env: an authenticator secret (base32 or otpauth://): a fresh code at each sign-in
    editor: {via: wp-cli, cookie_user: qa-editor}   # no password: wp-cli prints the account's session cookies
    support: {cookie_command: "./bin/session-cookie {user}", cookie_user: support, check_url: /support}
                            # any command printing cookies (JSON [{name, value, path}], a storage state, or
                            # Set-Cookie lines). Runs under commands.allow; the output is never logged. When
                            # check_url does not open with them, the sign-in form (*_env) is used.
  # *_env names are looked up in: run_project/test_website `secrets` (this run only), then env_file, then
  # LeanQA's environment. Scenarios may type them as ${NAME}, and an authenticator code as ${totp:NAME}.
commands:
  allow: true               # command steps, cookie commands and shared: may run shell commands on this machine
  wp: "ssh qa@site wp --path=/srv/www"   # how wp-cli runs (default wp; docker: "docker exec -i box wp")
shared:                     # one site, several testers
  lock: wp-option           # off | local (runs of this server take turns) | wp-option (an option in the site's
                            # database, across machines) | command (acquire / release commands, exit 0 = done)
  wait_s: 600               # then the run ends incomplete ("another tester is using the shared site"), not failed
  snapshot: true            # record options and table rows before and after: the report lists what the run
  options: [chatomatic_*]   # changed, also rows in third-party plugin tables no browser request shows
  tables: [chat_messages]   # only these tables (with or without the prefix); empty: every table
  restore: rows             # report | options (put changed options back) | rows (also delete the rows added to
                            # the listed tables). Only after a run that held a site lock; `leanqa restore RUN`
network:
  block_external: true      # the browser sends nothing outside the app's host and `allow`; blocked hosts are listed
  allow: ["*.example-cdn.com"]
  client_address: {pool: 10.77.0.0/16, per: row, header: X-Forwarded-For}
                            # each conversation (scenario | each: row | run) sends its own address to the app's
                            # origin only, so a per-IP rate limit counts per conversation. Works only where the
                            # app trusts that header from your gateway: for your own site.
  expected:                 # answers the app gives on purpose: never reported as failed requests
    - {path: /api/cart, status: 404}   # "no cart yet": the app answers 404 until something is added
    - {path: /api/orders/*/status, method: PATCH, status: 409}      # * matches any part of the path
routes:
  include: [/reports]       # always tested, even when nothing links there
  exclude: [/logout, /admin/danger, "/wp-login.php?action=logout"]   # a query names parameters it must have
  values: {id: 1}           # a value for every route parameter with this name
  params: {"/invoices/:kind/:id": [{kind: sale, id: 1}]}
  params_file: storage/leanqa-params.json   # written by setup (same shape as params)
report:
  min_severity: medium      # lower findings stay out of the default answer (list_issues min_severity='info' shows them)
  fail_on: high             # `leanqa run --fail-on` default
audits:
  links: {exclude: [/download]}   # or links: false. Links that change state (sign out, delete, a nonce or CSRF
                                  # token in the address) are never requested, and links are checked without the
                                  # session's cookies first. A same-site download link on a signed-in page is
                                  # checked with the session; the issue names the identity used.
  api_access:                     # check "api_access": every REST route of the project is called as each identity
    methods: read                 # below its owner (signed out, the other roles, the owner without and with a
    owner: admin                  # wrong nonce); an answer other than 401/403 is an issue, one per route.
    public: ["/wp-json/my-plugin/v1/widget"]   # routes meant to be open. methods: all also sends POST/PUT/PATCH/
                                  # DELETE without valid rights: only on a throwaway site. Routes come from the
                                  # live REST index (/wp-json/), or the code when the site has none.
scope:
  scripts: [/wp-content/plugins/my-plugin/]   # what is under test; errors from other scripts (other plugins,
                                  # trackers, CDNs) are third-party: grouped, out of the report and of pass/fail
  selectors: ["#my-plugin-root", ".my-plugin-widget"]   # what the project draws. With them, an accessibility,
                                  # layout, image, link or interaction finding is the project's own only if its
                                  # element is inside one of them. Findings about the whole site (headers, cookies,
                                  # SEO, speed) are "site" whenever a scope is declared. Every issue in every export
                                  # carries origin (own | third_party | site) and third_party: true|false; only own
                                  # issues count for pass/fail.
budgets:                    # limits for the speed audit (all optional); a value over its limit is a medium issue,
  lcp_ms: 2500              # and the limit replaces LeanQA's own threshold for that metric on that page
  fcp_ms: 1800
  inp_ms: 200               # judged only on a page where something was clicked or typed
  tbt_ms: 300
  cls: 0.1
  ttfb_ms: 800
  transfer_kb: 1500
  requests: 80
  js_kb: 400                # script bytes on the wire, from the run's request log (capture_network not off)
  paths:                    # other limits for some pages: globs on the path
    "/checkout*": {lcp_ms: 3000}
load:                       # load and stress tests (get_load_test_format)
  allow_hosts: [staging.example.com]        # hosts outside this machine that may receive load
  profiles: {peak: {kind: load, users: 50, duration_s: 300, thresholds: {p95_ms: 800}}}

Side effects, one rule: what this file declares wins (also forms.submit: false); approve_side_effects=true on
run_project / test_website (or `leanqa run --yes`) allows what the file leaves open; an unattended run takes "no"
for the rest; otherwise the run asks once, before the browser starts (answer_run_setup: start_app, submit_forms,
signin).

WordPress plugin or theme: LeanQA does not start WordPress (run `npx @wordpress/env start` or a Docker WordPress
and set the project's URL). get_project_file_format(project_path, base_url) on the plugin folder suggests
signin.preset, the admin screens and REST routes (read from the live site's REST index when base_url answers,
otherwise from the code, which misses routes registered in loops), scope.scripts and audits.api_access. During a
run, the admin menu of each signed-in role adds the plugin's screens the code did not show.

What a run reports on its own: a page answering 5xx is a high issue (with the first lines of the error); a 403/404
on a route from the framework's own route list (no sign-in, no parameters) is a medium one. A form answer that is
an error, a 429 (rate limit) or a redirect back to the form without a success message never counts as accepted;
announced limits (X-RateLimit-Remaining) are waited out, and a form the limit keeps refusing is left half-tested
with a note, not a defect.

LeanQA sees only the browser. Mail, SMS, payments and queues sent by the server are the project's job: point them
at local drivers in app.env (MAIL_MAILER=log, QUEUE_CONNECTION=sync, test payment keys).
"""
