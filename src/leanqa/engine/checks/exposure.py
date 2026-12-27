"""Reads of the project's own host that the security audit makes once per run and origin (round 22).

Two kinds of read, both plain GETs with no cookies:

* the page's own document once more, with a foreign ``Origin`` header, to see what the server answers a stranger
  (CORS headers, the cookies it sets on a first visit; the browser hides ``Set-Cookie`` from the page's own answer);
* a short list of files that must never be served (``/.env``, ``/.git/config``, ...).

Rules that keep this safe: GET only, never another host (``Prober.get`` refuses it), no redirect is followed (a
redirect could leave the host), and a file is reported only when its body really is that file. Many sites answer 200
with their own page for any path; that is a soft 404 and stays clean. What a found file holds is never kept: the
report names the variables of a ``.env`` file, never their values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ..context import RunContext

# A name that cannot be a real site, so the answer cannot be mistaken for the app's own allow-list.
PROBE_ORIGIN = "https://example.invalid"
PROBE_TIMEOUT_MS = 8000
BODY_LIMIT = 200_000  # bytes of an answer that are looked at; a real config or status file is far smaller

# Why these severities: a readable .env or source backup hands out secrets or code (high); repository metadata and
# server pages help an attacker find the next step (medium); a repository pointer or an editor's folder index only
# names files (low).
SEVERITY_SECRETS = "high"
SEVERITY_DISCLOSURE = "medium"
SEVERITY_HINT = "low"

_HTML = re.compile(r"<\s*(!doctype|html|head|body)\b", re.I)
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*=", re.M)
_DS_STORE = b"\x00\x00\x00\x01Bud1"


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    set_cookies: list[str] = field(default_factory=list)
    body: bytes = b""


class Prober:
    """A request client without cookies or storage, bound to one origin. It sends GET and nothing else, and refuses a
    URL on any other host, so a mistake in a caller cannot reach outside the project."""

    def __init__(self, ctx: RunContext, origin: str, client: Any, plain: bool, agent: str | None = None) -> None:
        self.ctx = ctx
        self._agent = agent
        self.origin = origin
        self.netloc = urlsplit(origin).netloc.lower()
        self._client = client
        self._plain = plain
        self.sent: list[str] = []  # the URLs asked, in order (the run log and the tests read them)

    @classmethod
    async def open(cls, page: Any, ctx: RunContext) -> Prober | None:
        """A prober for the page's origin, or None when the origin is not the project's own or was already probed in
        this run (the answer is logged either way)."""
        parts = urlsplit(page.url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if parts.scheme not in ("http", "https") or not ctx.same_origin(page.url):
            ctx.log(f"exposure: {origin} is not the project's own host: no probe is sent there")
            return None
        marker = (origin, "*", "own-host-reads")
        if marker in ctx.audited:
            return None
        ctx.audited.add(marker)
        try:
            agent = await page.evaluate("() => navigator.userAgent")
        except Exception:
            agent = None
        prober = cls(ctx, origin, None, plain=False, agent=agent)
        await prober.forget_cookies()
        return prober

    async def forget_cookies(self) -> None:
        """A new client with an empty cookie jar: the client keeps what a server sets, and a later probe must not
        send the cookies an earlier answer set."""
        await self.close()
        manager = getattr(self.ctx.session, "manager", None)
        try:
            playwright = await manager._pw() if manager is not None else None
        except Exception:
            playwright = None
        if playwright is not None:
            try:
                self._client = await playwright.request.new_context(ignore_https_errors=True, user_agent=self._agent)
                self._plain = False
                return
            except Exception:
                pass
        import httpx

        self._client = httpx.AsyncClient(verify=False, headers={"user-agent": self._agent} if self._agent else None)
        self._plain = True

    async def close(self) -> None:
        if self._client is None:
            return
        try:
            if self._plain:
                await self._client.aclose()
            else:
                await self._client.dispose()
        except Exception:
            pass
        self._client = None

    async def get(self, url: str, headers: dict[str, str] | None = None) -> Answer | None:
        """GET ``url`` (on this origin only). None when the request failed."""
        parts = urlsplit(url)
        if parts.netloc.lower() != self.netloc or parts.scheme not in ("http", "https"):
            raise ValueError(f"{url} is not on {self.origin}: probes stay on the project's own host")
        self.sent.append(url)
        try:
            if self._plain:
                response = await self._client.get(url, headers=headers, timeout=PROBE_TIMEOUT_MS / 1000,
                                                  follow_redirects=False)
                return Answer(response.status_code, {k.lower(): v for k, v in response.headers.items()},
                              response.headers.get_list("set-cookie"), response.content[:BODY_LIMIT])
            response = await self._client.get(url, headers=headers, timeout=PROBE_TIMEOUT_MS, max_redirects=0)
            cookies = [h["value"] for h in response.headers_array if h["name"].lower() == "set-cookie"]
            body = b"" if response.status >= 400 else (await response.body())[:BODY_LIMIT]
            return Answer(response.status, {k.lower(): v for k, v in response.headers.items()}, cookies, body)
        except Exception as exc:
            self.ctx.log(f"exposure: GET {url} failed ({str(exc).splitlines()[0][:120]})")
            return None


# --- what a body must look like to count as the file -----------------------------------------------------------
def _text(body: bytes) -> str:
    return body[:BODY_LIMIT].decode("utf-8", errors="replace")


def _env_file(body: bytes) -> dict[str, Any] | None:
    """Several NAME=value lines and nothing that reads as a web page. Returns the variable names only."""
    text = _text(body)
    if _HTML.search(text[:2000]):
        return None
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    names = [m.group(1) for m in _ENV_LINE.finditer(text)]
    # Prose that happens to hold a "key=value" is not a settings file: most of the lines must be assignments.
    if len(names) < 3 or len(names) * 5 < len(lines) * 3:
        return None
    return {"variables": names[:12], "variable_count": len(names)}


def _git_config(body: bytes) -> dict[str, Any] | None:
    text = _text(body)
    if _HTML.search(text[:2000]) or not re.search(r"^\[core\]\s*$", text, re.M):
        return None
    # Section names only: a remote's address may carry a password.
    return {"sections": re.findall(r"^\[([^\]]+)\]", text, re.M)[:8]}


def _git_head(body: bytes) -> dict[str, Any] | None:
    text = _text(body).strip()
    return {"ref": text[5:].strip()[:80]} if len(text) < 200 and re.fullmatch(r"ref: refs/\S+", text) else None


def _ds_store(body: bytes) -> dict[str, Any] | None:
    return {"bytes": len(body)} if body.startswith(_DS_STORE) else None


def _server_status(body: bytes) -> dict[str, Any] | None:
    text = _text(body)
    apache = "Apache Server Status for" in text or bool(re.search(r"Server Version:\s*Apache", text))
    nginx = "Active connections:" in text and "server accepts handled requests" in text
    return {} if apache or nginx else None


def _phpinfo(body: bytes) -> dict[str, Any] | None:
    text = _text(body)
    return {} if "phpinfo()" in text and "PHP Version" in text else None


def _php_source(body: bytes) -> dict[str, Any] | None:
    """Raw PHP source: an opening tag that was not run. A page that shows code escapes the tag."""
    text = _text(body)
    return {"bytes": len(body)} if re.search(r"<\?(php\b|=)", text[:4000]) else None


@dataclass(frozen=True)
class Target:
    path: str
    title: str
    severity: str
    kind: str  # what the body must be, for the description
    check: Any
    why: str


TARGETS: tuple[Target, ...] = (
    Target("/.env", "The .env file is publicly readable", SEVERITY_SECRETS, "an environment file", _env_file,
           "It usually holds database passwords and API keys."),
    Target("/.git/config", "The .git/config file is publicly readable", SEVERITY_DISCLOSURE,
           "a git repository configuration", _git_config,
           "A reachable .git folder lets anyone download the source code and its history."),
    Target("/.git/HEAD", "The .git/HEAD file is publicly readable", SEVERITY_HINT, "a git repository pointer",
           _git_head, "It shows that the .git folder is served."),
    Target("/.DS_Store", "The .DS_Store file is publicly readable", SEVERITY_HINT, "a macOS folder index",
           _ds_store, "It lists the names of files in the folder, including ones that were never linked."),
    Target("/server-status", "The server status page is publicly readable", SEVERITY_DISCLOSURE,
           "a web server status page", _server_status,
           "It shows the requests being served, including addresses and client IPs."),
    Target("/phpinfo.php", "A phpinfo page is publicly readable", SEVERITY_DISCLOSURE, "a phpinfo page",
           _phpinfo, "It lists the PHP version, modules, paths and environment."),
    Target("/index.php.bak", "A backup of index.php is publicly readable", SEVERITY_SECRETS,
           "the source of a PHP file", _php_source, "The server hands out the code instead of running it."),
    Target("/.env.bak", "A backup of the .env file is publicly readable", SEVERITY_SECRETS,
           "an environment file", _env_file, "It usually holds database passwords and API keys."),
)


async def look_for_files(prober: Prober, ctx: RunContext, page: Any = None) -> int:
    """Ask the project's own host for each file in TARGETS and file an issue for each one whose body is that file.
    ``page`` is only the evidence shot every finding carries (the file's body is never kept). Returns how many were
    filed."""
    filed = 0
    ctx.log(f"exposure: asking {prober.origin} for {len(TARGETS)} files that must not be served (GET only)")
    for target in TARGETS:
        url = prober.origin + target.path
        if ctx.excluded(url):
            ctx.log(f"exposure: {target.path} skipped: the project file excludes it")
            continue
        await ctx.checkpoint()
        answer = await prober.get(url)
        if answer is None:
            continue
        if answer.status != 200:
            ctx.log(f"exposure: GET {target.path} -> {answer.status}: not served")
            continue
        found = target.check(answer.body)
        if found is None:
            # A 200 that is not the file is the site's own page for an unknown address (a soft 404).
            ctx.log(f"exposure: GET {target.path} -> 200 but the body is not {target.kind}: a soft 404, clean")
            continue
        ctx.log(f"exposure: GET {target.path} -> 200 and the body is {target.kind}: filed")
        names = found.get("variables")
        said = (f"\n\nVariable names found: {', '.join(names)}. Their values are not shown and not kept."
                if names else "")
        sections = found.get("sections")
        if sections:
            said = f"\n\nSections found: {', '.join(sections)}. Nothing else from the file is kept."
        local = " This is a local address: make sure the production server does not serve it either." \
            if _is_local(prober.origin) else ""
        await ctx.add_issue(
            "security", target.severity, target.title,
            f"GET {target.path} answered 200 and the body is {target.kind}. {target.why} Block the path in the web "
            f"server and move the file out of the web root.{said}{local}",
            url=url, page=page, details={"path": target.path, "status": 200, "looks_like": target.kind, **found},
            fingerprint=f"security|exposure|{prober.origin}|{target.path}",
        )
        filed += 1
    return filed


def _is_local(origin: str) -> bool:
    host = urlsplit(origin).hostname or ""
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "host.docker.internal", "::1") or host.endswith(".local")
