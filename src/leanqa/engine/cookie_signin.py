"""Sign in without a password: a command prints the session cookies of a role's account.

``signin.roles.<role>.cookie_command`` is any shell command that prints cookies; ``via: wp-cli`` (with
``cookie_user``) uses the built-in WordPress recipe: ``<commands.wp> eval-file - --user=<cookie_user>`` with a PHP
script on stdin that prints the auth and logged-in cookies (wp_generate_auth_cookie, a new session token). The PHP
goes through stdin, so ``commands.wp`` can be ``ssh host wp --path=/srv/site`` or ``docker exec -i box wp``.

The command runs under the same permission as a scenario's ``command:`` step (``commands.allow``). Its output is
a session: it is never logged or stored, only the cookie names are.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .context import RunContext
from .shared import stop_process

TIMEOUT_S = 60

# Prints [{name, value, path}] for the user wp-cli runs as (--user). Single quotes are avoided on purpose.
WP_COOKIE_PHP = r"""<?php
$user = wp_get_current_user();
if (!$user || !$user->ID) { fwrite(STDERR, "no such user\n"); exit(1); }
$expires = time() + 2 * DAY_IN_SECONDS;
$secure = parse_url(home_url(), PHP_URL_SCHEME) === "https";
$token = WP_Session_Tokens::get_instance($user->ID)->create($expires);
$scheme = $secure ? "secure_auth" : "auth";
$auth = wp_generate_auth_cookie($user->ID, $expires, $scheme, $token);
$logged = wp_generate_auth_cookie($user->ID, $expires, "logged_in", $token);
$name = $secure ? SECURE_AUTH_COOKIE : AUTH_COOKIE;
$out = array(
  array("name" => $name, "value" => $auth, "path" => ADMIN_COOKIE_PATH, "expires" => $expires, "secure" => $secure),
  array("name" => $name, "value" => $auth, "path" => PLUGINS_COOKIE_PATH, "expires" => $expires, "secure" => $secure),
  array("name" => LOGGED_IN_COOKIE, "value" => $logged, "path" => COOKIEPATH, "expires" => $expires, "secure" => $secure),
);
if (COOKIEPATH !== SITECOOKIEPATH) {
  $out[] = array("name" => LOGGED_IN_COOKIE, "value" => $logged, "path" => SITECOOKIEPATH, "expires" => $expires,
                 "secure" => $secure);
}
echo json_encode($out);
"""


class CookieCommandFailed(RuntimeError):
    """The command did not run, failed, or printed no cookies. The message never holds the output's values."""


def command_for(ctx: RunContext, role: str, spec: Any) -> tuple[str, str | None]:
    """(shell command, stdin text) for a role; ValueError when the role declares nothing usable."""
    if spec.cookie_command:
        command = spec.cookie_command.replace("{user}", shlex.quote(spec.cookie_user or ""))
        return command.replace("{wp}", ctx.spec.commands.wp), None
    if spec.via == "wp-cli":
        if not spec.cookie_user:
            raise ValueError(f"signin.roles.{role}.via: wp-cli needs cookie_user (the account's login name)")
        return f"{ctx.spec.commands.wp} eval-file - --user={shlex.quote(spec.cookie_user)}", WP_COOKIE_PHP
    raise ValueError(f"signin.roles.{role} has no cookie_command")


def parse_cookies(text: str) -> list[dict[str, Any]]:
    """Cookies from a command's output: a JSON list of {name, value, ...}, a storage state ({cookies: [...]}), a
    JSON object {name: value}, or lines of `Set-Cookie: name=value; Path=/` / `name=value`."""
    text = text.strip()
    start = min((i for i in (text.find("["), text.find("{")) if i >= 0), default=-1)
    if start >= 0:
        try:
            data = json.loads(text[start:])
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("cookies"), list):
            data = data["cookies"]
        if isinstance(data, dict):
            data = [{"name": k, "value": v} for k, v in data.items() if isinstance(v, str)]
        if isinstance(data, list):
            return [c for c in data if isinstance(c, dict) and c.get("name") and isinstance(c.get("value"), str)]
    cookies = []
    for line in text.splitlines():
        line = re.sub(r"^\s*set-cookie:\s*", "", line, flags=re.IGNORECASE).strip()
        match = re.match(r"([!#$%&'*+\-.^_`|~0-9A-Za-z]+)=([^;\s]*)(.*)$", line)
        if not match:
            continue
        cookie: dict[str, Any] = {"name": match.group(1), "value": match.group(2)}
        path = re.search(r";\s*path=([^;]+)", match.group(3), re.IGNORECASE)
        if path:
            cookie["path"] = path.group(1).strip()
        cookies.append(cookie)
    return cookies


def for_browser(cookies: list[dict[str, Any]], base_url: str) -> list[dict[str, Any]]:
    """Scope cookies to the app's host, in the shape Playwright's add_cookies takes."""
    parts = urlsplit(base_url)
    out = []
    for cookie in cookies:
        item: dict[str, Any] = {"name": str(cookie["name"]), "value": str(cookie["value"]),
                                "domain": str(cookie.get("domain") or parts.hostname or "localhost"),
                                "path": str(cookie.get("path") or "/"), "httpOnly": bool(cookie.get("httpOnly", True)),
                                "secure": bool(cookie.get("secure", parts.scheme == "https")), "sameSite": "Lax"}
        if isinstance(cookie.get("expires"), int | float) and cookie["expires"] > 0:
            item["expires"] = float(cookie["expires"])
        out.append(item)
    return out


async def mint(ctx: RunContext, role: str, spec: Any) -> list[dict[str, Any]]:
    """Run the role's cookie command (after its permission) and return the cookies for the browser."""
    try:
        command, stdin = command_for(ctx, role, spec)
    except ValueError as exc:
        raise CookieCommandFailed(str(exc)) from None
    allowed = ctx.command_answers.get(command)
    if allowed is None:
        allowed = ctx.spec.commands.allow
    if allowed is None:
        allowed = await ctx.ask_permission("scenario_command", f"Run `{command}` to sign in as {role} without a "
                                                               "password (signin.roles cookie command)")
    ctx.command_answers[command] = bool(allowed)
    if not allowed:
        what = "wp-cli" if spec.via == "wp-cli" and not spec.cookie_command else f"the cookie command for {role}"
        raise CookieCommandFailed(f"{what} is not allowed to run (commands.allow: set `commands: {{allow: true}}` in "
                                  "leanqa.yml, or approve_side_effects=true)")
    root = Path(ctx.project.get("path") or os.getcwd())
    process = await asyncio.create_subprocess_shell(
        command, cwd=str(root) if root.is_dir() else None, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
        env={**os.environ, "NO_COLOR": "1", "LEANQA_BASE_URL": ctx.base_url or ""})
    try:
        out, err = await asyncio.wait_for(process.communicate((stdin or "").encode()), TIMEOUT_S)
    except TimeoutError:
        ctx.log(f"the cookie command for {role} ran past {TIMEOUT_S}s: stopping it and everything it started", "warning")
        await stop_process(process, f"the cookie command for {role} ran past {TIMEOUT_S}s")
        raise CookieCommandFailed(f"the cookie command for {role} did not finish in {TIMEOUT_S}s") from None
    if process.returncode:
        reason = err.decode("utf-8", "ignore").strip().splitlines()[-1:] or ["no message"]
        raise CookieCommandFailed(f"the cookie command for {role} exited with {process.returncode}: "
                                  f"{ctx.redact(reason[0])[:200]}")
    cookies = parse_cookies(out.decode("utf-8", "ignore"))
    if not cookies:
        raise CookieCommandFailed(f"the cookie command for {role} printed no cookies (JSON [{{name, value}}] or "
                                  "Set-Cookie lines)")
    for cookie in cookies:  # session values never reach a log or a report
        ctx.add_secret(str(cookie["value"]))
    return for_browser(cookies, ctx.base_url)
